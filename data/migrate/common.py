"""迁移/增量共用工具：代码归一、板别与涨跌停阈值、复权因子、as_of 口径。

口径全部集中在 constants.py + 本文件，报告里引用同一份定义，避免多处漂移。
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from data import limits as _limits

CN_TZ = timezone(timedelta(hours=8))
# A 股收盘 15:00，数据可得时点统一取 15:30 +08:00（收盘后 30 分钟，含交易所清算缓冲）
AS_OF_TIME = time(15, 30)


def cn_as_of(trade_date: str) -> str:
    """trade_date(YYYY-MM-DD) -> 'YYYY-MM-DD 15:30:00'。

    本地口径，无时区后缀，SQLite TIMESTAMP 存法。
    """
    return f"{trade_date} 15:30:00"


def created_as_of(created_at: str | None, trade_date: str) -> str:
    """原库有 created_at 时优先用真实抓取时间（比 15:30 更保守/更晚），否则退回 15:30。"""
    if created_at:
        ts = str(created_at).strip()
        if len(ts) >= 19:
            return ts[:19]
    return cn_as_of(trade_date)


def to_contract_code(code: str, market: str | None = None) -> str:
    """6 位代码 + 市场 -> '600000.SH'。

    market 显式给定时用（sh/sz），否则按前缀推断：
      6/9 -> SH；0/3 -> SZ；4/8 -> BJ（原库无北交所，仍保留规则）。
    已是 '600000.SH' 形式则原样返回（幂等）。
    """
    code = str(code).strip()
    if "." in code:
        return code.upper()
    code = code.zfill(6)
    if market:
        m = market.lower()
        if m in ("sh", "sz", "bj"):
            return f"{code}.{m.upper()}"
    # 北交所 920xxx 必须先于「9 -> SH」判断（9 段里 900 才是沪 B）
    if code.startswith("92") or code[0] in ("4", "8"):
        return f"{code}.BJ"
    if code.startswith("900"):
        return f"{code}.SH"
    if code[0] in ("6", "9"):
        return f"{code}.SH"
    if code[0] in ("0", "3"):
        return f"{code}.SZ"
    # 未知前缀：不臆造市场，抛出让上层记录
    raise ValueError(f"unknown code prefix: {code}")


def classify_source_code(code6: str) -> str:
    """源 6 位代码归类：a_share / b_share / bond / other。

    龙虎榜表里混有可转债(11x/12x)与 B 股(200/900)，都不属于 A 股日频范围，迁移时跳过并计数。
    """
    c = str(code6).zfill(6)
    if c.startswith(("11", "12", "13", "18", "19")):
        return "bond"
    if c.startswith(("200", "900")):
        return "b_share"
    if c.startswith(("0", "3", "6", "4", "8", "9")):
        return "a_share"
    return "other"


# 板别与涨跌停口径统一在 data.limits（叶子模块）。此处保留同名函数做薄转发，
# 兼容 migrate.py / ingest.py / backfill.py / tests 的现有调用点。
def board_of(code: str) -> str:
    """契约板别：main / chinext / star / bj（转发 data.limits.board_of）。"""
    return _limits.board_of(code)


def limit_band_pct(code: str, is_st: bool = False, trade_date: str | None = None) -> float:
    """涨跌停幅度（%）（转发 data.limits.limit_band_pct）。

    科创/创业 20%、北交所 30%；沪深主板 ST 同断点：2026-07-06 前 5% / 起 10%。
    trade_date=None 按最新口径（主板 ST 10%）。
    """
    return _limits.limit_band_pct(code, is_st, trade_date)


def round_price(x: float) -> float:
    """交易所涨跌停价按 0.01 元四舍五入（Decimal + ROUND_HALF_UP）。"""
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_prices(pre_close: float, band_pct: float) -> tuple[float, float]:
    """返回 (涨停价, 跌停价)（转发 data.limits.limit_prices）。"""
    return _limits.limit_prices(pre_close, band_pct)


def is_limit_up(close: float | None, high: float | None, pre_close: float | None,
                band_pct: float, eps: float = 0.011) -> bool:
    """收盘=涨停价（容差 eps）且收盘=当日最高（转发 data.limits.is_limit_up）。"""
    return _limits.is_limit_up(close, high, pre_close, band_pct, eps)


def is_limit_down(close: float | None, low: float | None, pre_close: float | None,
                  band_pct: float, eps: float = 0.011) -> bool:
    """收盘=跌停价（容差 eps）且收盘=当日最低（转发 data.limits.is_limit_down）。"""
    return _limits.is_limit_down(close, low, pre_close, band_pct, eps)


def pct_change(close: float | None, pre_close: float | None) -> float | None:
    """涨跌幅（%）。pre_close 缺失或 <=0 -> None（不补 0）。"""
    if close is None or pre_close is None or pre_close <= 0:
        return None
    return round((close / pre_close - 1.0) * 100.0, 4)


def normalize_date(v: str) -> str:
    """'2026-12-04' / '20261204' / '2026-12-04 00:00:00' -> 'YYYY-MM-DD'。"""
    s = str(v).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def now_iso() -> str:
    return datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
