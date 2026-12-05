"""固定持有期（cohort）回测：T+1 成交、持有 H 日、等权、基准、可复现、防未来。"""
import pytest

from engine.calendar import TradingCalendar
from engine.cohort import (CohortBacktest, CohortConfig, benchmark_equity,
                           equal_weight_returns, run_walkforward_cohorts)
from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from engine.signals import SignalRow, StaticSignalSource
from engine.walkforward import WalkForwardConfig
from tests.engine.conftest import DATES, make_bar


def _store(prices: dict[str, list[float]] | None = None):
    prices = prices or {"600000.SH": [10.0] * len(DATES),
                        "000001.SZ": [20.0] * len(DATES)}
    rows = []
    for code, series in prices.items():
        for i, d in enumerate(DATES):
            prev = series[i - 1] if i else series[0]
            rows.append(make_bar(code, d, series[i], series[i], prev))
    s = DataStore.from_rows(rows)
    return s, TradingCalendar.from_dates(s.dates)


def _src(day=DATES[0], code="600000.SH"):
    return StaticSignalSource({day: [SignalRow(code, day, 1, 1.0)]})


def _run(store, cal, src, holding_days=2, top_n=1, slippage=0):
    return CohortBacktest(store, cal, src,
                          Matcher(fees=FeeModel(), slippage_bps=slippage),
                          CohortConfig(holding_days=holding_days, top_n=top_n)
                          ).run(DATES[0], DATES[-1])


def test_buy_at_next_open_sell_after_holding_days():
    store, cal = _store()
    res = _run(store, cal, _src(), holding_days=2)
    filled = [f for f in res.fills if f.status == "filled"]
    assert len(filled) == 2
    buy, sell = filled
    assert buy.side == "buy" and buy.trade_date == DATES[1]   # T+1 开盘
    assert buy.signal_date == DATES[0]
    assert sell.side == "sell"
    assert sell.trade_date == DATES[3]                        # T+1+H 开盘
    assert res.cohorts_opened == 1


def test_equity_series_aligned_and_starts_at_cash():
    store, cal = _store()
    res = _run(store, cal, _src(), holding_days=2)
    assert len(res.dates) == len(res.equity) == len(DATES)
    assert res.equity[0] == pytest.approx(1_000_000.0)


def test_flat_prices_only_lose_fees_and_slippage():
    store, cal = _store()
    res = _run(store, cal, _src(), holding_days=2, slippage=5)
    assert res.equity[-1] < res.equity[0]
    assert res.pnls and all(p < 0 for p in res.pnls)


def test_rising_price_makes_profit():
    # 每日 +2%，避免触发主板 10% 涨停拒单
    series = [10.0 * 1.02 ** i for i in range(len(DATES))]
    store, cal = _store({"600000.SH": series, "000001.SZ": [20.0] * len(DATES)})
    res = _run(store, cal, _src(), holding_days=2)
    assert res.pnls and res.pnls[0] > 0


def test_signal_on_last_day_has_no_time_to_fill():
    store, cal = _store()
    res = _run(store, cal, _src(day=DATES[-1]), holding_days=2)
    assert [f for f in res.fills if f.status == "filled"] == []


def test_two_cohorts_do_not_double_count_cash():
    """每天一个信号、持有 3 日：同时在场的队列 ≤ 3，总敞口不超过净值。"""
    store, cal = _store()
    table = {d: [SignalRow("600000.SH", d, 1, 1.0)] for d in DATES}
    res = _run(store, cal, StaticSignalSource(table), holding_days=3, top_n=1)
    buys = [f for f in res.fills if f.side == "buy" and f.status == "filled"]
    assert len(buys) >= 3
    # 每笔买入金额 ≈ 净值 / 3，且现金从未为负（Portfolio 会抛错）
    assert all(f.notional <= 1_000_000.0 / 3 * 1.05 for f in buys)


def test_equal_weight_returns_and_benchmark():
    store, cal = _store({"600000.SH": [10.0 * 1.1 ** i for i in range(len(DATES))],
                         "000001.SZ": [20.0] * len(DATES)})
    rets = equal_weight_returns(store, DATES)
    assert len(rets) == len(DATES) - 1
    # 首日：600000 +10%，000001 0% → 等权 5%
    assert rets[0] == pytest.approx(0.05)
    eq = benchmark_equity(store, DATES)
    assert len(eq) == len(DATES)
    assert eq[0] == pytest.approx(1.0)


def test_cohort_reproducible():
    store, cal = _store()
    table = {d: [SignalRow("600000.SH", d, 1, 0.9)] for d in DATES}
    a = _run(store, cal, StaticSignalSource(table), holding_days=2)
    b = _run(store, cal, StaticSignalSource(table), holding_days=2)
    assert a.fingerprint() == b.fingerprint()
    assert a.equity == b.equity


def test_cohort_rejects_future_signal_rows():
    store, cal = _store()
    src = StaticSignalSource({DATES[0]: [SignalRow("600000.SH", DATES[2], 1, 1.0)]})
    from engine.data import FutureDataError
    with pytest.raises(FutureDataError):
        _run(store, cal, src, holding_days=2)


def test_cohort_future_perturbation_does_not_change_past_equity():
    prices = {c: [10.0 + i * 0.1 for i in range(len(DATES))]
              for c in ("600000.SH", "000001.SZ", "000002.SZ")}
    store, cal = _store(prices)
    table = {d: [SignalRow("600000.SH", d, 1, 1.0)] for d in DATES}
    base = _run(store, cal, StaticSignalSource(table), holding_days=2)

    cut = DATES[3]
    rows = []
    for code, series in prices.items():
        for i, d in enumerate(DATES):
            prev = series[i - 1] if i else series[0]
            price = series[i] * (2.0 if d > cut else 1.0)
            rows.append(make_bar(code, d, price, price, prev * (2.0 if d > cut else 1.0)))
    s2 = DataStore.from_rows(rows)
    cal2 = TradingCalendar.from_dates(s2.dates)
    mutated = _run(s2, cal2, StaticSignalSource(table), holding_days=2)

    n = base.dates.index(cut) + 1
    assert base.equity[:n] == mutated.equity[:n]


def test_walkforward_cohorts_window_geometry():
    dates = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(90)]
    dates = sorted(set(dates))
    rows = []
    for i, d in enumerate(dates):
        for k, code in enumerate(("600000.SH", "000001.SZ")):
            base = 10.0 + k
            rows.append(make_bar(code, d, base + i * 0.01, base + i * 0.01,
                                 base + (i - 1) * 0.01))
    s = DataStore.from_rows(rows)
    cal = TradingCalendar.from_dates(s.dates)
    wf = run_walkforward_cohorts(
        s, cal, lambda _p: StaticSignalSource({}),
        config=CohortConfig(holding_days=2, top_n=1),
        wf_config=WalkForwardConfig(train=30, test=10, step=10),
    )
    assert len(wf.windows) >= 2
    for w in wf.windows:
        assert len(w.test_equity) == 10
    assert len(wf.oos_dates) == len(wf.oos_equity) == len(wf.windows) * 10
    assert wf.oos_equity[0] == pytest.approx(1.0)
    assert wf.oos_benchmark[0] == pytest.approx(1.0)
