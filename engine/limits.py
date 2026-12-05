"""板别涨跌停幅度与「开盘即涨/跌停」判定。

为什么按开盘价判定：撮合在 T+1 开盘执行，此时只知道 T 日收盘（pre_close）
与 T+1 开盘价；用当日收盘派生的 `is_limit_up` 会引入轻微未来信息。
因此撮合层默认用 `open >= 涨停价`（或 `open <= 跌停价`）拒单，
`stock_daily.is_limit_up/down` 只作为校验与兜底。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from engine.data import Bar

TICK_EPS = 0.0051
ST_REFORM_DATE = date(2026, 7, 6)


def board_of(code: str) -> str:
    digits = code.split(".")[0]
    if code.endswith(".BJ") or digits.startswith(("4", "8", "92")):
        return "bj"
    if digits.startswith(("688", "689")):
        return "star"
    if digits.startswith(("300", "301", "302")):
        return "chinext"
    return "main"


def _as_date(trade_date: str | date) -> date:
    if isinstance(trade_date, datetime):
        return trade_date.date()
    if isinstance(trade_date, date):
        return trade_date
    return date.fromisoformat(str(trade_date)[:10])


def limit_band_pct(code: str, is_st: bool = False, trade_date: str | date | None = None) -> float:
    """按板块、ST 状态和交易日返回涨跌幅限制（百分比）。

    沪深主板 ST 同断点：2026-07-06 由 5% 放宽到 10%（两所同步修订交易规则，
    canonical 与 limit_up_pool 双侧实测验证）。
    科创/创业板 20%，北交所 30%，与 ST 状态无关；非 ST 主板 10%。

    `trade_date` 接受 `YYYY-MM-DD` 字符串或 `datetime.date`。不传日期视为
    最新规则（主板 ST -> 10%）；历史回测必须显式传交易日，否则断点前
    的 ST 股会被按新规则高估板幅。

    只按板别与日期判定，不区分沪/深：主板 ST 的断点对两所一致。
    """
    b = board_of(code)
    if b in ("star", "chinext"):
        return 20.0
    if b == "bj":
        return 30.0
    if not is_st:
        return 10.0
    if trade_date is None:
        return 10.0
    return 5.0 if _as_date(trade_date) < ST_REFORM_DATE else 10.0


def round_price(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_prices(pre_close: float, band_pct: float) -> tuple[float, float]:
    p = Decimal(str(pre_close))
    b = Decimal(str(band_pct))
    return (
        float((p * (1 + b / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        float((p * (1 - b / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
    )


def open_limit_status(bar: Bar, is_st: bool = False) -> tuple[bool, bool]:
    """返回 (开盘涨停, 开盘跌停)。pre_close 缺失时退回收盘派生标记。"""
    if bar.pre_close is None or bar.pre_close <= 0:
        return bar.is_limit_up, bar.is_limit_down
    up, dn = limit_prices(bar.pre_close, limit_band_pct(bar.code, is_st, bar.trade_date))
    return bar.open >= up - TICK_EPS, bar.open <= dn + TICK_EPS
