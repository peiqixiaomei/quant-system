"""板别涨跌停幅度与「开盘即涨/跌停」判定。

为什么按开盘价判定：撮合在 T+1 开盘执行，此时只知道 T 日收盘（pre_close）
与 T+1 开盘价；用当日收盘派生的 `is_limit_up` 会引入轻微未来信息。
因此撮合层默认用 `open >= 涨停价`（或 `open <= 跌停价`）拒单，
`stock_daily.is_limit_up/down` 只作为校验与兜底。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from engine.data import Bar

TICK_EPS = 0.0051


def board_of(code: str) -> str:
    digits = code.split(".")[0]
    if code.endswith(".BJ") or digits.startswith(("4", "8", "92")):
        return "bj"
    if digits.startswith(("688", "689")):
        return "star"
    if digits.startswith(("300", "301", "302")):
        return "chinext"
    return "main"


def limit_band_pct(code: str, is_st: bool = False) -> float:
    b = board_of(code)
    if b in ("star", "chinext"):
        return 20.0
    if b == "bj":
        return 30.0
    return 5.0 if is_st else 10.0


def round_price(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_prices(pre_close: float, band_pct: float) -> tuple[float, float]:
    return (round_price(pre_close * (1 + band_pct / 100.0)),
            round_price(pre_close * (1 - band_pct / 100.0)))


def open_limit_status(bar: Bar, is_st: bool = False) -> tuple[bool, bool]:
    """返回 (开盘涨停, 开盘跌停)。pre_close 缺失时退回收盘派生标记。"""
    if bar.pre_close is None or bar.pre_close <= 0:
        return bar.is_limit_up, bar.is_limit_down
    up, dn = limit_prices(bar.pre_close, limit_band_pct(bar.code, is_st))
    return bar.open >= up - TICK_EPS, bar.open <= dn + TICK_EPS
