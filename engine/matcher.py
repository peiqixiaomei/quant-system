"""撮合内核（回测与模拟盘共用）。

执行时序（防未来函数）：
- 信号在 T 日收盘后生成（只能看 T 日及以前的数据）。
- 最早 T+1 开盘成交。`Matcher.execute(orders, exec_date, ...)` 会拒绝
  `exec_date <= signal_date` 的订单。

规则：
- T+1：当日买入不可当日卖出（由 `Portfolio.available` 强制）。
- 涨停不可买、跌停不可卖（默认拒单；可配置 `allow_limit_buy/sell` + 追加滑点）。
- 费用：佣金（默认万 2.5，最低 5 元）、印花税（卖出千 1）、过户费（万 0.1，双边）。
- 滑点：按 bps，买入抬价、卖出压价，默认 5bps。
- 买入按 100 股整手；卖出允许零股（清仓）。
- 价格统一用 `stock_daily` 前复权价（qfq）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from engine.data import Bar, DataAccess
from engine.limits import open_limit_status
from engine.portfolio import Portfolio

LOT = 100
TICK = 0.01


class RejectedError(ValueError):
    """订单被撮合规则拒绝。"""


@dataclass(frozen=True)
class FeeModel:
    commission_bps: float = 2.5        # 万 2.5
    min_commission: float = 5.0        # 最低 5 元
    stamp_duty_bps: float = 10.0       # 千 1，仅卖出
    transfer_fee_bps: float = 0.1      # 万 0.1，双边

    def breakdown(self, side: str, notional: float) -> dict[str, float]:
        if notional <= 0:
            return {"commission": 0.0, "stamp_duty": 0.0, "transfer_fee": 0.0, "total": 0.0}
        commission = max(notional * self.commission_bps / 1e4, self.min_commission)
        stamp = notional * self.stamp_duty_bps / 1e4 if side == "sell" else 0.0
        transfer = notional * self.transfer_fee_bps / 1e4
        commission = _round2(commission)
        stamp = _round2(stamp)
        transfer = _round2(transfer)
        return {
            "commission": commission,
            "stamp_duty": stamp,
            "transfer_fee": transfer,
            "total": _round2(commission + stamp + transfer),
        }

    def total(self, side: str, notional: float) -> float:
        return self.breakdown(side, notional)["total"]


@dataclass(frozen=True)
class Order:
    code: str
    side: str                 # buy / sell
    qty: int
    signal_date: str          # 决策日（信号生成日）
    reason: str = ""
    is_st: bool = False       # 主板 ST 用 5% 板幅


@dataclass
class Fill:
    code: str
    side: str
    qty: int
    price: float
    trade_date: str
    signal_date: str
    notional: float = 0.0
    fees: dict[str, float] = field(default_factory=dict)
    status: str = "filled"     # filled / rejected
    reason: str = ""

    @property
    def fee_total(self) -> float:
        return self.fees.get("total", 0.0)


@dataclass
class Matcher:
    fees: FeeModel = field(default_factory=FeeModel)
    slippage_bps: float = 5.0
    allow_limit_buy: bool = False
    allow_limit_sell: bool = False
    limit_slippage_bps: float = 0.0     # 允许涨跌停成交时的追加滑点
    max_participation: float | None = None  # 单笔最多占当日成交量的比例

    # ---------------------------------------------------------------- 价格
    def buy_price(self, bar: Bar, at_limit: bool = False) -> float:
        bps = self.slippage_bps + (self.limit_slippage_bps if at_limit else 0.0)
        return bar.open * (1 + bps / 1e4)

    def sell_price(self, bar: Bar, at_limit: bool = False) -> float:
        bps = self.slippage_bps + (self.limit_slippage_bps if at_limit else 0.0)
        return bar.open * (1 - bps / 1e4)

    # ---------------------------------------------------------------- 撮合
    def execute(self, orders: list[Order], exec_date: str, access: DataAccess,
                portfolio: Portfolio) -> list[Fill]:
        """在 exec_date 开盘撮合。access 的 as_of 必须是 exec_date 或更早。"""
        if access.as_of > exec_date:
            raise ValueError(f"access.as_of={access.as_of} 晚于执行日 {exec_date}")
        # 先卖后买，释放现金
        ordered = sorted(orders, key=lambda o: 0 if o.side == "sell" else 1)
        fills: list[Fill] = []
        for order in ordered:
            fills.append(self._match_one(order, exec_date, access, portfolio))
        return fills

    def _match_one(self, order: Order, exec_date: str, access: DataAccess,
                   portfolio: Portfolio) -> Fill:
        def reject(reason: str) -> Fill:
            return Fill(code=order.code, side=order.side, qty=order.qty, price=0.0,
                        trade_date=exec_date, signal_date=order.signal_date,
                        status="rejected", reason=reason)

        if order.side not in ("buy", "sell"):
            return reject(f"非法方向: {order.side}")
        if order.qty <= 0:
            return reject("数量必须为正")
        # 防未来函数：最早 T+1 成交
        if exec_date <= order.signal_date:
            raise RejectedError(
                f"T+1 违规: 信号日 {order.signal_date}，执行日 {exec_date}"
            )
        # 开盘视图：close/high/low 为 None，杜绝用当日收盘价撮合
        bar = access.get_open(order.code, exec_date)
        if bar is None:
            return reject("停牌或无行情")
        # 只按开盘价判定：收盘派生的 is_limit_up/down 属于未来信息
        at_up, at_dn = open_limit_status(bar, order.is_st)
        if order.side == "buy":
            if at_up and not self.allow_limit_buy:
                return reject("涨停不可买")
            qty = _round_lot(order.qty)
            if qty <= 0:
                return reject("数量不足一手")
            qty = self._cap_volume(bar, qty)
            if qty <= 0:
                return reject("超过成交量约束")
            price = self.buy_price(bar, at_up)
            notional = _round2(qty * price)
            fee = self.fees.breakdown("buy", notional)
            if notional + fee["total"] > portfolio.cash + 1e-6:
                # 按可用现金缩量到整手
                qty = _affordable_qty(portfolio.cash, price, self.fees)
                if qty <= 0:
                    return reject("现金不足")
                notional = _round2(qty * price)
                fee = self.fees.breakdown("buy", notional)
            portfolio.apply_buy(order.code, qty, price, fee["total"])
            return Fill(order.code, "buy", qty, price, exec_date, order.signal_date,
                        notional, fee, reason=order.reason)
        else:
            if at_dn and not self.allow_limit_sell:
                return reject("跌停不可卖")
            qty = min(order.qty, portfolio.available(order.code))
            if qty <= 0:
                return reject("无可卖持仓（T+1 或未持有）")
            qty = self._cap_volume(bar, qty)
            if qty <= 0:
                return reject("超过成交量约束")
            price = self.sell_price(bar, at_dn)
            notional = _round2(qty * price)
            fee = self.fees.breakdown("sell", notional)
            portfolio.apply_sell(order.code, qty, price, fee["total"])
            return Fill(order.code, "sell", qty, price, exec_date, order.signal_date,
                        notional, fee, reason=order.reason)

    def _cap_volume(self, bar: Bar, qty: int) -> int:
        if self.max_participation is None or not bar.volume:
            return qty
        cap = int(bar.volume * self.max_participation) // LOT * LOT
        return min(qty, cap)


def _round_lot(qty: int) -> int:
    return int(qty) // LOT * LOT


def _affordable_qty(cash: float, price: float, fees: FeeModel) -> int:
    if price <= 0:
        return 0
    qty = int(cash / price) // LOT * LOT
    while qty > 0 and qty * price + fees.total("buy", qty * price) > cash + 1e-6:
        qty -= LOT
    return qty


def _round2(x: float) -> float:
    return round(x + 0.0, 2)
