"""Data-layer tests: adjustment, bounds, look-ahead rejection, universe rules."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research.data import LookaheadError, MarketData, load_snapshot
from tests.research.conftest import make_panel, write_sqlite


def test_snapshot_loader_is_bounded_and_reports_provenance(snapshot):
    market, info = load_snapshot(snapshot)
    assert info.rows == len(market.frame)
    assert info.codes == market.frame["code"].nunique()
    assert len(info.sha256) == 64
    assert market.as_of == market.dates.max()
    assert market.wide("close").index.max() == market.as_of
    # 无换代码的快照：库级与映射口径相同，两个新字段都必须给出。
    assert info.codes_canonical == info.codes
    assert info.rows_canonical == info.rows
    assert info.as_dict()["codes_canonical"] == info.codes


def test_snapshot_counts_alias_code_once(tmp_path):
    """换代码：库级 codes 保留两个代码，映射口径只算一只（item 74 方案③）。"""
    from tests.research.conftest import make_panel, write_sqlite

    dates = pd.bdate_range("2024-01-01", periods=10)
    panel = make_panel(dates, ["300114.SZ", "302132.SZ", "000001.SZ"])
    path = write_sqlite(tmp_path / "alias.db", panel)

    from research.data import snapshot_info

    info = snapshot_info(path)
    # 库级：3 个代码、30 行（302132 切换日前的镜像行仍在盘上）。
    assert info.codes == 3
    assert info.rows == 30
    # 映射口径：300114 折叠进 302132，302132 切换日前的 10 行镜像丢弃。
    assert info.codes_canonical == 2
    assert info.rows_canonical == 20
    market, _ = load_snapshot(path)
    assert market.snapshot_summary()["codes"] == info.codes_canonical
    assert len(market.frame) == info.rows_canonical


def test_at_rejects_later_as_of(snapshot):
    market, _ = load_snapshot(snapshot)
    with pytest.raises(LookaheadError):
        market.at(market.as_of + pd.Timedelta(days=1))


def test_constructing_with_future_rows_raises(snapshot):
    market, _ = load_snapshot(snapshot)
    frame = market.frame
    with pytest.raises(LookaheadError, match="first late row"):
        MarketData(frame, as_of=market.as_of - pd.Timedelta(days=1))


def test_window_and_forward_return_assert_bounds(snapshot):
    market, _ = load_snapshot(snapshot)
    with pytest.raises(LookaheadError):
        market.window(None, market.dates[0], market.as_of + pd.Timedelta(days=1))
    future = market.forward_return(5)
    assert future.index.max() == market.as_of


def test_only_future_data_matches_full_at_as_of(tmp_path, business_dates):
    codes = ["000001.SZ", "000002.SZ"]
    full = make_panel(business_dates, codes)
    start, as_of = business_dates[50], business_dates[80]
    full_path = tmp_path / "full.db"
    from tests.research.conftest import write_sqlite

    write_sqlite(full_path, full)
    future_only = full[full["trade_date"] >= start]
    future_path = write_sqlite(tmp_path / "future.db", future_only)

    from research.data import MarketData
    from research.factors import get_factor

    full_market, _ = load_snapshot(full_path)
    future_market = MarketData.from_sqlite(future_path, as_of=as_of)
    factor = get_factor("REV_5")
    expected = factor.values_at(full_market, as_of)
    actual = factor.values_at(future_market, as_of)
    pd.testing.assert_series_equal(actual, expected)


def test_universe_rules(snapshot):
    market, _ = load_snapshot(snapshot)
    frame = market.frame.copy()
    code = market.codes[0]
    late = market.dates[70]
    frame = frame[~((frame["code"] == code) & (frame["trade_date"] < late))]
    suspended = market.codes[1]
    day = market.dates[100]
    frame.loc[
        (frame["code"] == suspended) & (frame["trade_date"] == day), "volume"
    ] = 0
    st_code = market.codes[2]
    frame.loc[
        (frame["code"] == st_code) & (frame["trade_date"] == day), "is_st"
    ] = 1
    unknown = market.codes[3]
    frame.loc[
        (frame["code"] == unknown) & (frame["trade_date"] == day), "is_st"
    ] = np.nan

    rebuilt = MarketData(frame, as_of=market.as_of)
    eligible = rebuilt.eligible_universe()
    assert not eligible.loc[late, code], "fewer than 60 listed sessions"
    assert not eligible.loc[day, suspended], "zero volume excluded"
    assert not eligible.loc[day, st_code], "ST excluded"
    assert not eligible.loc[day, unknown], "NULL ST excluded"
    inclusive = rebuilt.eligible_universe(include_st=True)
    assert inclusive.loc[day, st_code], "ST retained for ST_TRANS"
    assert not inclusive.loc[day, unknown], "unknown ST still excluded"


def test_adjusted_close_is_close_not_double_adjusted(tmp_path, business_dates):
    codes = ["600000.SH"]
    frame = make_panel(business_dates, codes)
    frame["adj_factor"] = 0.8
    frame["close"] = frame["close"] * 0.8
    path = tmp_path / "adj.db"
    from tests.research.conftest import write_sqlite

    write_sqlite(path, frame)
    market, _ = load_snapshot(path)
    expected = frame.pivot(
        index="trade_date", columns="code", values="close"
    ).rename_axis(index=None, columns=None)
    pd.testing.assert_frame_equal(market.wide("close"), expected)


def test_derived_float_market_cap(tmp_path, business_dates):
    codes = ["600000.SH"]
    frame = make_panel(business_dates, codes)
    frame["volume"] = 1_000_000
    frame["turnover"] = 2.0
    frame["adj_factor"] = 0.8
    frame["close"] = frame["close"] * 0.8
    path = write_sqlite(tmp_path / "mcap.db", frame)
    market, _ = load_snapshot(path)
    shares = market.float_shares()
    mcap = market.float_market_cap()
    assert np.allclose(shares.to_numpy(), 50_000_000)
    assert np.allclose(mcap.to_numpy(), 50_000_000 * (frame["close"] / 0.8).iloc[0])
