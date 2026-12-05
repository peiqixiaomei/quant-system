"""复权口径校验：qfq 连续性、原始价可还原、因子单调；以及板别涨跌停价。"""
import pytest

from engine.data import DataStore
from engine.limits import limit_band_pct, limit_prices, open_limit_status
from tests.engine.conftest import make_bar


def _store(rows):
    return DataStore.from_rows(rows)


def test_valid_qfq_series_passes():
    # raw 价 10.00 / 10.10，因子 0.9 -> qfq 9.0 / 9.09；pre_close 与前一 close 一致
    rows = [
        make_bar("600000.SH", "2024-01-02", 9.0, 9.0, 9.0),
        make_bar("600000.SH", "2024-01-03", 9.09, 9.09, 9.0),
    ]
    for r, f in zip(rows, (0.9, 0.9)):
        r["adj_factor"] = f
    _store(rows).validate_adj_factor("600000.SH")


def test_discontinuous_qfq_rejected():
    rows = [
        make_bar("600000.SH", "2024-01-02", 9.0, 9.0, 9.0),
        make_bar("600000.SH", "2024-01-03", 9.5, 9.5, 9.2),   # pre_close 与昨收不符
    ]
    with pytest.raises(ValueError, match="qfq 序列不连续"):
        _store(rows).validate_adj_factor("600000.SH")


def test_raw_price_not_tick_multiple_rejected():
    rows = [make_bar("600000.SH", "2024-01-02", 9.03, 9.03, 9.0)]
    rows[0]["adj_factor"] = 0.9
    # 9.03 / 0.9 = 10.0333 非 0.01 整数倍
    with pytest.raises(ValueError, match="整数倍"):
        _store(rows).validate_adj_factor("600000.SH")


def test_decreasing_factor_rejected():
    rows = [
        make_bar("600000.SH", "2024-01-02", 9.0, 9.0, 9.0),
        make_bar("600000.SH", "2024-01-03", 9.0, 9.0, 9.0),
    ]
    rows[0]["adj_factor"] = 0.9
    rows[1]["adj_factor"] = 0.8
    with pytest.raises(ValueError, match="因子下降"):
        _store(rows).validate_adj_factor("600000.SH")


def test_null_adj_factor_skips_price_check():
    rows = [
        make_bar("600000.SH", "2024-01-02", 9.0, 9.0, 9.0),
        make_bar("600000.SH", "2024-01-03", 9.1, 9.1, 9.0),
    ]
    rows[0]["adj_factor"] = None
    rows[1]["adj_factor"] = None
    _store(rows).validate_adj_factor("600000.SH")


# ---------------------------------------------------------------- 板别与涨跌停价
@pytest.mark.parametrize("code,band", [
    ("600000.SH", 10.0), ("000001.SZ", 10.0),
    ("300001.SZ", 20.0), ("688001.SH", 20.0), ("920001.BJ", 30.0),
])
def test_limit_band(code, band):
    assert limit_band_pct(code) == band


def test_main_board_st_band_is_10_by_default():
    # 不传日期按最新规则：沪深主板 ST 均为 10%
    assert limit_band_pct("600000.SH", is_st=True) == 10.0
    assert limit_band_pct("600000.SH", is_st=True, trade_date="2026-07-03") == 5.0
    assert limit_band_pct("300001.SZ", is_st=True) == 20.0   # 创业板 ST 仍 20%


def test_limit_prices_round_half_up():
    up, dn = limit_prices(10.0, 10.0)
    assert (up, dn) == (11.0, 9.0)
    up, dn = limit_prices(3.33, 10.0)
    assert up == 3.66 and dn == 3.0        # 3.663 -> 3.66, 2.997 -> 3.00


def test_open_limit_status_uses_open_price():
    bar = DataStore.from_rows([
        make_bar("600000.SH", "2024-01-03", 11.0, 11.0, 10.0, high=11.0, low=11.0)
    ]).bar("600000.SH", "2024-01-03")
    assert open_limit_status(bar) == (True, False)
    bar2 = DataStore.from_rows([
        make_bar("600000.SH", "2024-01-03", 10.5, 11.0, 10.0, high=11.0, low=10.4)
    ]).bar("600000.SH", "2024-01-03")
    assert open_limit_status(bar2) == (False, False)   # 收盘涨停但开盘未封
