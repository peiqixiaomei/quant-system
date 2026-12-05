"""账户状态（只做回测/模拟盘账本，不涉及实盘）。

T+1 语义：当日买入的股票 `available` 不增加，收盘后 `settle()` 才转为可卖。
所有金额单位为元，内部用 float；费用与成交额按分（2 位小数）取整，保证账本自洽。
"""
from __future__ import annotations

from dataclasses import dataclass, field


def _round2(x: float) -> float:
    return round(x + 0.0, 2)


@dataclass
class Position:
    code: str
    qty: int = 0
    avg_cost: float = 0.0          # 含买入费用的每股成本
    available: int = 0             # 可卖数量（T+1 结算）
    last_price: float = 0.0

    @property
    def market_value(self) -> float:
        return self.qty * self.last_price


@dataclass
class Portfolio:
    initial_cash: float
    cash: float = 0.0
    frozen_cash: float = 0.0
    positions: dict[str, Position] = field(default_factory=dict)
    # 统计
    traded_notional: float = 0.0   # 双边成交额合计（买入 + 卖出各计一次）
    realized_pnls: list[float] = field(default_factory=list)
    trade_count: int = 0
    fees_paid: float = 0.0

    def __post_init__(self) -> None:
        if self.cash == 0.0:
            self.cash = float(self.initial_cash)

    # ---------------------------------------------------------------- 查询
    def qty(self, code: str) -> int:
        p = self.positions.get(code)
        return p.qty if p else 0

    def available(self, code: str) -> int:
        p = self.positions.get(code)
        return p.available if p else 0

    def equity(self) -> float:
        return self.cash + self.frozen_cash + sum(
            p.market_value for p in self.positions.values()
        )

    def gross_exposure(self) -> float:
        return sum(p.market_value for p in self.positions.values())

    # ---------------------------------------------------------------- 冻结（模拟盘预挂单）
    def freeze_cash(self, amount: float) -> None:
        if amount < 0 or amount > self.cash + 1e-9:
            raise ValueError(f"冻结金额非法: {amount} (cash={self.cash})")
        self.cash = _round2(self.cash - amount)
        self.frozen_cash = _round2(self.frozen_cash + amount)

    def release_cash(self, amount: float) -> None:
        if amount < 0 or amount > self.frozen_cash + 1e-9:
            raise ValueError(f"解冻金额非法: {amount} (frozen={self.frozen_cash})")
        self.frozen_cash = _round2(self.frozen_cash - amount)
        self.cash = _round2(self.cash + amount)

    # ---------------------------------------------------------------- 成交
    def apply_buy(self, code: str, qty: int, price: float, fees: float) -> None:
        notional = _round2(qty * price)
        total = _round2(notional + fees)
        if total > self.cash + 1e-6:
            raise ValueError(f"现金不足: need={total} cash={self.cash}")
        self.cash = _round2(self.cash - total)
        pos = self.positions.setdefault(code, Position(code=code))
        new_qty = pos.qty + qty
        pos.avg_cost = (pos.avg_cost * pos.qty + total) / new_qty
        pos.qty = new_qty
        pos.last_price = price
        # T+1：当日买入不计入 available
        self.traded_notional += notional
        self.fees_paid += fees
        self.trade_count += 1

    def apply_sell(self, code: str, qty: int, price: float, fees: float) -> float:
        pos = self.positions.get(code)
        if pos is None or qty > pos.available:
            raise ValueError(f"可卖不足: {code} sell={qty} available={pos.available if pos else 0}")
        notional = _round2(qty * price)
        proceeds = _round2(notional - fees)
        pnl = _round2(proceeds - pos.avg_cost * qty)
        self.cash = _round2(self.cash + proceeds)
        pos.qty -= qty
        pos.available -= qty
        pos.last_price = price
        if pos.qty == 0:
            del self.positions[code]
        self.traded_notional += notional
        self.fees_paid += fees
        self.realized_pnls.append(pnl)
        self.trade_count += 1
        return pnl

    # ---------------------------------------------------------------- 日终
    def settle(self) -> None:
        """收盘结算：当日买入转为可卖（T+1 生效）。"""
        for p in self.positions.values():
            p.available = p.qty

    def mark(self, code: str, price: float) -> None:
        pos = self.positions.get(code)
        if pos:
            pos.last_price = price

    def snapshot(self) -> dict:
        return {
            "cash": round(self.cash, 2),
            "frozen_cash": round(self.frozen_cash, 2),
            "equity": round(self.equity(), 2),
            "positions": {
                c: {"qty": p.qty, "available": p.available,
                    "avg_cost": round(p.avg_cost, 4),
                    "last_price": round(p.last_price, 4)}
                for c, p in sorted(self.positions.items())
            },
        }
