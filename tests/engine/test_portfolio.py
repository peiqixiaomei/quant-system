"""账户账本：现金、持仓、T+1、盈亏。"""
import pytest

from engine.portfolio import Portfolio


def test_buy_updates_cash_cost_and_available():
    pf = Portfolio(100_000)
    pf.apply_buy("600000.SH", 1000, 10.0, 5.0)
    # 现金 100000 - 10000 - 5
    assert pf.cash == 89_995.0
    pos = pf.positions["600000.SH"]
    assert pos.qty == 1000
    assert pos.available == 0                     # T+1
    assert pos.avg_cost == pytest.approx(10.005)  # 含费用
    assert pf.traded_notional == 10_000.0


def test_sell_realizes_pnl_and_reduces_position():
    pf = Portfolio(100_000)
    pf.apply_buy("600000.SH", 1000, 10.0, 5.0)
    pf.settle()
    pnl = pf.apply_sell("600000.SH", 1000, 11.0, 10.0)
    # 卖出净得 11000 - 10 = 10990；成本 10005；盈亏 985
    assert pnl == pytest.approx(985.0)
    assert "600000.SH" not in pf.positions
    assert pf.realized_pnls == [985.0]


def test_sell_more_than_available_raises():
    pf = Portfolio(100_000)
    pf.apply_buy("600000.SH", 1000, 10.0, 5.0)
    with pytest.raises(ValueError):
        pf.apply_sell("600000.SH", 1000, 10.0, 5.0)   # 未 settle


def test_buy_beyond_cash_raises():
    pf = Portfolio(1000)
    with pytest.raises(ValueError):
        pf.apply_buy("600000.SH", 1000, 10.0, 5.0)


def test_freeze_and_release():
    pf = Portfolio(10_000)
    pf.freeze_cash(3_000)
    assert pf.cash == 7_000.0
    assert pf.frozen_cash == 3_000.0
    pf.release_cash(3_000)
    assert pf.cash == 10_000.0
    assert pf.frozen_cash == 0.0


def test_equity_includes_market_value():
    pf = Portfolio(100_000)
    pf.apply_buy("600000.SH", 1000, 10.0, 5.0)
    pf.mark("600000.SH", 12.0)
    # 现金 89995 + 市值 12000
    assert pf.equity() == pytest.approx(101_995.0)
