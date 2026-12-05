"""data.limits 单测：板别统一、ST 带宽按交易日、Decimal 浮点回归。"""
from __future__ import annotations

import pytest

from data import limits as L
from data.collectors import schema
from data.migrate import common as C


@pytest.mark.parametrize("code,is_st,date,band", [
    # 深市主板 ST：断点前 5%，断点起 10%，时点未知按最新 10%
    ("000001.SZ", True, "2026-07-03", 5.0),
    ("000001.SZ", True, "2026-07-06", 10.0),
    ("000001.SZ", True, None, 10.0),
    # 沪市主板 ST：无放宽证据，两个日期都 5%
    ("600000.SH", True, "2026-07-03", 5.0),
    ("600000.SH", True, "2026-07-06", 5.0),
    # 主板非 ST / 创业板 ST / 科创板 ST / 北交所 ST
    ("000001.SZ", False, None, 10.0),
    ("600000.SH", False, "2026-07-03", 10.0),
    ("300001.SZ", True, "2026-07-03", 20.0),
    ("688001.SH", True, "2026-07-03", 20.0),
    ("920000.BJ", True, "2026-07-03", 30.0),
])
def test_limit_band_pct(code, is_st, date, band):
    assert L.limit_band_pct(code, is_st, date) == band


def test_decimal_rounding_vs_sqlite_round():
    """SQLite ROUND(pre*1.05,2) 会算成 3.46，真实 5% 限价是 3.47。

    Decimal(str()) + ROUND_HALF_UP 才能得到 3.47；high 恰好封板时不能被判越界。
    真实行样本：000868.SZ 2020-10-12 pre=3.30 high=3.47。
    """
    assert L.limit_prices(3.30, 5.0) == (3.47, 3.14)
    # 07-03 深市主板 ST：3.47 正好是 5% 涨停价 -> 涨停
    assert L.is_limit_up(3.47, 3.47, 3.30, L.limit_band_pct("000001.SZ", True, "2026-07-03"))
    # 07-06 同价：10% 涨停价 3.63 -> 不是涨停
    assert not L.is_limit_up(3.47, 3.47, 3.30, L.limit_band_pct("000001.SZ", True, "2026-07-06"))


def test_float_product_kept_as_is():
    """limit_prices 保留原「先浮点乘、再 Decimal(str())」算法（本单不改算法）。

    已知 3.90 * 0.95 的浮点积是 3.7049999999999996，跌停价得 3.70 而非精确 3.71。
    """
    assert L.limit_prices(0.90, 5.0) == (0.95, 0.86)
    assert L.limit_prices(3.90, 5.0) == (4.10, 3.70)


@pytest.mark.parametrize("code,board", [
    ("302001.SZ", "chinext"),   # 302 归创业板（统一修正）
    ("920000.BJ", "bj"),
    ("688001.SH", "star"),
    ("600000.SH", "main"),
    ("000001.SZ", "main"),
    ("430047.BJ", "bj"),
])
def test_board_of_unified(code, board):
    assert L.board_of(code) == board
    # 两处转发与叶子模块一致
    assert C.board_of(code) == board
    assert schema.board_of(code) == board


def test_schema_limit_ratio_passes_trade_date():
    assert schema.limit_ratio("000001.SZ", "*ST平安", trade_date="2026-07-03") == 5.0
    assert schema.limit_ratio("000001.SZ", "*ST平安", trade_date="2026-07-06") == 10.0
    assert schema.limit_ratio("000001.SZ", "*ST平安") == 10.0
