"""模拟盘券商：把一批待成交委托交给 `engine.matcher.Matcher` 撮合。

撮合逻辑**完全复用** `engine.matcher`：涨跌停/停牌拒单、滑点、整手、费用、
T+1 断言都在那里实现一份，这里只做「账本对象 ↔ engine 对象」的搬运。

防未来函数：撮合走 `DataAccess.get_open(code, exec_date)`（开盘视图，close/high/low
为 None），因此成交价只能是 T+1 开盘价 ×(1±滑点)，不可能用当日收盘价。
`Matcher.execute` 还会硬断言 `exec_date > signal_date`。

撮合前先把当前持仓装载进一个 `engine.portfolio.Portfolio`（`available = 持仓 -
当日已买入`，落实 T+1），撮合后把 `Portfolio` 的持仓/现金差量写回契约三表。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from engine.data import DataAccess
from engine.matcher import FeeModel, Fill, Matcher, Order
from engine.portfolio import Portfolio, Position
from paper.ledger import Ledger, LedgerError
from risk.config import load_config
from risk.equity import estimate_high_water
from risk.gate import evaluate_orders
from risk.rules import RiskConfig


@dataclass
class SettleResult:
    exec_date: str
    fills: list[Fill] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    cash: float = 0.0
    risk_enabled: bool = False
    risk_shadow: bool = True
    risk_rejected: list[dict] = field(default_factory=list)
    shadow_rejections: list[dict] = field(default_factory=list)
    stop_loss_flags: list[dict] = field(default_factory=list)
    risk_decisions: list[dict] = field(default_factory=list)

    @property
    def filled(self) -> list[Fill]:
        return [f for f in self.fills if f.status == "filled"]

    def _has_risk_activity(self) -> bool:
        return bool(
            self.risk_enabled or self.risk_rejected or self.shadow_rejections
            or self.stop_loss_flags
        )

    def to_dict(self) -> dict:
        out = {
            "exec_date": self.exec_date,
            "filled": [self._fill_dict(f) for f in self.filled],
            "rejected": self.rejected,
            "cash": round(self.cash, 2),
        }
        if self._has_risk_activity():
            out["risk"] = {
                "enabled": self.risk_enabled,
                "mode": "enforce" if self.risk_enabled else "shadow",
                "rejected": self.risk_rejected,
                "would_reject": self.shadow_rejections,
                "stop_loss_flags": self.stop_loss_flags,
                "decisions": self.risk_decisions,
            }
        return out

    @staticmethod
    def _fill_dict(f: Fill) -> dict:
        return {
            "code": f.code, "side": f.side, "qty": f.qty,
            "price": round(f.price, 4), "trade_date": f.trade_date,
            "notional": round(f.notional, 2),
            "fees": {k: round(v, 2) for k, v in f.fees.items()},
            "fee_total": round(f.fee_total, 2),
        }


class Broker:
    """在一个业务库连接上，按账户撮合待成交委托。"""

    def __init__(self, ledger: Ledger, matcher: Matcher | None = None,
                 risk_config: RiskConfig | None = None):
        self.ledger = ledger
        self.matcher = matcher or Matcher(fees=FeeModel(), slippage_bps=5.0)
        # None 表示每次 settle 从配置文件/环境变量重新加载（改配置立即生效）。
        self.risk_config = risk_config

    # ------------------------------------------------------------ 撮合
    def settle(self, account_id: str, exec_date: str, access: DataAccess,
               is_st: dict[str, bool] | None = None,
               high_water: float | None = None) -> SettleResult:
        """撮合账户内所有「委托日 < exec_date」的待成交委托。

        `is_st` 可选：code -> 是否 ST（主板 5% 板幅）；缺省按非 ST 判定，
        与 `engine.matcher.Order.is_st` 同义。

        `high_water` 可选：权益滚动高点。缺省时用 `estimate_high_water` 按
        「当前持仓 + 历史收盘价」近似重建；重建不出则为 None，回撤规则跳过。
        """
        exec_date = str(exec_date)[:10]
        if access.as_of > exec_date:
            raise LedgerError(f"access.as_of={access.as_of} 晚于执行日 {exec_date}")
        cash = self.ledger.cash(account_id)
        pending = self.ledger.pending_orders(account_id, exec_date)
        result = SettleResult(exec_date=exec_date, cash=cash)
        if not pending:
            return result

        config = self.risk_config if self.risk_config is not None else load_config()
        if high_water is None:
            high_water = estimate_high_water(self.ledger, account_id, exec_date, access)
        # 闸门按委托日判定：显式传入已筛好的 pending，避免再查一遍时口径漂移。
        gate = evaluate_orders(
            self.ledger, account_id, exec_date, config,
            high_water=high_water, pending=pending,
        )
        result.risk_enabled = config.enabled
        result.risk_shadow = not config.enabled
        result.risk_rejected = gate.rejected
        result.shadow_rejections = gate.shadow_rejections
        result.stop_loss_flags = gate.stop_loss_flags
        result.risk_decisions = gate.decisions
        for item in gate.rejected:
            result.rejected.append({
                "order_id": item["order_id"], "code": item["code"],
                "side": item["side"], "qty": item["qty"],
                "reason": item["reason"], "rule_id": item["rule_id"],
            })
        # 风控拒单后重新取待成交，避免把已 reject 的订单再交给撮合。
        pending = self.ledger.pending_orders(account_id, exec_date)
        if not pending:
            result.cash = self.ledger.cash(account_id)
            return result

        pf = self._load_portfolio(account_id, cash, exec_date)
        pairs = [
            (row, Order(code=row["code"], side=row["side"], qty=int(row["qty"]),
                        signal_date=str(row["trade_date"])[:10],
                        is_st=bool((is_st or {}).get(row["code"], False))))
            for row in pending
        ]
        # Matcher.execute 内部「先卖后买」排序；这里按同一稳定排序对齐 fills。
        pairs.sort(key=lambda p: 0 if p[1].side == "sell" else 1)
        orders = [o for _, o in pairs]

        fills = self.matcher.execute(orders, exec_date, access, pf)
        for (row, _order), fill in zip(pairs, fills):
            if fill.status == "filled":
                self.ledger.fill_order(
                    row["order_id"], fill.price, fill.trade_date,
                    fees=fill.fees, qty=fill.qty,
                )
            else:
                self.ledger.reject_order(row["order_id"], fill.reason)
                result.rejected.append({
                    "order_id": row["order_id"], "code": fill.code,
                    "side": fill.side, "qty": fill.qty, "reason": fill.reason,
                })
            result.fills.append(fill)
        result.cash = self.ledger.cash(account_id)
        return result

    # ------------------------------------------------------------ 内部
    def _load_portfolio(self, account_id: str, cash: float,
                        exec_date: str) -> Portfolio:
        """把契约表里的持仓装进 engine Portfolio，available 落实 T+1。"""
        pf = Portfolio(initial_cash=cash, cash=cash)
        for p in self.ledger.positions(account_id):
            code = p["code"]
            qty = int(p["qty"])
            bought_today = self.ledger.bought_on(account_id, code, exec_date)
            pf.positions[code] = Position(
                code=code, qty=qty, avg_cost=float(p["avg_cost"]),
                available=max(0, qty - bought_today),
            )
        return pf

    # ------------------------------------------------------------ 收盘结算
    def mark_close(self, account_id: str, as_of_date: str,
                   closes: dict[str, float]) -> dict:
        """收盘后按收盘价估值（只读，不改账本）。"""
        return self.ledger.pnl(account_id, as_of_date, closes)
