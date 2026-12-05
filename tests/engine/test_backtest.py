"""回测主循环：时序、可复现、费用与滑点落到账本。"""
import pytest

from engine.backtest import BacktestConfig, BacktestEngine
from engine.calendar import TradingCalendar
from engine.data import DataStore
from engine.demo_signals import DemoEqualSignal
from engine.matcher import FeeModel, Matcher
from engine.signals import SignalRow, StaticSignalSource
from tests.engine.conftest import DATES, make_bar


def _store(rows=None):
    if rows is None:
        rows = []
        for i, d in enumerate(DATES):
            for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0)):
                rows.append(make_bar(code, d, base + i * 0.1, base + i * 0.1,
                                     base + (i - 1) * 0.1))
    s = DataStore.from_rows(rows)
    return s, TradingCalendar.from_dates(s.dates)


def test_buy_executes_next_open_not_signal_day():
    store, cal = _store()
    src = StaticSignalSource({DATES[0]: [SignalRow("600000.SH", DATES[0], 1, 1.0)]})
    res = BacktestEngine(store, cal, src, Matcher(fees=FeeModel(), slippage_bps=0),
                         BacktestConfig(rebalance_every=999)).run(DATES[0], DATES[-1])
    assert res.fills, "应有成交"
    first = res.fills[0]
    assert first.side == "buy"
    assert first.signal_date == DATES[0]
    assert first.trade_date == DATES[1]        # T+1 开盘
    assert first.price == pytest.approx(10.1)  # DATES[1] 开盘价


def test_reproducible_two_runs_identical():
    store, cal = _store()
    src = DemoEqualSignal(["600000.SH", "000001.SZ"], top_n=2)
    cfg = BacktestConfig(rebalance_every=2)
    a = BacktestEngine(store, cal, src, Matcher(), cfg).run(DATES[0], DATES[-1])
    b = BacktestEngine(store, cal, DemoEqualSignal(["000001.SZ", "600000.SH"], top_n=2),
                       Matcher(), cfg).run(DATES[0], DATES[-1])
    assert a.fingerprint() == b.fingerprint()
    assert a.equity == b.equity


def test_equity_series_aligned_with_dates():
    store, cal = _store()
    res = BacktestEngine(store, cal, DemoEqualSignal(["600000.SH"], 1),
                         Matcher(), BacktestConfig(rebalance_every=2)
                         ).run(DATES[0], DATES[-1])
    assert len(res.dates) == len(res.equity) == len(DATES)
    assert res.equity[0] == pytest.approx(1_000_000.0)


def test_fees_and_slippage_land_in_ledger():
    store, cal = _store()
    res = BacktestEngine(store, cal,
                         StaticSignalSource({DATES[0]: [SignalRow("600000.SH", DATES[0], 1, 1.0)]}),
                         Matcher(fees=FeeModel(), slippage_bps=10),
                         BacktestConfig(rebalance_every=999)).run(DATES[0], DATES[-1])
    buy = res.fills[0]
    assert buy.price == pytest.approx(10.1 * 1.001)   # 10bps 滑点
    # 费用：佣金 + 过户费（买入无印花税）
    assert buy.fees["stamp_duty"] == 0.0
    assert buy.fees["total"] == pytest.approx(
        buy.fees["commission"] + buy.fees["transfer_fee"])


def test_no_signal_no_trades():
    store, cal = _store()
    res = BacktestEngine(store, cal, StaticSignalSource({}),
                         Matcher(), BacktestConfig(rebalance_every=1)
                         ).run(DATES[0], DATES[-1])
    assert res.fills == []
    assert res.equity == [1_000_000.0] * len(DATES)


def test_empty_signal_day_keeps_positions():
    """信号日无行 ≠ 清仓：静态信号表在后续日期为空时应保持持仓。"""
    store, cal = _store()
    src = StaticSignalSource({DATES[0]: [SignalRow("600000.SH", DATES[0], 1, 1.0)]})
    res = BacktestEngine(store, cal, src, Matcher(fees=FeeModel(), slippage_bps=0),
                         BacktestConfig(rebalance_every=1)).run(DATES[0], DATES[-1])
    sells = [f for f in res.fills if f.side == "sell" and f.status == "filled"]
    assert sells == []
    # 持仓一直持有到期末，净值随价格变化
    assert res.equity[-1] != res.equity[0]


def test_static_source_does_not_rebalance_daily():
    """静态信号每日返回同一批目标，不应每天重复下单。"""
    store, cal = _store()
    src = StaticSignalSource({d: [SignalRow("600000.SH", d, 1, 1.0)] for d in DATES})
    res = BacktestEngine(store, cal, src, Matcher(fees=FeeModel(), slippage_bps=0),
                         BacktestConfig(rebalance_every=1)).run(DATES[0], DATES[-1])
    buys = [f for f in res.fills if f.side == "buy" and f.status == "filled"]
    assert len(buys) == 1


def test_fingerprint_changes_with_data():
    store_a, cal = _store()
    rows = []
    for i, d in enumerate(DATES):
        for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0)):
            bump = 0.2 if i >= 4 else 0.0     # 未来段扰动
            rows.append(make_bar(code, d, base + i * 0.1 + bump,
                                 base + i * 0.1 + bump, base + (i - 1) * 0.1))
    store_b = DataStore.from_rows(rows)
    cal_b = TradingCalendar.from_dates(store_b.dates)
    src = DemoEqualSignal(["600000.SH", "000001.SZ"], 2)
    cfg = BacktestConfig(rebalance_every=2)
    a = BacktestEngine(store_a, cal, src, Matcher(), cfg).run(DATES[0], DATES[-1])
    b = BacktestEngine(store_b, cal_b, src, Matcher(), cfg).run(DATES[0], DATES[-1])
    assert a.fingerprint() != b.fingerprint()
