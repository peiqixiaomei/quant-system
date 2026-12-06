"""Pool event study: ladder rates, break rate, H1 sampling and accounting."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.matcher import FeeModel
from engine.limits import ST_REFORM_DATE, limit_band_pct
from research.pool_study import (
    H1Config,
    PoolData,
    break_rate,
    build_h1_sample,
    cusum_breakpoint,
    h1_test,
    ladder_base_rates,
    load_pool,
    net_returns,
    next_day_outcomes,
    rolling_break_rate,
)

CAL = pd.bdate_range("2024-01-01", periods=40)

#: Same date the engine uses; the study no longer defines its own copy.
SZ_ST_BAND_WIDENING = pd.Timestamp(ST_REFORM_DATE)


def _pool(rows: list[tuple[str, str, str, int | None]]) -> PoolData:
    frame = pd.DataFrame(rows, columns=["code", "trade_date", "limit_type", "board_count"])
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    frame["first_time"] = None
    frame["last_time"] = None
    return PoolData(pool=frame, calendar=CAL)


def _calendar_gap_pool() -> PoolData:
    """Promotion must use the trading calendar, not the pool's own dates."""
    day = {d: str(d.date()) for d in CAL[:6]}
    rows = [
        ("000001.SZ", day[CAL[0]], "up", 1),
        # CAL[1] has no pool rows at all: a hole, so CAL[0] rows are unobservable.
        ("000001.SZ", day[CAL[2]], "up", 2),
        ("000002.SZ", day[CAL[0]], "up", 1),
        ("000002.SZ", day[CAL[2]], "up", 2),
        # A later pair with no hole between them is the observable case.
        ("000003.SZ", day[CAL[2]], "up", 1),
        ("000003.SZ", day[CAL[3]], "up", 2),
    ]
    return _pool(rows)


def test_promotion_skips_rows_whose_next_day_is_a_pool_hole():
    data = _calendar_gap_pool()
    table = ladder_base_rates(data).set_index("board")
    # CAL[0] rows look "unpromoted" only because CAL[1] was never captured, so
    # they are dropped rather than counted as failures.
    assert table.loc[1, "n"] == 1
    assert table.loc[1, "promoted"] == 1
    assert table.loc[1, "rate"] == pytest.approx(1.0)
    assert table.attrs["unobservable"] == 2


def test_promotion_requires_exactly_k_plus_one():
    day = {d: str(d.date()) for d in CAL[:4]}
    data = _pool(
        [
            ("000001.SZ", day[CAL[0]], "up", 2),
            ("000001.SZ", day[CAL[1]], "up", 5),  # jumped two boards
        ]
    )
    table = ladder_base_rates(data).set_index("board")
    assert table.loc[2, "promoted"] == 0


def test_last_calendar_day_is_dropped_not_counted_as_failure():
    data = _pool(
        [
            ("000001.SZ", str(CAL[0].date()), "up", 1),
            ("000001.SZ", str(CAL[1].date()), "up", 2),
            ("000002.SZ", str(CAL[-1].date()), "up", 1),  # no next day: unobservable
        ]
    )
    table = ladder_base_rates(data).set_index("board")
    # Only the CAL[0] row is scored; the CAL[-1] row has no observable outcome.
    assert table.loc[1, "n"] == 1
    assert table.loc[1, "promoted"] == 1


def test_break_rate_excludes_down_and_ignores_days_before_up_starts():
    day = {d: str(d.date()) for d in CAL[:5]}
    data = _pool(
        [
            # Only break rows before up starts: must not enter the ratio.
            ("000001.SZ", day[CAL[0]], "break", None),
            ("000002.SZ", day[CAL[0]], "break", None),
            ("000001.SZ", day[CAL[1]], "up", 1),
            ("000002.SZ", day[CAL[1]], "break", None),
            ("000003.SZ", day[CAL[1]], "down", None),
        ]
    )
    yearly = break_rate(data, by="year")
    assert len(yearly) == 1
    assert int(yearly.iloc[0]["up"]) == 1
    assert int(yearly.iloc[0]["break"]) == 1
    assert yearly.iloc[0]["break_rate"] == pytest.approx(0.5)


def test_break_rate_has_no_rows_before_the_pool_starts():
    day = {d: str(d.date()) for d in CAL[:2]}
    data = _pool([("000001.SZ", day[CAL[1]], "up", 1)])
    yearly = break_rate(data, by="year")
    assert len(yearly) == 1


