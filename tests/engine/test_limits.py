"""板幅按板块与日期判定，重点覆盖沪深主板 ST 的 2026-07-06 断点。"""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

import pandas as pd
import pytest

from engine.data import DataStore
from engine.limits import _as_date, limit_band_pct, limit_prices, open_limit_status
from tests.engine.conftest import make_bar


def test_sz_main_st_before_reform_is_5():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date="2026-07-03") == 5.0


def test_sz_main_st_on_reform_date_is_10():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date="2026-07-06") == 10.0


@pytest.mark.parametrize("trade_date", ["2026-07-03"])
def test_sh_main_st_is_5_before_reform(trade_date):
    assert limit_band_pct("600000.SH", is_st=True, trade_date=trade_date) == 5.0


@pytest.mark.parametrize("trade_date", ["2026-07-06", "2026-12-04"])
def test_sh_main_st_is_10_from_reform(trade_date):
    assert limit_band_pct("600000.SH", is_st=True, trade_date=trade_date) == 10.0


@pytest.mark.parametrize("code", ["300001.SZ", "688001.SH"])
def test_growth_board_st_stays_20(code):
    assert limit_band_pct(code, is_st=True, trade_date="2026-07-03") == 20.0
    assert limit_band_pct(code, is_st=True, trade_date="2026-07-06") == 20.0


def test_bj_st_stays_30():
    assert limit_band_pct("920001.BJ", is_st=True, trade_date="2026-07-06") == 30.0


def test_non_st_main_is_10():
    assert limit_band_pct("000001.SZ", is_st=False, trade_date="2026-07-03") == 10.0
    assert limit_band_pct("600000.SH", is_st=False, trade_date="2026-07-06") == 10.0


def test_none_date_means_latest_rules_sz_main_st_is_10():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=None) == 10.0
    assert limit_band_pct("000001.SZ", is_st=True) == 10.0


def test_date_object_matches_equivalent_string():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=date(2026, 7, 3)) == limit_band_pct(
        "000001.SZ", is_st=True, trade_date="2026-07-03"
    )
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=date(2026, 7, 6)) == limit_band_pct(
        "000001.SZ", is_st=True, trade_date="2026-07-06"
    )


def test_datetime_object_matches_equivalent_date():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=datetime(2026, 7, 3, 15, 0)) == 5.0
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=datetime(2026, 7, 6, 9, 30)) == 10.0


def test_pandas_timestamp_matches_equivalent_date():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=pd.Timestamp("2026-07-03")) == 5.0
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=pd.Timestamp("2026-07-06")) == 10.0


@pytest.mark.parametrize(
    "trade_date",
    ["2026-07-03", date(2026, 7, 3), datetime(2026, 7, 3, 15, 0), pd.Timestamp("2026-07-03")],
)
def test_all_date_types_return_same_band(trade_date):
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=trade_date) == 5.0


@pytest.mark.parametrize(
    "trade_date",
    ["2026-07-06", date(2026, 7, 6), datetime(2026, 7, 6, 15, 0), pd.Timestamp("2026-07-06")],
)
def test_all_date_types_return_same_band_after_reform(trade_date):
    assert limit_band_pct("000001.SZ", is_st=True, trade_date=trade_date) == 10.0


@pytest.mark.parametrize(
    "trade_date",
    ["2026-07-03", date(2026, 7, 3), datetime(2026, 7, 3, 15, 0), pd.Timestamp("2026-07-03")],
)
def test_as_date_normalizes_to_plain_date(trade_date):
    result = _as_date(trade_date)
    assert type(result) is date
    assert not isinstance(result, datetime)
    assert result == date(2026, 7, 3)


def test_missing_suffix_prefix_fallback():
    # 板幅不再区分沪/深，无后缀也按同一断点
    assert limit_band_pct("000001", is_st=True, trade_date="2026-07-03") == 5.0
    assert limit_band_pct("600000", is_st=True, trade_date="2026-07-06") == 10.0


def test_open_limit_status_sz_main_st_around_reform():
    before = DataStore.from_rows([make_bar("000001.SZ", "2026-07-03", 10.5, 10.5, 10.0)]).bar(
        "000001.SZ", "2026-07-03"
    )
    assert open_limit_status(before, is_st=True) == (True, False)

    on_reform_at_5pct = DataStore.from_rows(
        [make_bar("000001.SZ", "2026-07-06", 10.5, 10.5, 10.0)]
    ).bar("000001.SZ", "2026-07-06")
    assert open_limit_status(on_reform_at_5pct, is_st=True) == (False, False)

    on_reform_at_10pct = DataStore.from_rows(
        [make_bar("000001.SZ", "2026-07-06", 11.0, 11.0, 10.0)]
    ).bar("000001.SZ", "2026-07-06")
    assert open_limit_status(on_reform_at_10pct, is_st=True) == (True, False)


def test_limit_prices_low_price_rounds_half_up():
    assert limit_prices(0.90, 5.0) == (0.95, 0.86)


@pytest.mark.parametrize(
    ("pre_close", "band", "up", "down"),
    [
        (1.90, 5.0, 2.00, 1.81),
        (5.10, 5.0, 5.36, 4.85),
        (12.70, 5.0, 13.34, 12.07),
        (17.90, 5.0, 18.80, 17.01),
        (0.70, 5.0, 0.74, 0.67),
        (2.10, 5.0, 2.21, 2.00),
        (1.65, 10.0, 1.82, 1.49),
        (0.05, 30.0, 0.07, 0.04),
    ],
)
def test_limit_prices_exact_decimal_regressions(pre_close, band, up, down):
    assert limit_prices(pre_close, band) == (up, down)


def test_limit_prices_match_decimal_reference_for_all_cents():
    bands = (5, 10, 20, 30)
    mismatches = []
    for cents in range(1, 2000):
        pre_close = Decimal(cents) / 100
        for band in bands:
            b = Decimal(band)
            expected = (
                float(
                    (pre_close * (1 + b / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                ),
                float(
                    (pre_close * (1 - b / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                ),
            )
            actual = limit_prices(float(pre_close), float(band))
            if actual != expected:
                mismatches.append((pre_close, band, expected, actual))
    assert mismatches == []
