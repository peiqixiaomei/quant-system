"""取数上下文与涨跌停口径。"""
from __future__ import annotations

import pytest

from alerts.base import AsOfViolation
from alerts.context import (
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
    assert limit_rate("600000.SH", True) == 0.05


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
