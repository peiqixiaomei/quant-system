"""防未来函数（最高优先级）。

四道断言：
1. DataStore 载入时拒绝 as_of 晚于 trade_date 的行。
2. DataAccess 拒绝读取 as_of 之后的数据。
3. validate_signal_rows 拒绝 trade_date 晚于决策日的信号。
4. 未来数据扰动不变性：把 cut 日之后的价格全部改掉，cut 日之前的净值必须逐位相同。
"""
import pytest

from engine.backtest import BacktestConfig, BacktestEngine
from engine.calendar import TradingCalendar
from engine.data import DataStore, FutureDataError
from engine.demo_signals import DemoRotationSignal
from engine.matcher import FeeModel, Matcher
from engine.signals import (SignalRow, StaticSignalSource, validate_signal_rows)
from tests.engine.conftest import DATES, make_bar


# ---------------------------------------------------------------- 1. 载入校验
def test_store_rejects_as_of_after_trade_date():
    bad = [make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 9.9,
                    as_of="2024-01-03 09:00:00")]
    with pytest.raises(FutureDataError, match="as_of"):
        DataStore.from_rows(bad)


# ---------------------------------------------------------------- 2. 访问闸门
def test_access_rejects_future_bar(store):
    acc = store.access("2024-01-03")
    with pytest.raises(FutureDataError, match="拒绝读取未来数据"):
        acc.get("600000.SH", "2024-01-04")
    with pytest.raises(FutureDataError):
        acc.history("600000.SH", "2024-01-05", 3)


def test_open_view_hides_close_and_limit_flags(store):
    """撮合只能拿开盘视图：当日收盘价、收盘派生的涨跌停标记均不可见。"""
    bar = store.access("2024-01-03").get_open("600000.SH", "2024-01-03")
    assert bar.open == 10.2          # DATES[1] 的 open = base + (i+1)*0.1
    assert bar.close is None and bar.high is None and bar.low is None
    assert bar.pct_chg is None and bar.turnover is None
    assert bar.is_limit_up is False and bar.is_limit_down is False


def test_fill_price_uses_open_even_if_close_differs():
    """构造一个收盘暴涨的日子：成交价必须是开盘价，不能是收盘价。"""
    rows = [
        make_bar("600000.SH", "2024-01-02", 10.0, 10.0, 10.0),
        make_bar("600000.SH", "2024-01-03", 10.0, 10.9, 10.0, high=10.9, low=10.0),
    ]
    store = DataStore.from_rows(rows)
    from engine.matcher import FeeModel, Matcher, Order
    from engine.portfolio import Portfolio
    pf = Portfolio(100_000)
    fills = Matcher(fees=FeeModel(), slippage_bps=0).execute(
        [Order("600000.SH", "buy", 100, "2024-01-02")],
        "2024-01-03", store.access("2024-01-03"), pf)
    assert fills[0].price == 10.0
    assert fills[0].price != 10.9


class PeekingSignal:
    """偷看未来的假信号：在 T 日直接读 T+1 的开盘价来打分。"""

    def __init__(self):
        self.caught: Exception | None = None

    def generate(self, access, date):
        i = DATES.index(date)
        future = DATES[i + 1] if i + 1 < len(DATES) else date
        bar = access.get("600000.SH", future)     # 应被拒绝
        return [SignalRow("600000.SH", date, 1, 1.0 if bar.open > 0 else 0.0)]


def test_peeking_signal_is_blocked_by_access(store):
    acc = store.access("2024-01-03")
    with pytest.raises(FutureDataError, match="拒绝读取未来数据"):
        PeekingSignal().generate(acc, "2024-01-03")


# ---------------------------------------------------------------- 3. 信号层校验
def test_validate_signal_rejects_future_trade_date():
    rows = [SignalRow("600000.SH", "2024-01-04", 1, 0.9)]
    with pytest.raises(FutureDataError, match="偷看了未来"):
        validate_signal_rows(rows, as_of="2024-01-03")


def test_static_source_rejects_future_rows():
    src = StaticSignalSource({"2024-01-03": [SignalRow("600000.SH", "2024-01-05", 1, 1.0)]})
    with pytest.raises(FutureDataError):
        src.generate(DataStore.from_rows(
            [make_bar("600000.SH", "2024-01-03", 10.0, 10.0, 9.9)]
        ).access("2024-01-03"), "2024-01-03")


def test_engine_runs_peeking_signal_and_it_fails_loudly(store, calendar):
    """端到端：偷看未来的信号进入引擎，必须抛错而不是静默出结果。"""
    engine = BacktestEngine(store, calendar, PeekingSignal(),
                            Matcher(fees=FeeModel(), slippage_bps=0),
                            BacktestConfig(rebalance_every=1))
    with pytest.raises(FutureDataError):
        engine.run(DATES[0], DATES[-1])


# ---------------------------------------------------------------- 4. 扰动不变性
def _run(rows, start, end):
    store = DataStore.from_rows(rows)
    cal = TradingCalendar.from_dates(store.dates)
    return BacktestEngine(store, cal, DemoRotationSignal(lookback=2, min_history=2),
                          Matcher(fees=FeeModel(), slippage_bps=5),
                          BacktestConfig(rebalance_every=2)).run(start, end)


def test_future_data_perturbation_does_not_change_past_equity():
    rows = []
    for i, d in enumerate(DATES):
        for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0),
                           ("000002.SZ", 8.0)):
            rows.append(make_bar(code, d, base + i * 0.1, base + i * 0.1,
                                 base + (i - 1) * 0.1))
    cut = DATES[4]
    base = _run(rows, DATES[0], DATES[-1])

    # 把 cut 之后的全部价格翻倍并改涨跌停标记（未来数据被污染）
    perturbed = []
    for r in rows:
        if r["trade_date"] > cut:
            r = dict(r, open=r["open"] * 2, close=r["close"] * 2,
                     pre_close=r["pre_close"] * 2, high=r["high"] * 2,
                     low=r["low"] * 2)
        perturbed.append(r)
    mutated = _run(perturbed, DATES[0], DATES[-1])

    n = base.dates.index(cut) + 1
    assert base.dates[:n] == mutated.dates[:n]
    assert base.equity[:n] == mutated.equity[:n], "cut 日之前净值被未来数据影响"
    # 之后必须不同，证明扰动确实生效（否则测试无意义）
    assert base.equity != mutated.equity
