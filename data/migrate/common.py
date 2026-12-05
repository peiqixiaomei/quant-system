"""迁移/增量共用工具：代码归一、板别与涨跌停阈值、复权因子、as_of 口径。

口径全部集中在 constants.py + 本文件，报告里引用同一份定义，避免多处漂移。
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

CN_TZ = timezone(timedelta(hours=8))
# A 股收盘 15:00，数据可得时点统一取 15:30 +08:00（收盘后 30 分钟，含交易所清算缓冲）
AS_OF_TIME = time(15, 30)


def cn_as_of(trade_date: str) -> str:
    """trade_date(YYYY-MM-DD) -> 'YYYY-MM-DD 15:30:00'（本地口径，无时区后缀，SQLite TIMESTAMP 存法）。"""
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


def board_of(code: str) -> str:
    """契约板别：main / chinext / star / bj。"""
    c = code.split(".")[0]
    if c.startswith(("688", "689")):
        return "star"
    if c.startswith(("300", "301", "302")):
        return "chinext"
    if c.startswith(("4", "8", "92")):
        return "bj"
    return "main"


def limit_band_pct(code: str, is_st: bool = False) -> float:
    """涨跌停幅度（%）。科创板/创业板 20%，北交所 30%，主板 ST 5%，主板 10%。

    ST 只影响主板；创业板/科创板 ST 仍按 20% 处理（规则如此）。
    """
    b = board_of(code)
    if b in ("star", "chinext"):
        return 20.0
    if b == "bj":
        return 30.0
    return 5.0 if is_st else 10.0


def round_price(x: float) -> float:
    """交易所涨跌停价按 0.01 元四舍五入。"""
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_prices(pre_close: float, band_pct: float) -> tuple[float, float]:
    """返回 (涨停价, 跌停价)。"""
    return (
        round_price(pre_close * (1 + band_pct / 100.0)),
        round_price(pre_close * (1 - band_pct / 100.0)),
    )


def is_limit_up(close: float | None, high: float | None, pre_close: float | None,
                band_pct: float, eps: float = 0.011) -> bool:
    """收盘价 = 涨停价（容差 eps 覆盖源库 3 位小数截断），且收盘即当日最高（封板未开）。

    eps=0.011 略大于 0.01 元最小报价，避免 2 位小数四舍五入边界误判。
    """
    if close is None or pre_close is None or pre_close <= 0:
        return False
    up, _ = limit_prices(pre_close, band_pct)
    if abs(close - up) > eps:
        return False
    if high is not None and close < high - eps:
        return False  # 盘中开过板，不算收盘涨停
    return True


def is_limit_down(close: float | None, low: float | None, pre_close: float | None,
                  band_pct: float, eps: float = 0.011) -> bool:
    if close is None or pre_close is None or pre_close <= 0:
        return False
    _, dn = limit_prices(pre_close, band_pct)
    if abs(close - dn) > eps:
        return False
    if low is not None and close > low + eps:
        return False
    return True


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
