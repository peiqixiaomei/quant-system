"""下单闸门：在 `Broker.settle` 之前按风控规则过滤待成交委托。

`gate_orders(ledger, account_id, exec_date, config)` 保持四参数调用兼容，返回被拒
清单（`list[dict]`）。需要完整决策明细时用 `evaluate_orders(...)`，返回
`GateEvaluation`。

**默认组合口径**：`paper_position` 只有 `qty/avg_cost`，没有最新价。未注入
`portfolio` 时，闸门用该股票待成交委托价作为标记价；没有待成交委托的持仓退回
`avg_cost`。这只是下单前的近似估值，实际成交价由 `Broker.settle` 按 T+1 开盘价
决定，因此不要把它当作真实权益。`high_water` 缺省时回撤规则跳过，不臆造高点。

`enabled=False` 时只做影子评估：不拒单、不调用 `Ledger.reject_order`、不写库。
影子模式会对每笔订单用 `enabled=True` 的配置再算一次，把「本应拒绝」写入
`shadow_rejections`，便于观察规则命中情况而不改变交易行为。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from engine.portfolio import Portfolio, Position
from risk.rules import RiskConfig, check_order


@dataclass
class GateEvaluation:
    """一次闸门评估的完整结果。"""

    rejected: list[dict] = field(default_factory=list)
    shadow_rejections: list[dict] = field(default_factory=list)
    stop_loss_flags: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)


def portfolio_from_ledger(ledger: Any, account_id: str,
                          pending: list[dict] | None = None) -> Portfolio:
    """用账本现金/持仓 + 待成交委托价构造工作组合（下单前近似估值）。"""
    if pending is None:
        pending = list(ledger.pending_orders(account_id, "9999-12-31"))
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


_portfolio_from_ledger = portfolio_from_ledger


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


def _detail(order: dict, decision: Any) -> dict:
    return {
        "order_id": str(order["order_id"]),
        "code": str(order["code"]),
        "side": str(order["side"]),
        "qty": int(order["qty"]),
        "price": float(order.get("price") or 0.0),
        "rule_id": decision.rule_id,
        "severity": decision.severity,
        "reason": decision.reason,
        "checks": decision.checks,
    }


def order_date(row: dict) -> str:
    """委托日：优先 `order_date`（契约 v0.5 起），回退 `trade_date`（旧库）。

    闸门必须按委托日判定。`paper_order.trade_date` 在成交后会被改写成成交日，
    不能用来判断一笔委托是否属于 `exec_date` 之前。
    """
    value = row.get("order_date")
    if value is None:
        value = row.get("trade_date")
    return str(value)[:10]


def evaluate_orders(ledger: Any, account_id: str, exec_date: str,
                    config: RiskConfig, *, portfolio: Any | None = None,
                    high_water: float | None = None,
                    pending: list[dict] | None = None) -> GateEvaluation:
    """逐笔评估 `exec_date` 前待成交委托。

    - `enabled=True`：被拒订单调用 `Ledger.reject_order(order_id, reason)`。
    - `enabled=False`：全部放行，但用 `enabled=True` 的配置重算一次，把本应拒绝
      的订单写入 `shadow_rejections`（不写库）。
    - 两种模式下，`rule_id == "stop_loss"` 且放行的决策都写入 `stop_loss_flags`。

    `pending` 可选：调用方已取出待成交委托时可直接传入，避免重复查询。无论来源，
    这里都按**委托日**（`order_date`，旧库回退 `trade_date`）再筛一次，保证成交后
    被改写成成交日的 `trade_date` 不会把老订单混进本轮评估。
    """
    if pending is None:
        pending = list(ledger.pending_orders(account_id, exec_date))
    else:
        pending = list(pending)
    cutoff = str(exec_date)[:10]
    pending = [o for o in pending if order_date(o) < cutoff]
    result = GateEvaluation()
    if not pending:
        return result
    pf = portfolio if portfolio is not None else portfolio_from_ledger(
        ledger, account_id, pending
    )
    enforce_config = config if config.enabled else replace(config, enabled=True)
    for order in pending:
        if config.enabled:
            decision = check_order(order, pf, config, high_water=high_water)
        else:
            shadow = check_order(order, pf, enforce_config, high_water=high_water)
            decision = check_order(order, pf, config, high_water=high_water)
            if not shadow.allowed:
                result.shadow_rejections.append(_detail(order, shadow))
        result.decisions.append({
            "order_id": str(order["order_id"]),
            "code": str(order["code"]),
            "side": str(order["side"]),
            "qty": int(order["qty"]),
            "price": float(order.get("price") or 0.0),
            "rule_id": decision.rule_id,
            "allowed": bool(decision.allowed),
            "reason": decision.reason,
            "severity": decision.severity,
            "checks": decision.checks,
        })
        if not decision.allowed:
            ledger.reject_order(str(order["order_id"]), decision.reason)
            result.rejected.append(_detail(order, decision))
            continue
        if decision.rule_id == "stop_loss":
            result.stop_loss_flags.append(_detail(order, decision))
        _apply_accepted(pf, order)
    return result


def gate_orders(ledger: Any, account_id: str, exec_date: str,
                config: RiskConfig, *, portfolio: Any | None = None,
                high_water: float | None = None) -> list[dict]:
    """过滤 `exec_date` 前待成交委托，返回被拒清单（含原因）。

    被拒订单通过 `Ledger.reject_order(order_id, reason)` 置为 `rejected`；
    `enabled=False` 时不拒单、不写库，但仍逐条计算 checks（仅内部评估）。
    """
    return evaluate_orders(
        ledger, account_id, exec_date, config,
        portfolio=portfolio, high_water=high_water,
    ).rejected
