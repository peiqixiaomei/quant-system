"""取数上下文与涨跌停口径。"""
from __future__ import annotations

import pytest

from alerts.base import AsOfViolation
from alerts.context import (
    Bar,
    Dataset,
    MarketContext,
    limit_down_price,
    limit_rate,
    limit_up_price,
    round2,
    sealed_up,
)


def test_limit_rate_by_board():
    assert limit_rate("600000.SH", False) == 0.10
    assert limit_rate("300001.SZ", False) == 0.20
    assert limit_rate("301001.SZ", False) == 0.20
    assert limit_rate("688001.SH", False) == 0.20
    assert limit_rate("830001.BJ", False) == 0.30
    assert limit_rate("600000.SH", True) == 0.10  # 不传日期按最新规则


def test_limit_rate_sz_main_st_date_breakpoint():
    # 深市主板 ST：2026-07-06 由 5% 放宽到 10%，断点前一天仍是 5%
    assert limit_rate("000001.SZ", True, "2026-07-03") == 0.05
    assert limit_rate("000001.SZ", True, "2026-07-06") == 0.10
    assert limit_rate("000001.SZ", True) == 0.10  # 默认按最新规则


def test_limit_rate_sh_main_st_band_switches_at_break_date():
    # 沪市主板 ST 与深市同断点：2026-07-06 由 5% 放宽到 10%
    assert limit_rate("600000.SH", True, "2026-07-03") == 0.05
    assert limit_rate("600000.SH", True, "2026-07-06") == 0.10


def test_limit_up_price_uses_bar_trade_date():
    def bar(code, trade_date, pre_close):
        return Bar(
            code=code, trade_date=trade_date, open=None, high=None, low=None,
            close=None, pre_close=pre_close, volume=None, amount=None, pct_chg=None,
            turnover=None, adj_factor=None, is_st=True, is_limit_up=None,
            is_limit_down=None,
        )

    # 同一只深市主板 ST 股，断点前后限价不同
    assert limit_up_price(bar("000001.SZ", "2026-07-03", 10.0)) == 10.50
    assert limit_up_price(bar("000001.SZ", "2026-07-06", 10.0)) == 11.00
    assert limit_down_price(bar("000001.SZ", "2026-07-03", 10.0)) == 9.50
    assert limit_down_price(bar("000001.SZ", "2026-07-06", 10.0)) == 9.00


def test_limit_price_decimal_no_float_drift():
    # pre_close 0.90、5% 涨停 → 0.95；float 直接乘算得 0.9450000000000001，
    # 某些写法会舍成 0.94。全 Decimal 计算必须稳定得到 0.95。
    def bar(code, trade_date, pre_close):
        return Bar(
            code=code, trade_date=trade_date, open=None, high=None, low=None,
            close=None, pre_close=pre_close, volume=None, amount=None, pct_chg=None,
            turnover=None, adj_factor=None, is_st=True, is_limit_up=None,
            is_limit_down=None,
        )

    assert limit_up_price(bar("600000.SH", "2025-01-02", 0.90)) == 0.95
    assert limit_down_price(bar("600000.SH", "2025-01-02", 0.90)) == 0.86
    # 1.90 × 0.95 = 1.805 → 半分钱进位到 1.81（float 会给 1.8049999999999997）
    assert limit_down_price(bar("600000.SH", "2025-01-02", 1.90)) == 1.81
    assert limit_up_price(bar("600000.SH", "2025-01-02", 1.90)) == 2.00


def test_round_half_up_not_bankers():
    assert round2(2.675) == 2.68
    assert round2(10.005) == 10.01


def test_limit_prices_from_pre_close(dataset):
    ds, _, _ = dataset()
    ctx = MarketContext(ds, "2025-01-02")
    bar = ctx.bar("600000.SH", "2025-01-02")
    assert limit_up_price(bar) == 11.00
    assert limit_down_price(bar) == 9.00


def test_as_of_guard_blocks_future_access(dataset):
    ds, _, _ = dataset()
    ctx = MarketContext(ds, "2025-01-10")
    with pytest.raises(AsOfViolation):
        ctx.bars("2025-01-13")
    with pytest.raises(AsOfViolation):
        ctx.series("600000.SH", end="2025-01-13")
    with pytest.raises(AsOfViolation):
        ctx.bar("600000.SH", "2025-01-13")
    with pytest.raises(AsOfViolation):
        ctx.prior_bars("600000.SH", "2025-01-13", 3)
    with pytest.raises(AsOfViolation):
        ctx.recent("600000.SH", "2025-01-13", 3)
    with pytest.raises(AsOfViolation):
        ctx.trading_days_before("2025-01-13", 3)


def test_series_and_recent_respect_as_of(dataset):
    ds, dates, _ = dataset()
    ctx = MarketContext(ds, dates[9])
    seq = ctx.series("600000.SH")
    assert seq[-1].trade_date == dates[9]
    assert all(b.trade_date <= dates[9] for b in seq)
    assert [b.trade_date for b in ctx.recent("600000.SH", dates[9], 3)] == dates[7:10]
    assert [b.trade_date for b in ctx.prior_bars("600000.SH", dates[9], 3)] == dates[6:9]


def test_market_limit_counts(dataset):
    def fill(b):
        # 前收 10 元，主板 10% 涨停价 11.00
        b.bar("600001.SH", "2025-01-02", close=11.00, pre_close=10.0, high=11.0)
        b.bar("600002.SH", "2025-01-02", close=9.00, pre_close=10.0, low=9.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, "2025-01-02")
    up, down = ctx.market_limit_counts("2025-01-02")
    # 基准 600000.SH 平盘；600001 封涨停；600002 封跌停
    assert (up, down) == (1, 1)


def test_sealed_up_uses_close_not_high(dataset):
    def fill(b):
        b.bar("600003.SH", "2025-01-02", close=10.50, pre_close=10.0, high=11.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, "2025-01-02")
    bar = ctx.bar("600003.SH", "2025-01-02")
    assert sealed_up(bar) is False


def test_dataset_missing_db(tmp_path):
    from alerts.context import DataUnavailable

    with pytest.raises(DataUnavailable):
        Dataset.from_sqlite(tmp_path / "nope.db")
