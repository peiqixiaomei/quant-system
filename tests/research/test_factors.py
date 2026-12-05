"""Factor edge cases: suspension, listing age, ST handling, causal windows."""

from __future__ import annotations

import numpy as np
import pandas as pd

from research.data import MarketData, load_snapshot
from research.factors import get_factor
from tests.research.conftest import make_panel, write_sqlite


def test_rev5_formula_and_include_today(snapshot):
    market, _ = load_snapshot(snapshot)
    close = market.wide("close")
    values = get_factor("REV_5").compute(market)
    ts = market.dates[20]
    code = market.codes[0]
    expected = -(close.at[ts, code] / close.shift(5).at[ts, code] - 1.0)
    assert values.at[ts, code] == expected
    assert np.isnan(values.iloc[4, 0]), "not enough history"
    assert not np.isnan(values.iloc[5, 0])


def test_suspension_breaks_window(tmp_path, business_dates):
    codes = ["000001.SZ", "000002.SZ"]
    frame = make_panel(business_dates, codes)
    gap = business_dates[30]
    frame = frame[~((frame["code"] == codes[0]) & (frame["trade_date"] == gap))]
    path = write_sqlite(tmp_path / "gap.db", frame)
    market, _ = load_snapshot(path)
    values = get_factor("REV_5").compute(market)
    assert np.isnan(values.loc[business_dates[35], codes[0]])
    assert np.isnan(values.loc[business_dates[34], codes[0]])
    assert not np.isnan(values.loc[business_dates[36], codes[0]])
    assert not np.isnan(values.loc[business_dates[35], codes[1]])


def test_listing_age_requires_sixty_sessions(snapshot):
    market, _ = load_snapshot(snapshot)
    code = market.codes[0]
    frame = market.frame
    late = market.dates[70]
    trimmed = frame[~((frame["code"] == code) & (frame["trade_date"] < late))]
    rebuilt = MarketData(trimmed, as_of=market.as_of)
    eligible = rebuilt.eligible_universe()
    assert not eligible.loc[market.dates[70], code]
    assert eligible.loc[market.dates[129], code]
    assert eligible.loc[market.dates[128], market.codes[1]] is not False


def test_st_trans_uses_st_inclusive_universe(snapshot):
    market, _ = load_snapshot(snapshot)
    frame = market.frame.copy()
    code = market.codes[5]
    start = market.dates[80]
    frame.loc[(frame["code"] == code) & (frame["trade_date"] >= start), "is_st"] = 1
    rebuilt = MarketData(frame, as_of=market.as_of)
    values = get_factor("ST_TRANS").compute(rebuilt)
    assert values.loc[market.dates[99], code] == -1
    assert values.loc[market.dates[100], code] == 0
    assert values.loc[market.dates[120], code] == 0
    assert not rebuilt.eligible_universe().loc[market.dates[120], code]


def test_mom_skips_last_twenty_days(snapshot):
    market, _ = load_snapshot(snapshot)
    close = market.wide("close")
    values = get_factor("MOM_60_20").compute(market)
    ts = market.dates[100]
    code = market.codes[3]
    expected = close.shift(20).at[ts, code] / close.shift(60).at[ts, code] - 1.0
    assert values.at[ts, code] == expected
    assert np.isnan(values.iloc[59, 0])
    assert not np.isnan(values.iloc[60, 0])


def test_abturn_excludes_today_from_denominator(tmp_path, business_dates):
    codes = ["000001.SZ"]
    frame = make_panel(business_dates, codes)
    frame["turnover"] = np.arange(len(frame), dtype=float) + 1.0
    path = write_sqlite(tmp_path / "turn.db", frame)
    market, _ = load_snapshot(path)
    values = get_factor("ABTURN").compute(market)
    ts = market.dates[25]
    code = codes[0]
    today = frame.loc[frame["trade_date"] == ts, "turnover"].iloc[0]
    prior = frame.loc[
        (frame["trade_date"] < ts) & (frame["trade_date"] >= market.dates[5]), "turnover"
    ].mean()
    assert values.at[ts, code] == pytest_approx(np.log(today / prior))


def pytest_approx(value: float, rel: float = 1e-12):
    import pytest

    return pytest.approx(value, rel=rel)


def test_lowvol_uses_adjusted_close_returns(snapshot):
    market, _ = load_snapshot(snapshot)
    ret = market.wide("close").pct_change(fill_method=None)
    values = get_factor("LOWVOL_20").compute(market)
    ts = market.dates[50]
    code = market.codes[2]
    expected = -ret.loc[market.dates[31:51], code].std(ddof=1)
    assert values.at[ts, code] == pytest_approx(expected)


def test_factor_values_at_never_peeks(snapshot):
    market, _ = load_snapshot(snapshot)
    factor = get_factor("REV_5")
    as_of = market.dates[90]
    expected = factor.compute(market).loc[as_of]
    truncated, _ = load_snapshot(snapshot, as_of=as_of)
    pd.testing.assert_series_equal(factor.values_at(truncated, as_of), expected)


def test_oriented_panel_preserves_sparse_events_and_universe():
    from research.evaluate import EvalConfig, oriented_panel

    dates = pd.bdate_range("2024-01-01", periods=80)
    codes = [f"{i:06d}.SZ" for i in range(1, 41)]
    frame = make_panel(dates, codes)
    code = codes[0]
    frame.loc[(frame["code"] == code) & (frame["trade_date"] == dates[70]), "is_st"] = 1
    market = MarketData(frame, as_of=dates[-1])
    values = oriented_panel(get_factor("ST_TRANS"), market, EvalConfig())
    raw = get_factor("ST_TRANS").compute(market).loc[dates[70], code]
    assert raw == -1
    assert values.loc[dates[70], code] < 0
