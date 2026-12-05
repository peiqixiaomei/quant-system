"""Evaluation correctness: Spearman ties, quintiles, long-short, turnover, split."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research.evaluate import (
    _spearman,
    cost_sensitivity,
    group_returns,
    ic_metrics,
    ic_series,
    long_short_metrics,
    purge_overlapping,
    time_split,
    top_turnover,
    winsorize_cross_section,
)


def test_spearman_matches_known_ranks():
    x = np.array([1, 2, 3, 4, 5], dtype=float)
    y = np.array([10, 20, 30, 40, 50], dtype=float)
    assert _spearman(x, y) == pytest.approx(1.0)
    assert _spearman(x, y[::-1]) == pytest.approx(-1.0)
    assert _spearman(x, np.array([3, 1, 5, 2, 4], dtype=float)) == pytest.approx(0.3)


def test_spearman_ties_use_average_ranks():
    x = np.array([1, 1, 2, 2], dtype=float)
    y = np.array([1, 2, 1, 2], dtype=float)
    rx = pd.Series(x).rank().to_numpy()
    ry = pd.Series(y).rank().to_numpy()
    expected = np.corrcoef(rx, ry)[0, 1]
    assert _spearman(x, y) == pytest.approx(expected)
    assert _spearman(np.ones(4), y) != _spearman(np.ones(4), y)  # constant -> NaN


def test_ic_series_uses_only_valid_rows():
    dates = pd.date_range("2024-01-01", periods=3)
    codes = [f"c{i}" for i in range(30)]
    scores = pd.DataFrame(np.arange(90, dtype=float).reshape(3, 30), index=dates, columns=codes)
    fwd = scores * 0.01
    fwd.iloc[0, :5] = np.nan
    ic = ic_series(scores, fwd, dates, min_names=20)
    assert len(ic) == 3
    assert ic.iloc[0] == pytest.approx(1.0)


def test_group_returns_exact_when_factor_predicts_returns():
    dates = pd.date_range("2024-01-01", periods=2)
    codes = [f"c{i:02d}" for i in range(25)]
    scores = pd.DataFrame(
        np.tile(np.arange(25, dtype=float), (2, 1)), index=dates, columns=codes
    )
    fwd = scores / 1000.0
    groups = group_returns(scores, fwd, dates, n_groups=5)
    assert groups.shape == (2, 5)
    assert groups.iloc[0, 0] < groups.iloc[0, -1]
    ls = long_short_metrics(groups)
    assert ls["period_mean"] == pytest.approx(groups.iloc[0, -1] - groups.iloc[0, 0])


def test_top_turnover_detects_complete_replacement():
    dates = pd.date_range("2024-01-01", periods=2)
    first = [f"a{i}" for i in range(20)]
    second = [f"b{i}" for i in range(20)]
    scores = pd.DataFrame(
        {
            **{code: [float(i), np.nan] for i, code in enumerate(first)},
            **{code: [np.nan, float(i)] for i, code in enumerate(second)},
        },
        index=dates,
    )
    turns = top_turnover(scores, dates, n_groups=5)
    assert turns["top_turnover_mean"] == pytest.approx(1.0)


def _two_period_groups(first: float, second: float) -> pd.DataFrame:
    dates = pd.date_range("2024-01-01", periods=2)
    return pd.DataFrame(
        {"G1": [0.0, 0.0], "G2": [0.0, 0.0], "G3": [0.0, 0.0],
         "G4": [first, second], "G5": [first, second]},
        index=dates,
    )


def _scores_two_dates(first: list[str], second: list[str]) -> pd.DataFrame:
    dates = pd.date_range("2024-01-01", periods=2)
    return pd.DataFrame(
        {
            **{code: [float(i), np.nan] for i, code in enumerate(first)},
            **{code: [np.nan, float(i)] for i, code in enumerate(second)},
        },
        index=dates,
    )


def test_cost_sensitivity_zero_bps_equals_gross():
    dates = pd.date_range("2024-01-01", periods=2)
    groups = _two_period_groups(0.01, 0.01)
    scores = pd.DataFrame(
        np.tile(np.arange(20, dtype=float), (2, 1)),
        index=dates,
        columns=[f"a{i}" for i in range(20)],
    )
    out = cost_sensitivity(groups, scores, dates, bps_per_side=(0,))
    assert out["rows"][0]["ann_cost"] == 0.0
    assert out["rows"][0]["net_ann_return"] == pytest.approx(
        out["gross_ann_return"]
    )
    assert out["gross_ann_return"] == pytest.approx(0.52)


def test_cost_sensitivity_zero_turnover_costs_nothing():
    dates = pd.date_range("2024-01-01", periods=2)
    names = [f"a{i}" for i in range(20)]
    groups = _two_period_groups(0.01, 0.01)
    scores = pd.DataFrame(
        np.tile(np.arange(20, dtype=float), (2, 1)), index=dates, columns=names
    )
    out = cost_sensitivity(groups, scores, dates)
    assert out["top_turnover"] == pytest.approx(0.0)
    assert out["bottom_turnover"] == pytest.approx(0.0)
    assert out["n_periods"] == 1
    for row in out["rows"]:
        assert row["ann_cost"] == pytest.approx(0.0)
        assert row["net_ann_return"] == pytest.approx(out["gross_ann_return"])


def test_cost_sensitivity_full_replacement_charges_both_legs():
    dates = pd.date_range("2024-01-01", periods=2)
    scores = _scores_two_dates(
        [f"a{i}" for i in range(20)], [f"b{i}" for i in range(20)]
    )
    groups = _two_period_groups(0.01, 0.01)
    out = cost_sensitivity(groups, scores, dates, bps_per_side=(10,))
    assert out["top_turnover"] == pytest.approx(1.0)
    assert out["bottom_turnover"] == pytest.approx(1.0)
    expected_cost = 52 * 2 * (10 / 1e4) * 2
    assert out["rows"][0]["ann_cost"] == pytest.approx(expected_cost)
    assert out["rows"][0]["net_ann_return"] == pytest.approx(
        out["gross_ann_return"] - expected_cost
    )


def test_cost_sensitivity_net_decreases_with_bps():
    dates = pd.date_range("2024-01-01", periods=2)
    scores = _scores_two_dates(
        [f"a{i}" for i in range(20)], [f"b{i}" for i in range(20)]
    )
    groups = _two_period_groups(0.01, 0.01)
    out = cost_sensitivity(groups, scores, dates, bps_per_side=(5, 10, 20, 30))
    nets = [row["net_ann_return"] for row in out["rows"]]
    assert nets == sorted(nets, reverse=True)
    assert len(set(nets)) == len(nets)


def test_time_split_is_chronological_and_non_overlapping():
    dates = pd.bdate_range("2020-01-01", periods=100)
    split = time_split(dates, 0.65)
    assert split.train_dates.max() < split.test_dates.min()
    assert len(split.train_dates) == 65
    assert len(split.test_dates) == 35
    assert set(split.train_dates).isdisjoint(split.test_dates)


def test_purge_overlapping_drops_cross_boundary_labels():
    dates = pd.bdate_range("2020-01-01", periods=30)
    boundary = dates[20]
    kept = purge_overlapping(list(dates[:20]), dates, horizon=5, boundary=boundary)
    assert dates[13] in kept
    assert dates[14] not in kept
    assert dates[19] not in kept


def test_winsorize_clips_only_factor_values():
    values = pd.Series([-100.0] + list(range(10)) + [100.0])
    clipped = winsorize_cross_section(values, (0.01, 0.99))
    assert clipped.min() > -100
    assert clipped.max() < 100
    assert values.min() == -100


def test_winsorize_keeps_sparse_discrete_events():
    values = pd.Series([0.0] * 198 + [-1.0, 1.0])
    clipped = winsorize_cross_section(values, (0.01, 0.99))
    assert (clipped != 0).sum() == 2
    assert clipped.min() == -1.0
    assert clipped.max() == 1.0


def test_winsorize_degenerate_constant_section_is_unchanged():
    values = pd.Series([0.0, 0.0, 0.0, np.nan])
    pd.testing.assert_series_equal(winsorize_cross_section(values), values)


def test_ic_metrics_known_values():
    series = pd.Series([0.1, 0.2, 0.3, 0.4])
    metrics = ic_metrics(series)
    assert metrics["n_sections"] == 4
    assert metrics["ic_mean"] == pytest.approx(0.25)
    assert metrics["icir"] == pytest.approx(0.25 / series.std(ddof=1))
    assert metrics["t_stat"] == pytest.approx(metrics["icir"] * 2)
    assert metrics["pos_ratio"] == 1.0
