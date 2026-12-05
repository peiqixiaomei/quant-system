"""A 股板别与涨跌停口径（叶子模块：零 data 内部依赖，纯函数，无网络）。

口径唯一来源。`data/migrate/common.py`、`data/collectors/schema.py` 只做薄转发，
调用方保留原函数名，避免大范围改调用点。

板别与阈值
----------
- 科创板（688/689）、创业板（300/301/302）：20%
- 北交所（.BJ 后缀，或 4/8/92 前缀）：30%
- 主板非 ST：10%
- 主板 ST：沪市 5%；深市按日期断点，见下

深市主板 ST 断点（``ST_BAND_WIDEN_DATE = "2026-07-06"``）
-------------------------------------------------------
依据 canonical（只读统计，2026-12 实测）：

- 该日之前：深市主板 ST 共 70,736 行，越过 5% 上限的 0 行，封在 5% 上限的 7,150 行。
- 该日及之后：深市主板 ST 共 7,680 行，越过 5% 上限 943 行，越过 10% 上限 0 行，
  精确封在 ±10% 限价的 143（涨停）+ 116（跌停）行。
- 第二数据源 ``limit_up_pool`` 的 ``kind='up'`` 同样断在该日。

因此 ``trade_date >= 2026-07-06`` 的深市主板 ST 按 10%，之前按 5%。

**只对深市生效。** 沪市主板 ST 保持 5%：canonical 里沪市只有 5 个码、``is_st=1``
的行数为 0，无任何证据可推断沪市同步放宽，不能臆测。

``trade_date=None`` 按最新规则（深市主板 ST 取 10%），即「时点未知时的最新口径」。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

ST_BAND_WIDEN_DATE = "2026-07-06"


def _split_code(code: str) -> tuple[str, str]:
    """'300001.SZ' -> ('300001', 'SZ')；无后缀时后缀为空串。"""
    c = str(code).strip().upper()
    if "." in c:
        digits, suffix = c.rsplit(".", 1)
        if suffix in ("SH", "SZ", "BJ"):
            return digits, suffix
        return c, ""
    return c, ""


def board_of(code: str) -> str:
    """契约板别：main / chinext / star / bj。

    取原两处实现之并集：
      - ``.BJ`` 后缀，或 4/8/92 前缀 -> bj
      - 688/689 -> star
      - 300/301/302 -> chinext（302 是本次统一修正，旧 collectors 漏判成 main）
      - 其余 -> main
    """
    digits, suffix = _split_code(code)
    if suffix == "BJ" or digits.startswith(("4", "8", "92")):
        return "bj"
    if digits.startswith(("688", "689")):
        return "star"
    if digits.startswith(("300", "301", "302")):
        return "chinext"
    return "main"


def _market_of(code: str) -> str:
    """交易所：SH / SZ / BJ / ''（未知）。用于判断「深市」而不依赖调用方传市场。"""
    digits, suffix = _split_code(code)
    if suffix in ("SH", "SZ", "BJ"):
        return suffix
    if digits.startswith(("4", "8", "92")):
        return "BJ"
    if digits.startswith(("6", "9")):
        return "SH"
    if digits.startswith(("0", "2", "3")):
        return "SZ"
    return ""


def _norm_date(trade_date: str | None) -> str | None:
    """'20260703' / '2026-07-03 00:00:00' -> '2026-07-03'；None 原样返回。"""
    if trade_date is None:
        return None
    s = str(trade_date).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def limit_band_pct(code: str, is_st: bool = False, trade_date: str | None = None) -> float:
    """涨跌停幅度（%）。

    ``trade_date=None`` 视为时点未知，按最新规则（深市主板 ST 10%）。
    沪市主板 ST 无论日期均为 5%（无放宽证据）。
    """
    b = board_of(code)
    if b in ("star", "chinext"):
        return 20.0
    if b == "bj":
        return 30.0
    if not is_st:
        return 10.0
    # 主板 ST：仅深市有 2026-07-06 放宽证据；时点未知按最新口径
    if _market_of(code) == "SZ":
        d = _norm_date(trade_date)
        if d is None or d >= ST_BAND_WIDEN_DATE:
            return 10.0
    return 5.0


def round_price(x: float) -> float:
    """交易所涨跌停价按 0.01 元四舍五入（Decimal + ROUND_HALF_UP）。"""
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_prices(pre_close: float, band_pct: float) -> tuple[float, float]:
    """返回 (涨停价, 跌停价)。

    判定算法**原样保留**自 ``data/migrate/common.py``：先浮点乘法、再
    ``Decimal(str(x))`` 舍入。已知既有问题（不在本单范围）：``0.9 * 1.05`` 的
    浮点积是 0.9450000000000001、``3.9 * 0.95`` 是 3.7049999999999996，个别
    pre_close 会与精确 Decimal 差一分钱；``eps=0.011`` 偏松，恰好抵消其中大部分。
    本单只改 band 取值，不改这里，以免污染 dry-run 对比。
    """
    return (
        round_price(pre_close * (1 + band_pct / 100.0)),
        round_price(pre_close * (1 - band_pct / 100.0)),
    )


def is_limit_up(close: float | None, high: float | None, pre_close: float | None,
                band_pct: float, eps: float = 0.011) -> bool:
    """收盘价 = 涨停价（容差 eps 覆盖源库 3 位小数截断），且收盘即当日最高（封板未开）。"""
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
