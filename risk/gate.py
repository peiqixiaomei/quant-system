"""下单闸门：在 `Broker.settle` 之前按风控规则过滤待成交委托。

`gate_orders(ledger, account_id, exec_date, config)` 保持四参数调用兼容。若调用方
已有带最新标记价的组合快照，可传 `portfolio=`；若已有权益高点，可传 `high_water=`。
两者都是仅关键字参数，不改变默认行为。

**默认组合口径**：`paper_position` 只有 `qty/avg_cost`，没有最新价。未注入
`portfolio` 时，闸门用该股票待成交委托价作为标记价；没有待成交委托的持仓退回
`avg_cost`。这只是下单前的近似估值，实际成交价由 `Broker.settle` 按 T+1 开盘价
决定，因此不要把它当作真实权益。`high_water` 缺省时回撤规则跳过，不臆造高点。

`enabled=False` 时只做影子评估：不拒单、不调用 `Ledger.reject_order`、不写库。
被拒订单的原因只通过返回值携带（`paper_order` 无拒单原因字段，G13）。
"""
from __future__ import annotations

from typing import Any

from engine.portfolio import Portfolio, Position
from risk.rules import RiskConfig, check_order


def _portfolio_from_ledger(ledger: Any, account_id: str,
                           pending: list[dict]) -> Portfolio:
    cash = float(ledger.cash(account_id))
    marks: dict[str, float] = {}
    for order in pending:
        price = float(order.get("price") or 0.0)
        if price > 0:
            marks[str(order["code"])] = price
    pf = Portfolio(initial_cash=cash, cash=cash)
    for row in ledger.positions(account_id):
        code = str(row["code"])
        cost = float(row["avg_cost"])
        pf.positions[code] = Position(
            code=code,
            qty=int(row["qty"]),
            avg_cost=cost,
            available=int(row["qty"]),
            last_price=marks.get(code, cost),
        )
    return pf


def _apply_accepted(pf: Portfolio, order: dict) -> None:
    """把已放行订单计入工作组合，供后续订单评估，不触碰账本。"""
    code = str(order["code"])
    side = str(order["side"])
    qty = int(order["qty"])
    price = float(order.get("price") or 0.0)
    pos = pf.positions.get(code)
    if side == "buy":
        if price <= 0:
            return
        notional = qty * price
        old_qty = pos.qty if pos else 0
        old_cost = pos.avg_cost if pos else 0.0
        new_qty = old_qty + qty
        if pos is None:
            pos = Position(code=code)
            pf.positions[code] = pos
        pos.avg_cost = (old_cost * old_qty + notional) / new_qty
        pos.qty = new_qty
        pos.available = new_qty
        pos.last_price = price
        pf.cash = max(0.0, pf.cash - notional)
    elif pos is not None:
        pos.qty = max(0, pos.qty - qty)
        pos.available = pos.qty
        if price > 0:
            pos.last_price = price
            pf.cash += qty * price
        if pos.qty == 0:
            del pf.positions[code]


def gate_orders(ledger: Any, account_id: str, exec_date: str,
                config: RiskConfig, *, portfolio: Any | None = None,
                high_water: float | None = None) -> list[dict]:
    """过滤 `exec_date` 前待成交委托，返回被拒清单（含原因）。

    被拒订单通过 `Ledger.reject_order(order_id, reason)` 置为 `rejected`；
    `enabled=False` 时不拒单、不写库，但仍逐条计算 checks（仅内部评估）。
    """
    pending = list(ledger.pending_orders(account_id, exec_date))
    if not pending:
        return []
    pf = portfolio if portfolio is not None else _portfolio_from_ledger(
        ledger, account_id, pending
    )
    rejected: list[dict] = []
    for order in pending:
        decision = check_order(order, pf, config, high_water=high_water)
        if not decision.allowed:
            reason = decision.reason
            ledger.reject_order(str(order["order_id"]), reason)
            rejected.append({
                "order_id": str(order["order_id"]),
                "code": str(order["code"]),
                "side": str(order["side"]),
                "qty": int(order["qty"]),
                "price": float(order.get("price") or 0.0),
                "rule_id": decision.rule_id,
                "severity": decision.severity,
                "reason": reason,
                "checks": decision.checks,
            })
        else:
            _apply_accepted(pf, order)
    return rejected
