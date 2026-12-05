"""撮合规则：T+1、涨跌停、费用、滑点、整手。全部手算对照。"""
import pytest

from engine.data import DataStore
from engine.matcher import FeeModel, Matcher, Order, RejectedError
from engine.portfolio import Portfolio
from tests.engine.conftest import make_bar


# ---------------------------------------------------------------- 费用
def test_fee_commission_min_and_stamp():
    fees = FeeModel()
    # 小额买入：佣金取最低 5 元，无印花税
    b = fees.breakdown("buy", 10_000.0)
    assert b["commission"] == 5.0
    assert b["stamp_duty"] == 0.0
    assert b["transfer_fee"] == 0.1          # 10000 * 0.1/10000
    assert b["total"] == 5.1

    # 大额卖出：佣金按万 2.5，印花税千 1
    b = fees.breakdown("sell", 1_000_000.0)
    assert b["commission"] == 250.0
    assert b["stamp_duty"] == 1000.0
    assert b["transfer_fee"] == 10.0
    assert b["total"] == 1260.0


def test_fee_zero_notional():
    assert FeeModel().total("buy", 0) == 0.0


# ---------------------------------------------------------------- T+1
def _store_with(rows):
    return DataStore.from_rows(rows)


def test_t1_same_day_sell_rejected():
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 9.9),
        make_bar("600000.SH", "2024-01-03", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-04", 10.0, 10.0, 10.0),
    ]
    store = _store_with(rows)
    m, pf = Matcher(slippage_bps=0), Portfolio(100_000)
    acc = store.access("2024-01-03")
    # 1/3 开盘买入（信号日 1/2）
    m.execute([Order("600000.SH", "buy", 1000, "2024-01-02")], "2024-01-03", acc, pf)
    assert pf.qty("600000.SH") == 1000
    assert pf.available("600000.SH") == 0        # 当日买入不可卖
    # 同日卖出被拒（无可卖）
    fills = m.execute([Order("600000.SH", "sell", 1000, "2024-01-02")],
                      "2024-01-03", acc, pf)
    assert fills[0].status == "rejected"
    # 次日结算后可卖
    pf.settle()
    assert pf.available("600000.SH") == 1000


def test_signal_same_day_execution_raises():
    rows = [make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 9.9)]
    store = _store_with(rows)
    m, pf = Matcher(), Portfolio(100_000)
    with pytest.raises(RejectedError):
        m.execute([Order("600000.SH", "buy", 100, "2024-01-02")],
                  "2024-01-02", store.access("2024-01-02"), pf)


# ---------------------------------------------------------------- 涨跌停
def test_limit_up_buy_rejected():
    # pre_close=10，涨停价 11.00（主板 10%），开盘 11.00 即涨停
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 11.0, 11.0, 10.0, high=11.0, low=11.0,
                 is_limit_up=True),
    ]
    store = _store_with(rows)
    m, pf = Matcher(slippage_bps=0), Portfolio(100_000)
    fills = m.execute([Order("600000.SH", "buy", 100, "2024-01-02")],
                      "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].status == "rejected"
    assert "涨停" in fills[0].reason


def test_limit_down_sell_rejected():
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 9.0, 9.0, 10.0, high=9.0, low=9.0,
                 is_limit_down=True),
    ]
    store = _store_with(rows)
    m, pf = Matcher(slippage_bps=0), Portfolio(100_000)
    acc = store.access("2024-01-02")
    m.execute([Order("600000.SH", "buy", 100, "2024-01-01")], "2024-01-02", acc, pf)
    pf.settle()
    fills = m.execute([Order("600000.SH", "sell", 100, "2024-01-02")],
                      "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].status == "rejected"
    assert "跌停" in fills[0].reason


def test_limit_buy_allowed_with_extra_slippage():
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 11.0, 11.0, 10.0, high=11.0, low=11.0,
                 is_limit_up=True),
    ]
    store = _store_with(rows)
    m = Matcher(slippage_bps=0, allow_limit_buy=True, limit_slippage_bps=10)
    pf = Portfolio(100_000)
    fills = m.execute([Order("600000.SH", "buy", 100, "2024-01-02")],
                      "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].status == "filled"
    # 11.0 * (1 + 10/10000)
    assert fills[0].price == pytest.approx(11.011, rel=1e-9)


# ---------------------------------------------------------------- 滑点 / 整手
def test_slippage_applied_both_sides():
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-04", 10.0, 10.0, 10.0),
    ]
    store = _store_with(rows)
    m, pf = Matcher(slippage_bps=10), Portfolio(100_000)  # 10bps
    m.execute([Order("600000.SH", "buy", 1000, "2024-01-02")],
              "2024-01-03", store.access("2024-01-03"), pf)
    assert pf.positions["600000.SH"].last_price == pytest.approx(10.01)
    pf.settle()
    fills = m.execute([Order("600000.SH", "sell", 1000, "2024-01-03")],
                      "2024-01-04", store.access("2024-01-04"), pf)
    assert fills[0].price == pytest.approx(9.99)


def test_buy_rounds_to_lot():
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 10.0, 10.0, 10.0),
    ]
    store = _store_with(rows)
    m, pf = Matcher(slippage_bps=0), Portfolio(100_000)
    fills = m.execute([Order("600000.SH", "buy", 1550, "2024-01-02")],
                      "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].qty == 1500
    assert pf.qty("600000.SH") == 1500


def test_insufficient_cash_shrinks_to_affordable_lots():
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 10.0, 10.0, 10.0),
    ]
    store = _store_with(rows)
    m, pf = Matcher(slippage_bps=0), Portfolio(10_050)  # 只够 1000 股 + 费用
    fills = m.execute([Order("600000.SH", "buy", 5000, "2024-01-02")],
                      "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].status == "filled"
    assert fills[0].qty == 1000
    assert pf.cash >= 0


def test_stop_suspended_rejected():
    rows = [make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0)]
    store = _store_with(rows)
    m, pf = Matcher(), Portfolio(100_000)
    fills = m.execute([Order("600000.SH", "buy", 100, "2024-01-02")],
                      "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].status == "rejected"