def test_rolling_break_rate_is_nan_until_full_window():
    rows = []
    for i, d in enumerate(CAL[:30]):
        rows.append(("000001.SZ", str(d.date()), "up", 1))
        if i % 2 == 0:
            rows.append(("000002.SZ", str(d.date()), "break", None))
    data = _pool(rows)
    rolling = rolling_break_rate(data, window=10)
    assert rolling.iloc[:9].isna().all()
    assert rolling.iloc[9:].notna().any()


def test_cusum_breakpoint_finds_a_clean_shift():
    values = [0.6] * 30 + [0.4] * 30
    found = cusum_breakpoint(values)
    assert found["index"] == 30
    assert found["left_mean"] == pytest.approx(0.6)
    assert found["right_mean"] == pytest.approx(0.4)


def test_cusum_needs_enough_points():
    found = cusum_breakpoint([0.5] * 5)
    assert found["index"] is None
    assert found["reason"] == "too few points"


def _entry_frame() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Wide opens and long-form bars for a single 3-board candidate."""
    codes = ["000001.SZ", "000002.SZ"]
    opens = pd.DataFrame(index=CAL, columns=codes, dtype=float)
    opens.loc[:, :] = 10.0
    # Candidate rises 10% over the holding window; the market is flat.
    opens.loc[CAL[6], "000001.SZ"] = 11.0
    long = []
    for code in codes:
        for d in CAL:
            px = float(opens.loc[d, code])
            long.append(
                {
                    "code": code,
                    "trade_date": d,
                    "open": px,
                    "pre_close": px,
                    "is_st": 0,
                }
            )
    long_df = pd.DataFrame(long).set_index(["code", "trade_date"]).sort_index()
    return opens, long_df


def _one_candidate(day_index: int = 0, board: int = 3) -> PoolData:
    data = _pool([("000001.SZ", str(CAL[day_index].date()), "up", board)])
    # Give the market a second name so the benchmark is defined.
    extra = pd.DataFrame(
        [{"code": "000002.SZ", "trade_date": CAL[day_index], "limit_type": "up", "board_count": 1,
          "first_time": None, "last_time": None}]
    )
    return PoolData(pool=pd.concat([data.pool, extra], ignore_index=True), calendar=CAL)


def test_h1_sample_filters_and_accounts_for_every_drop():
    opens, long_df = _entry_frame()
    data = _one_candidate()
    cfg = H1Config()
    sample, counts = build_h1_sample(
        data, opens, long_df, cfg, start=str(CAL[0].date()), end=str(CAL[-1].date())
    )
    assert counts["pool_candidates"] == 1
    assert counts["entered"] == len(sample) == 1
    assert counts["dropped_no_entry_bar"] == 0
    assert sample.iloc[0]["board"] == 3
    assert sample.iloc[0]["entry_date"] == CAL[1]
    assert sample.iloc[0]["exit_date"] == CAL[6]
    assert sample.iloc[0]["gross_return"] == pytest.approx(0.10)


def test_h1_rejects_entries_that_open_at_the_limit_up_price():
    opens, long_df = _entry_frame()
    long_df = long_df.copy()
    # T+1 opens at exactly +10%: the matcher would refuse this buy.
    long_df.loc[("000001.SZ", CAL[1]), "open"] = 11.0
    long_df.loc[("000001.SZ", CAL[1]), "pre_close"] = 10.0
    data = _one_candidate()
    cfg = H1Config()
    sample, counts = build_h1_sample(
        data, opens, long_df, cfg, start=str(CAL[0].date()), end=str(CAL[-1].date())
    )
    assert counts["dropped_limit_up_open"] == 1
    assert sample.empty


def test_shenzhen_st_band_widens_on_the_break_date():
    """Shenzhen ST: 5% before 2026-07-06, 10% from it onward."""
    before = (SZ_ST_BAND_WIDENING - pd.Timedelta(days=3)).date()
    assert limit_band_pct("000001.SZ", True, before) == 5.0
    assert limit_band_pct("000001.SZ", True, SZ_ST_BAND_WIDENING.date()) == 10.0
    assert limit_band_pct("002001.SZ", True, before) == 5.0
    assert limit_band_pct("002001.SZ", True, SZ_ST_BAND_WIDENING.date()) == 10.0


def test_shanghai_st_band_widens_on_the_same_break_date():
    """Shanghai main-board ST shares the same break date as Shenzhen."""
    before = (SZ_ST_BAND_WIDENING - pd.Timedelta(days=3)).date()
    assert limit_band_pct("600001.SH", True, before) == 5.0
    assert limit_band_pct("600001.SH", True, SZ_ST_BAND_WIDENING.date()) == 10.0
    assert limit_band_pct("601001.SH", True, SZ_ST_BAND_WIDENING.date()) == 10.0


def test_bands_for_growth_and_non_st_are_unchanged():
    day = SZ_ST_BAND_WIDENING.date()
    assert limit_band_pct("300001.SZ", True, day) == 20.0
    assert limit_band_pct("688001.SH", True, day) == 20.0
    assert limit_band_pct("920001.BJ", True, day) == 30.0
    assert limit_band_pct("000001.SZ", False, day) == 10.0
    assert limit_band_pct("600001.SH", False, day) == 10.0


def test_limit_up_price_rounds_half_up_not_to_even():
    """A cheap stock must round up, where ``round()`` on a float rounds down."""
    from research.pool_study import _limit_up_price

    before = SZ_ST_BAND_WIDENING - pd.Timedelta(days=3)
    # 0.70 * 1.05 = 0.735 exactly.  round(0.70 * 1.05, 2) returns 0.73 because
    # the float product is 0.7349999999999999; the real limit price is 0.74.
    assert round(0.70 * 1.05, 2) == 0.73
    assert _limit_up_price(0.70, "000001.SZ", before, True) == 0.74
    # Same trap at the 10% band: 0.95 * 1.10 = 1.045.
    assert round(0.95 * 1.10, 2) == 1.04
    assert _limit_up_price(0.95, "000001.SZ", SZ_ST_BAND_WIDENING, True) == 1.05
    # After the widening the band is 10%, so 0.90 -> 0.99.
    assert _limit_up_price(0.90, "000001.SZ", SZ_ST_BAND_WIDENING, True) == 0.99


def _st_entry_case(calendar: pd.DatetimeIndex, open_multiple: float):
    """A Shenzhen ST candidate whose T+1 opens at ``pre_close * open_multiple``."""
    codes = ["000001.SZ", "000002.SZ"]
    opens = pd.DataFrame(index=calendar, columns=codes, dtype=float)
    opens.loc[:, :] = 10.0
    opens.loc[calendar[6], "000001.SZ"] = 11.0
    long = []
    for code in codes:
        for d in calendar:
            px = float(opens.loc[d, code])
            long.append(
                {
                    "code": code,
                    "trade_date": d,
                    "open": px,
                    "pre_close": px,
                    "is_st": 0,
                }
            )
    long_df = pd.DataFrame(long).set_index(["code", "trade_date"]).sort_index()
    entry = ("000001.SZ", calendar[1])
    long_df.loc[entry, "open"] = 10.0 * open_multiple
    long_df.loc[entry, "pre_close"] = 10.0
    long_df.loc[entry, "is_st"] = 1
    pool = pd.DataFrame(
        [
            {"code": "000001.SZ", "trade_date": calendar[0], "limit_type": "up",
             "board_count": 3, "first_time": None, "last_time": None},
            {"code": "000002.SZ", "trade_date": calendar[0], "limit_type": "up",
             "board_count": 1, "first_time": None, "last_time": None},
        ]
    )
    return opens, long_df, PoolData(pool=pool, calendar=calendar)


def test_shenzhen_st_five_percent_is_still_a_limit_up_before_the_widening():
    """Before 2026-07-06 the Shenzhen ST band is 5%, so +5% opens are refused."""
    calendar = pd.bdate_range("2024-01-01", periods=40)
    opens, long_df, data = _st_entry_case(calendar, 1.05)
    sample, counts = build_h1_sample(
        data, opens, long_df, H1Config(),
        start=str(calendar[0].date()), end=str(calendar[-1].date()),
    )
    assert counts["dropped_limit_up_open"] == 1
    assert sample.empty


def test_shenzhen_st_five_percent_is_fillable_after_the_widening():
    """From 2026-07-06 the band is 10%, so a +5% open is no longer a limit-up."""
    calendar = pd.bdate_range(SZ_ST_BAND_WIDENING, periods=40)
    opens, long_df, data = _st_entry_case(calendar, 1.05)
    sample, counts = build_h1_sample(
        data, opens, long_df, H1Config(),
        start=str(calendar[0].date()), end=str(calendar[-1].date()),
    )
    assert counts["dropped_limit_up_open"] == 0
    assert counts["entered"] == 1
    assert sample.iloc[0]["entry_open"] == pytest.approx(10.5)


def test_shenzhen_st_ten_percent_is_a_limit_up_after_the_widening():
    """The widened band is exactly 10%, so +10% must still be refused."""
    calendar = pd.bdate_range(SZ_ST_BAND_WIDENING, periods=40)
    opens, long_df, data = _st_entry_case(calendar, 1.10)
    sample, counts = build_h1_sample(
        data, opens, long_df, H1Config(),
        start=str(calendar[0].date()), end=str(calendar[-1].date()),
    )
    assert counts["dropped_limit_up_open"] == 1
    assert sample.empty


def test_h1_uses_only_board_min_and_above():
    opens, long_df = _entry_frame()
    data = _one_candidate(board=2)
    cfg = H1Config()
    sample, counts = build_h1_sample(
        data, opens, long_df, cfg, start=str(CAL[0].date()), end=str(CAL[-1].date())
    )
    assert counts["pool_candidates"] == 0
    assert sample.empty


def test_h1_insufficient_sample_when_nothing_enters():
    result = h1_test(pd.DataFrame(), FeeModel(), H1Config())
    assert result["status"] == "insufficient_sample"
    assert result["n"] == 0


def test_h1_pass_requires_both_significance_and_negative_mean():
    cfg = H1Config()
    base = {
        "code": "000001.SZ",
        "signal_date": CAL[0],
        "entry_date": CAL[1],
        "exit_date": CAL[6],
        "board": 3,
        "entry_open": 10.0,
        "exit_open": 9.0,
        "gross_return": -0.10,
        "benchmark": 0.0,
    }
    rng = np.random.default_rng(7)
    # A constant series has zero HAC variance, which the engine treats as
    # untestable (t=0, p=1).  Use a noisy but clearly negative sample.
    exits = 9.0 + rng.normal(0.0, 0.15, size=60)
    losing = pd.DataFrame([{**base, "code": f"{i:06d}.SZ"} for i in range(60)])
    losing["exit_open"] = exits
    losing["gross_return"] = exits / 10.0 - 1
    result = h1_test(losing, FeeModel(), cfg)
    assert result["mean_excess"] < 0
    assert result["status"] == "tested_pass"

    winning = losing.copy()
    winning["exit_open"] = 11.0 + rng.normal(0.0, 0.15, size=60)
    winning["gross_return"] = winning["exit_open"] / 10.0 - 1
    result = h1_test(winning, FeeModel(), cfg)
    assert result["mean_excess"] > 0
    assert result["status"] == "tested_fail"


def test_net_returns_are_below_gross_by_costs():
    sample = pd.DataFrame(
        {
            "entry_open": [10.0] * 5,
            "exit_open": [10.0] * 5,
            "gross_return": [0.0] * 5,
        }
    )
    net = net_returns(sample, FeeModel(), 5.0)
    assert (net < 0).all()
    # Slippage alone is 2*5bps; fees add more on top.
    assert (net < -0.001).all()


def _write_db(path: Path, pool: pd.DataFrame, bars: pd.DataFrame) -> Path:
    con = sqlite3.connect(path)
    try:
        pool.to_sql("limit_up_pool", con, index=False, if_exists="replace")
        bars.to_sql("stock_daily", con, index=False, if_exists="replace")
        con.execute("CREATE TABLE stock_industry (code TEXT, sector_code TEXT)")
        con.commit()
    finally:
        con.close()
    return path


def test_load_pool_reads_both_tables_and_marks_missing_days(tmp_path: Path):
    pool = pd.DataFrame(
        [
            {"code": "000001.SZ", "trade_date": "2024-01-02", "limit_type": "up", "board_count": 1,
             "first_time": None, "last_time": None},
            {"code": "000001.SZ", "trade_date": "2024-01-04", "limit_type": "up", "board_count": 2,
             "first_time": None, "last_time": None},
        ]
    )
    bars = pd.DataFrame(
        [{"code": "000001.SZ", "trade_date": str(d.date()), "open": 10.0} for d in CAL[:5]]
    )
    path = _write_db(tmp_path / "mini.db", pool, bars)
    data = load_pool(path)
    assert len(data.pool) == 2
    assert len(data.calendar) == 5
    # 2024-01-03 is in the calendar but absent from the pool.
    assert [str(d.date()) for d in data.missing_dates] == ["2024-01-03"]


def test_break_rate_yearly_matches_hand_computation():
    day = {d: str(d.date()) for d in CAL[:6]}
    data = _pool(
        [
            ("000001.SZ", day[CAL[0]], "up", 1),
            ("000002.SZ", day[CAL[0]], "up", 1),
            ("000003.SZ", day[CAL[0]], "break", None),
            ("000004.SZ", day[CAL[1]], "up", 1),
            ("000005.SZ", day[CAL[1]], "break", None),
            ("000006.SZ", day[CAL[1]], "break", None),
            ("000007.SZ", day[CAL[1]], "down", None),
        ]
    )
    yearly = break_rate(data, by="year").iloc[0]
    assert int(yearly["up"]) == 3
    assert int(yearly["break"]) == 3
    assert yearly["break_rate"] == pytest.approx(0.5)
    monthly = break_rate(data, by="month")
    assert monthly["break_rate"].iloc[0] == pytest.approx(0.5)


def test_break_rate_can_exclude_extreme_days():
    day = {d: str(d.date()) for d in CAL[:6]}
    data = _pool(
        [
            # A normal day: 1 up, 1 break -> 50%.
            ("000001.SZ", day[CAL[0]], "up", 1),
            ("000002.SZ", day[CAL[0]], "break", None),
            # An extreme day with no breaks at all.
            ("000003.SZ", day[CAL[1]], "up", 1),
            ("000004.SZ", day[CAL[1]], "up", 1),
            ("000005.SZ", day[CAL[1]], "up", 1),
        ]
    )
    combined = break_rate(data, by="year").iloc[0]
    # 4 up rows and 1 break row across the two days.
    assert int(combined["up"]) == 4
    assert combined["break_rate"] == pytest.approx(1 / 5)
    without = break_rate(data, by="year", exclude=[day[CAL[1]]]).iloc[0]
    assert int(without["up"]) == 1
    assert without["break_rate"] == pytest.approx(0.5)


def test_next_day_outcomes_separates_promotion_break_limit_down_and_absence():
    day = {d: str(d.date()) for d in CAL[:6]}
    data = _pool(
        [
            # Same board-1 cohort on CAL[0]; four different next-day outcomes.
            ("000001.SZ", day[CAL[0]], "up", 1),
            ("000001.SZ", day[CAL[1]], "up", 2),
            ("000002.SZ", day[CAL[0]], "up", 1),
            ("000002.SZ", day[CAL[1]], "break", None),
            ("000003.SZ", day[CAL[0]], "up", 1),
            ("000003.SZ", day[CAL[1]], "down", None),
            ("000004.SZ", day[CAL[0]], "up", 1),
            # 000004 has no CAL[1] row at all -> absent, not "flat".
        ]
    )
    table = next_day_outcomes(data).set_index("board")
    row = table.loc[1]
    assert int(row["n"]) == 4
    assert int(row["promoted"]) == 1
    assert int(row["broke"]) == 1
    assert int(row["limit_down"]) == 1
    assert int(row["absent"]) == 1
    assert row["promoted_share"] == pytest.approx(0.25)
    # Shares must add to 1: no outcome is silently dropped.
    shares = sum(row[f"{c}_share"] for c in ("promoted", "broke", "limit_down", "absent"))
    assert shares == pytest.approx(1.0)


def test_next_day_outcomes_drops_rows_whose_next_day_is_a_pool_hole():
    day = {d: str(d.date()) for d in CAL[:6]}
    data = _pool(
        [
            ("000001.SZ", day[CAL[0]], "up", 1),
            # CAL[1] has no pool rows: the next day is unobservable.
            ("000001.SZ", day[CAL[2]], "up", 2),
        ]
    )
    table = next_day_outcomes(data).set_index("board")
    # The CAL[0] row is dropped (its next day is a hole) so board 1 disappears;
    # the CAL[2] row survives because its next day, CAL[3], was captured.
    assert 1 not in table.index
    assert int(table.loc[2, "n"]) == 1


def test_h1_runner_refuses_board_biased_sample(tmp_path: Path):
    """The gate must fire on a Shenzhen-only sample instead of spending the test window."""
    from research.pool_h1 import run_h1

    pool_rows = [
        {
            "code": f"600{ i:03d}.SH",
            "trade_date": "2024-03-01",
            "limit_type": "up",
            "board_count": 3,
            "first_time": None,
            "last_time": None,
        }
        for i in range(200)
    ]
    pool_rows.append(
        {
            "code": "000001.SZ",
            "trade_date": "2024-03-01",
            "limit_type": "up",
            "board_count": 3,
            "first_time": None,
            "last_time": None,
        }
    )
    bars = pd.DataFrame(
        [
            {
                "code": "000001.SZ",
                "trade_date": str(d.date()),
                "open": 10.0,
                "pre_close": 9.9,
                "is_st": 0,
            }
            for d in CAL[:12]
        ]
    )
    path = _write_db(tmp_path / "biased.db", pd.DataFrame(pool_rows), bars)
    with pytest.raises(SystemExit) as excinfo:
        run_h1(path)
    message = str(excinfo.value)
    assert "refusing" in message
    assert "600" in message


def test_h1_test_can_be_labelled_exploratory():
    """A window that was already looked at must not claim tested_pass."""
    rng = np.random.default_rng(7)
    exits = 9.5 + rng.normal(0, 0.02, 30)
    sample = pd.DataFrame(
        {
            "entry_open": [10.0] * 30,
            "exit_open": exits,
            "gross_return": exits / 10.0 - 1,
            "benchmark": [0.0] * 30,
        }
    )
    raw = h1_test(sample, FeeModel(), H1Config())
    assert raw["status"] == "tested_pass"
    relabelled = h1_test(sample, FeeModel(), H1Config(), label="exploratory")
    assert relabelled["status"] == "exploratory"
    # The numbers stay; only the claim changes.
    assert relabelled["mean_excess"] == pytest.approx(raw["mean_excess"])


def test_confirmatory_mode_reports_insufficient_sample_before_any_forward_day(tmp_path: Path):
    """No trading day after the freeze date yet -> insufficient_sample, not a verdict."""
    from research.pool_h1 import run_h1

    rows = [
        {
            "code": f"{prefix}{i:03d}.SZ",
            "trade_date": str(d.date()),
            "limit_type": "up",
            "board_count": 3,
            "first_time": None,
            "last_time": None,
        }
        for prefix in ("000", "001", "002")
        for i in range(40)
        for d in CAL[:3]
    ]
    bars = pd.DataFrame(
        [
            {
                "code": row["code"],
                "trade_date": row["trade_date"],
                "open": 10.0,
                "pre_close": 9.9,
                "is_st": 0,
            }
            for row in rows
        ]
    )
    path = _write_db(tmp_path / "noforward.db", pd.DataFrame(rows), bars)
    result = run_h1(path, confirmatory=True)
    assert result["mode"] == "confirmatory-deferred"
    assert result["status"] == "insufficient_sample"
    assert result["window"] is None
    assert "after" in result["reason"]


def _forward_db(path: Path, *, days: int = 20, codes: int = 40) -> Path:
    """A database whose calendar starts after the plan freeze date."""
    calendar = pd.bdate_range("2026-12-07", periods=days)
    rows = [
        {
            "code": f"000{i:03d}.SZ",
            "trade_date": str(calendar[0].date()),
            "limit_type": "up",
            "board_count": 3,
            "first_time": None,
            "last_time": None,
        }
        for i in range(codes)
    ]
    bars = pd.DataFrame(
        [
            {
                "code": f"000{i:03d}.SZ",
                "trade_date": str(d.date()),
                "open": 10.0 + 0.01 * j,
                "pre_close": 9.9,
                "is_st": 0,
            }
            for i in range(codes)
            for j, d in enumerate(calendar)
        ]
    )
    return _write_db(path, pd.DataFrame(rows), bars)


def test_second_confirmatory_run_is_demoted_to_exploratory(tmp_path: Path, monkeypatch):
    """The window is spent once; a repeat read cannot claim tested_pass again."""
    import research.pool_h1 as h1

    ledger = tmp_path / ".h1_confirmatory_run"
    monkeypatch.setattr(h1, "RUN_LEDGER", ledger)
    db = _forward_db(tmp_path / "forward.db")

    first = h1.run_h1(db, confirmatory=True)
    assert ledger.is_file()
    assert first["spent_now"] is True
    assert first["already_spent"] is None
    assert first["test"]["status"] in {"tested_pass", "tested_fail"}

    second = h1.run_h1(db, confirmatory=True)
    assert second["mode"] == "exploratory"
    assert second["test"]["status"] == "exploratory"
    assert second["already_spent"] is not None
    assert second["spent_now"] is False
    # The numbers are unchanged; only the claim is demoted.
    assert second["test"]["mean_excess"] == pytest.approx(first["test"]["mean_excess"])
    # The ledger keeps the *first* run, not the second.
    assert "first_run_at" in ledger.read_text(encoding="utf-8")


def test_ledger_records_window_and_snapshot_sha(tmp_path: Path, monkeypatch):
    import research.pool_h1 as h1

    ledger = tmp_path / ".h1_confirmatory_run"
    monkeypatch.setattr(h1, "RUN_LEDGER", ledger)
    db = _forward_db(tmp_path / "forward2.db")
    h1.run_h1(db, confirmatory=True)

    text = ledger.read_text(encoding="utf-8")
    assert "window=2026-12-07.." in text
    assert "snapshot_sha256=" in text
    assert len(text.splitlines()) == 4


def test_force_and_confirmatory_are_mutually_exclusive(tmp_path: Path):
    """--force must not let a board-biased sample burn the confirmatory window."""
    import research.pool_h1 as h1

    rows = [
        {
            "code": "000001.SZ",
            "trade_date": "2024-03-01",
            "limit_type": "up",
            "board_count": 3,
            "first_time": None,
            "last_time": None,
        }
    ]
    bars = pd.DataFrame(
        [
            {
                "code": "000001.SZ",
                "trade_date": str(d.date()),
                "open": 10.0,
                "pre_close": 9.9,
                "is_st": 0,
            }
            for d in CAL[:12]
        ]
    )
    path = _write_db(tmp_path / "biased2.db", pd.DataFrame(rows), bars)
    with pytest.raises(ValueError) as excinfo:
        h1.run_h1(path, force=True, confirmatory=True)
    assert "does not accept a degraded sample" in str(excinfo.value)


def test_empty_confirmatory_sample_does_not_write_ledger(tmp_path: Path, monkeypatch):
    """A window with no fillable entry is not consumed."""
    import research.pool_h1 as h1

    ledger = tmp_path / ".h1_confirmatory_run"
    monkeypatch.setattr(h1, "RUN_LEDGER", ledger)
    calendar = pd.bdate_range("2026-12-07", periods=20)
    rows = [
        {
            "code": f"000{i:03d}.SZ",
            "trade_date": str(calendar[0].date()),
            "limit_type": "up",
            "board_count": 3,
            "first_time": None,
            "last_time": None,
        }
        for i in range(40)
    ]
    # Every open is at the limit-up price, so the matcher rejects every buy.
    bars = pd.DataFrame(
        [
            {
                "code": f"000{i:03d}.SZ",
                "trade_date": str(d.date()),
                "open": 11.0,
                "pre_close": 10.0,
                "is_st": 0,
            }
            for i in range(40)
            for d in calendar
        ]
    )
    path = _write_db(tmp_path / "nofill.db", pd.DataFrame(rows), bars)
    result = h1.run_h1(path, confirmatory=True)
    assert result["test"]["status"] == "insufficient_sample"
    assert result["spent_now"] is False
    assert not ledger.exists()


def test_thin_confirmatory_sample_does_not_write_ledger(tmp_path: Path, monkeypatch):
    """n below the floor cannot produce a verdict, so it must not consume the window."""
    import research.pool_h1 as h1

    ledger = tmp_path / ".h1_confirmatory_run"
    monkeypatch.setattr(h1, "RUN_LEDGER", ledger)
    db = _forward_db(tmp_path / "thin.db", codes=5)
    result = h1.run_h1(db, confirmatory=True)
    assert result["test"]["status"] == "insufficient_sample"
    assert result["test"]["n"] == 5
    assert result["spent_now"] is False
    assert not ledger.exists()
    # The numbers are still reported so the reader can see how thin it was.
    assert result["test"]["n"] < h1.MIN_SAMPLE_N
