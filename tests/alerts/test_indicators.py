"""alerts/indicators.py：均值、连板序列、涨幅与触板未封的边界。"""
from __future__ import annotations

import pytest

from alerts.context import Bar
from alerts.indicators import (
    gain,
    mean,
    streak_before,
    streak_up_flags,
    touched_not_sealed,
)


def _bar(
    date: str,
    close: float | None,
    pre_close: float | None = 10.0,
    high: float | None = None,
    adj_factor: float | None = 1.0,
) -> Bar:
    hi = high if high is not None else (max(pre_close or close, close) if close else None)
    return Bar(
        code="600000.SH",
        trade_date=date,
        open=pre_close,
        high=hi,
        low=min(pre_close or close, close) if close is not None else None,
        close=close,
        pre_close=pre_close,
        volume=1000.0,
        amount=None,
        pct_chg=None,
        turnover=None,
        adj_factor=adj_factor,
        is_st=False,
        is_limit_up=None,
        is_limit_down=None,
    )


# ---------------------------------------------------------------- mean
def test_mean_ignores_none_values():
    assert mean([1.0, None, 3.0]) == 2.0


def test_mean_all_none_or_empty_returns_none():
    assert mean([None, None]) is None
    assert mean([]) is None


# ---------------------------------------------------------------- 连板序列
def test_streak_up_flags_resets_on_non_sealed():
    bars = [
        _bar("2025-01-01", 11.0),   # 封板（10% 主板）
        _bar("2025-01-02", 12.1, pre_close=11.0),  # 封板
        _bar("2025-01-03", 12.0, pre_close=12.1),  # 未封
        _bar("2025-01-06", 13.2, pre_close=12.0),  # 封板
    ]
    assert streak_up_flags(bars) == [1, 2, 0, 1]


def test_streak_before_counts_consecutive_sealed_before_index():
    bars = [
        _bar("2025-01-01", 11.0),
        _bar("2025-01-02", 12.1, pre_close=11.0),
        _bar("2025-01-03", 12.0, pre_close=12.1),
    ]
    assert streak_before(bars, 2) == 2
    assert streak_before(bars, 0) == 0
    assert streak_before(bars, 1) == 1
    assert streak_before(bars, 99) == 0  # 越界切片为空


# ---------------------------------------------------------------- gain
def test_gain_uses_adjusted_close():
    bars = [
        _bar("2025-01-01", 10.0),
        _bar("2025-01-02", 11.0, pre_close=10.0),
    ]
    assert gain(bars, 1, 1) == pytest.approx(0.1)


def test_gain_rescales_old_segment_by_adj_factor():
    bars = [
        _bar("2025-01-01", 10.0, adj_factor=2.0),
        _bar("2025-01-02", 12.0, pre_close=10.0, adj_factor=1.0),
    ]
    assert gain(bars, 1, 1) == pytest.approx(12.0 / 20.0 - 1.0)


def test_gain_out_of_window_or_missing_price_returns_none():
    bars = [_bar("2025-01-01", 10.0), _bar("2025-01-02", 11.0, pre_close=10.0)]
    assert gain(bars, 0, 1) is None            # index - lookback < 0
    assert gain(bars, 2, 1) is None            # index 越界
    assert gain([_bar("2025-01-01", None), _bar("2025-01-02", 11.0)], 1, 1) is None
    assert gain([_bar("2025-01-01", 0.0), _bar("2025-01-02", 11.0)], 1, 1) is None


# ---------------------------------------------------------------- 触板未封
def test_touched_not_sealed_true_when_high_hits_limit_but_close_below():
    bar = _bar("2025-01-02", 10.5, pre_close=10.0, high=11.0)
    assert touched_not_sealed([bar], 0) is True


def test_touched_not_sealed_false_when_sealed():
    bar = _bar("2025-01-02", 11.0, pre_close=10.0, high=11.0)
    assert touched_not_sealed([bar], 0) is False


def test_touched_not_sealed_false_when_not_touched_or_out_of_range():
    bar = _bar("2025-01-02", 10.2, pre_close=10.0, high=10.3)
    assert touched_not_sealed([bar], 0) is False
    assert touched_not_sealed([bar], -1) is False
    assert touched_not_sealed([bar], 5) is False
