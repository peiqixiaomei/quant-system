"""板幅按板块与日期判定，重点覆盖深市主板 ST 的 2026-07-06 断点。"""

from datetime import date

import pytest

from engine.data import DataStore
from engine.limits import limit_band_pct, limit_prices, open_limit_status
from tests.engine.conftest import make_bar


def test_sz_main_st_before_reform_is_5():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date="2026-07-03") == 5.0


def test_sz_main_st_on_reform_date_is_10():
    assert limit_band_pct("000001.SZ", is_st=True, trade_date="2026-07-06") == 10.0


@pytest.mark.parametrize("trade_date", ["2026-07-03", "2026-07-06", "2026-12-04"])
def test_sh_main_st_stays_5(trade_date):
    assert limit_band_pct("600000.SH", is_st=True, trade_date=trade_date) == 5.0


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


def test_missing_suffix_prefix_fallback():
    assert limit_band_pct("000001", is_st=True, trade_date="2026-07-03") == 5.0
    assert limit_band_pct("600000", is_st=True, trade_date="2026-07-06") == 5.0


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
