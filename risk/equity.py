"""权益序列重建（只读，不写库）。

**重要限制**：`paper_position` 只保存当前持仓，契约没有历史持仓快照，也没有
`paper_account.initial_cash`。因此本函数只能做「当前持仓 + 历史收盘价」倒推：

    equity(d) ≈ 当前现金 + Σ(当前持仓数量 × d 日收盘价)

这不是真实历史权益：期间发生过的买卖、已实现盈亏、费用都不会被还原；现金被
固定为调用时点的现金。若持仓在历史上与今天不同，序列会有偏差。仅用于在缺乏
历史权益序列时给 `max_drawdown_halt` 一个可解释的近似 `high_water` 参考，
报告和下游展示必须标注 `reconstructed=True` 之类的口径，不能当作真实业绩。

`estimate_high_water` 的窗口**不含执行日当日收盘**（严格 `d < exec_date`）：
开盘撮合时当日收盘不可知，包含它即未来函数。
"""
from __future__ import annotations

from typing import Any


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _cash(ledger: Any, account_id: str) -> float:
    cash = _field(ledger, "cash")
    return float(cash(account_id) if callable(cash) else cash)


def _positions(ledger: Any, account_id: str) -> list[dict]:
    rows = _field(ledger, "positions")(account_id)
    return [dict(r) if not isinstance(r, dict) else r for r in rows]


def _close_at(access: Any, code: str, date: str) -> float | None:
    last = _field(access, "last_bar_before")
    if callable(last):
        bar = last(code, date)
    else:
        bar = _field(access, "bar")(code, date)
    if bar is None:
        return None
    close = _field(bar, "close")
    return None if close is None else float(close)


def equity_series(ledger: Any, account_id: str, dates: list[str],
                  access: Any) -> list[float]:
    """按当前持仓 + 历史收盘价重建权益序列（近似，非真实历史权益）。

    - `ledger`：需提供 `cash(account_id)` 与 `positions(account_id)`。
    - `access`：需提供 `last_bar_before(code, date)`（或 `bar`），用于取当日或
      之前最近收盘价；不得访问 `date` 之后的数据。
    - 缺收盘价的持仓按成本估值（与 `Ledger.pnl` 同口径），不臆造行情。
    """
    cash = _cash(ledger, account_id)
    positions = _positions(ledger, account_id)
    out: list[float] = []
    for date in dates:
        day = str(date)[:10]
        market_value = 0.0
        for pos in positions:
            code = str(pos["code"])
            qty = int(pos["qty"])
            cost = float(pos["avg_cost"])
            close = _close_at(access, code, day)
            market_value += qty * (cost if close is None else close)
        out.append(round(cash + market_value, 2))
    return out


def high_water_mark(values: list[float]) -> float | None:
    """滚动高点（用于回撤判定）；空序列返回 None。"""
    return max(values) if values else None


def estimate_high_water(ledger: Any, account_id: str, exec_date: str,
                        access: Any, lookback: int = 250) -> float | None:
    """用「当前持仓 + 历史收盘价」近似重建近期权益高点，供回撤规则使用。

    取 `access.store.dates` 中**严格早于** `exec_date` 的最近 `lookback` 个交易日，
    调用 `equity_series` 重建权益序列后取最大值。窗口**不含执行日当日收盘**：
    `Broker.settle` 在开盘撮合，exec_date 当天的收盘价尚不可知，包含它即未来函数。

    **这不是真实历史权益**：当前持仓被回溯应用到整个窗口，现金固定为当前现金，
    期间买卖、已实现盈亏与费用都不会还原。重建不出（无日期、无收盘价、权益非正）
    时返回 `None`，让回撤规则 `applicable=False`，不臆造高点。
    """
    store = getattr(access, "store", None)
    dates = getattr(store, "dates", None) or ()
    end = str(exec_date)[:10]
    window = [str(d)[:10] for d in dates if str(d)[:10] < end]
    if lookback > 0:
        window = window[-lookback:]
    if not window:
        return None
    values = [v for v in equity_series(ledger, account_id, window, access)
              if v is not None and v > 0]
    return high_water_mark(values)
