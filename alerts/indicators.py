"""规则共用的指标计算（纯函数，只吃已按 as-of 截断的 Bar 序列）。"""
from __future__ import annotations

from typing import Sequence

from alerts.context import Bar, sealed_up, touched_up


def mean(values: Sequence[float]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def streak_up_flags(bars: Sequence[Bar]) -> list[int]:
    """每根 K 线收盘时的连板数（按价格规则复算，未封板即归零）。"""
    out: list[int] = []
    run = 0
    for b in bars:
        run = run + 1 if sealed_up(b) else 0
        out.append(run)
    return out


def streak_before(bars: Sequence[Bar], index: int) -> int:
    """``index`` 当日之前连续封板天数（不含当日）。"""
    run = 0
    for b in reversed(bars[:index]):
        if sealed_up(b):
            run += 1
        else:
            break
    return run


def gain(bars: Sequence[Bar], index: int, lookback: int) -> float | None:
    """``index`` 相对 ``lookback`` 根之前的收盘涨幅（用复权价）。"""
    if index - lookback < 0 or index >= len(bars):
        return None
    now, prev = bars[index], bars[index - lookback]
    if now.close is None or prev.close is None or prev.close <= 0:
        return None
    a = now.close * (now.adj_factor or 1.0)
    b = prev.close * (prev.adj_factor or 1.0)
    return a / b - 1.0 if b > 0 else None


def touched_not_sealed(bars: Sequence[Bar], index: int) -> bool:
    if index < 0 or index >= len(bars):
        return False
    return touched_up(bars[index]) and not sealed_up(bars[index])
