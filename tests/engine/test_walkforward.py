"""walkforward：窗口切分、参数选择、样本外拼接、可复现。"""
import pytest

from engine.backtest import BacktestConfig
from engine.calendar import TradingCalendar
from engine.data import DataStore
from engine.demo_signals import DemoRotationSignal
from engine.walkforward import WalkForwardConfig, run_walkforward
from tests.engine.conftest import make_bar


def _make_store(n_days: int = 80):
    dates = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n_days)]
    dates = sorted(set(dates))
    rows = []
    for i, d in enumerate(dates):
        for k, code in enumerate(("600000.SH", "000001.SZ", "000002.SZ")):
            base = 10.0 + k
            rows.append(make_bar(code, d, base + i * 0.01, base + i * 0.01,
                                 base + (i - 1) * 0.01))
    s = DataStore.from_rows(rows)
    return s, TradingCalendar.from_dates(s.dates), dates


def test_walkforward_windows_and_oos():
    store, cal, dates = _make_store(80)
    grid = [{"lookback": 3}, {"lookback": 5}]
    wf = run_walkforward(
        store, cal,
        lambda p: DemoRotationSignal(lookback=p["lookback"], min_history=2),
        grid,
        bt_config=BacktestConfig(rebalance_every=5, top_n=1),
        wf_config=WalkForwardConfig(train=30, test=10, step=10),
        slippage_bps=0,
    )
    assert len(wf.windows) >= 2
    for w in wf.windows:
        assert w.test_start > w.train_end
        assert w.best_params["lookback"] in (3, 5)
        assert w.test_metrics["n_periods"] == 10
    # 样本外拼接长度 = 窗口数 * test
    assert len(wf.oos_equity) == len(wf.windows) * 10
    # 拼接后起点为 1（相对首窗口首值归一）
    assert wf.oos_equity[0] == pytest.approx(1.0)


def test_walkforward_reproducible():
    store, cal, _ = _make_store(80)
    kw = dict(bt_config=BacktestConfig(rebalance_every=5, top_n=1),
              wf_config=WalkForwardConfig(train=30, test=10, step=10), slippage_bps=0)
    a = run_walkforward(store, cal, lambda p: DemoRotationSignal(3, 2),
                        [{}], **kw)
    b = run_walkforward(store, cal, lambda p: DemoRotationSignal(3, 2),
                        [{}], **kw)
    assert a.fingerprint() == b.fingerprint()
    assert a.oos_equity == b.oos_equity


def test_walkforward_insufficient_days_raises():
    store, cal, _ = _make_store(20)
    with pytest.raises(ValueError):
        run_walkforward(store, cal, lambda p: DemoRotationSignal(3, 2), [{}],
                        wf_config=WalkForwardConfig(train=30, test=10, step=10))
