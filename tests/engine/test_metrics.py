"""指标公式：用手算样例逐项对照。"""
import pytest

from engine import metrics


def test_annualized_return_simple_double():
    # 252 个交易日翻倍 -> 年化 100%
    eq = [100.0 * (2 ** (i / 252)) for i in range(253)]
    assert metrics.annualized_return(eq) == pytest.approx(1.0, rel=1e-9)


def test_annualized_return_half_year():
    # 126 个交易日 +10% -> 年化 (1.1)^2 - 1 = 0.21
    eq = [100.0 * (1.1 ** (i / 126)) for i in range(127)]
    assert metrics.annualized_return(eq) == pytest.approx(0.21, rel=1e-6)


def test_sharpe_constant_returns_zero_std():
    # 无波动 -> 标准差 0 -> 夏普定义返回 0（避免除零）
    eq = [100.0, 101.0, 102.01]
    assert metrics.sharpe(eq) == 0.0


def test_sharpe_hand_computed():
    # 日收益交替 +1% / -1%，均值 0 -> 夏普 0
    eq = [100.0]
    for i in range(10):
        eq.append(eq[-1] * (1.01 if i % 2 == 0 else 0.99))
    assert metrics.sharpe(eq) == pytest.approx(0.0, abs=1e-9)


def test_sharpe_positive_drift():
    eq = [100.0 * (1.001 ** i) for i in range(100)]
    # 恒定日收益 -> 标准差 0 -> 0
    assert metrics.sharpe(eq) == 0.0
    # 加入固定噪声
    eq2 = [100.0]
    for i in range(99):
        eq2.append(eq2[-1] * (1.001 + (0.0001 if i % 2 else -0.0001)))
    s = metrics.sharpe(eq2)
    assert s > 0


def test_max_drawdown_hand_computed():
    # 100 -> 120 -> 90 -> 110：峰值 120 回撤到 90 = 25%
    eq = [100.0, 120.0, 90.0, 110.0]
    assert metrics.max_drawdown(eq) == pytest.approx(0.25)


def test_max_drawdown_monotonic_up():
    assert metrics.max_drawdown([100.0, 101.0, 102.0]) == 0.0


def test_win_rate_and_pl_ratio():
    pnls = [10.0, -5.0, 20.0, -5.0]
    assert metrics.win_rate(pnls) == 0.5
    # 平均盈利 15 / 平均亏损 5 = 3
    assert metrics.profit_loss_ratio(pnls) == pytest.approx(3.0)


def test_win_rate_empty():
    assert metrics.win_rate([]) == 0.0
    assert metrics.profit_loss_ratio([]) == 0.0


def test_turnover_hand_computed():
    # 成交额 500，平均净值 (100+200)/2 = 150 -> 500/150
    assert metrics.turnover(500.0, [100.0, 200.0]) == pytest.approx(500 / 150)


def test_summarize_keys():
    eq = [100.0, 110.0]
    s = metrics.summarize(eq, [10.0], 100.0)
    assert s["total_return"] == pytest.approx(0.1)
    assert s["n_periods"] == 2
    assert s["n_trades"] == 1
    assert set(s) >= {"annual_return", "sharpe", "max_drawdown", "win_rate",
                      "profit_loss_ratio", "turnover"}
