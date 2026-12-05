"""方法论层：日超额显著性、多重检验计数、可信度与结论判定。"""

from __future__ import annotations

import pytest

from engine import methodology


class _Win:
    def __init__(self, dates, equity, bench):
        self.test_dates = dates
        self.test_equity = equity
        self.benchmark_equity = bench


def _result(
    signal="sig",
    params=None,
    holding=5,
    excess_ann=-0.2,
    equity=None,
    bench=None,
    dates=None,
    trades=400,
    windows=9,
):
    dates = dates or ["2024-01-02", "2024-01-03", "2024-01-04"]
    equity = equity or [1.0, 1.01, 1.02]
    bench = bench or [1.0, 1.0, 1.0]
    series = methodology.window_daily_series([_Win(dates, equity, bench)])
    return {
        "signal": signal,
        "params": params or {"x": 1},
        "holding_days": holding,
        "excess": {"annual_return": excess_ann},
        "metrics": {"n_trades": trades},
        "windows": [{}] * windows,
        "strategy_returns": series["strategy_returns"],
        "benchmark_returns": series["benchmark_returns"],
        "excess_returns": series["excess_returns"],
        "return_dates": series["dates"],
    }


def test_window_daily_series_aligns_and_uses_excess():
    w = _Win(["2024-01-02", "2024-01-03", "2024-01-04"], [1.0, 1.01, 1.02], [1.0, 1.0, 1.0])
    out = methodology.window_daily_series([w])
    assert out["dates"] == ["2024-01-03", "2024-01-04"]
    assert out["strategy_returns"] == pytest.approx([0.01, 1.02 / 1.01 - 1])
    assert out["excess_returns"] == pytest.approx(out["strategy_returns"])


def test_result_significance_uses_daily_excess():
    r = _result(equity=[1.0, 1.02, 1.04, 1.06], bench=[1.0, 1.0, 1.0, 1.0])
    out = methodology.result_significance(r)
    expected = ((1.02 / 1.0 - 1) + (1.04 / 1.02 - 1) + (1.06 / 1.04 - 1)) / 3
    assert out["mean"] == pytest.approx(expected, abs=1e-9)
    assert out["p_value"] < 0.05
    assert out["significant"] is True


def test_multiple_testing_counts_all_configs():
    results = [_result(params={"x": i}) for i in range(5)]
    mt = methodology.multiple_testing_for_results(results)
    assert mt["tested_n"] == 5
    assert mt["expected_false_positives"] == pytest.approx(0.25)
    assert len(mt["per_config"]) == 5
    assert mt["p_value_side"] == "two-sided"
    assert mt["lag"] == 5


def _consistent_negative_robustness():
    return {
        "fragile_params": [],
        "base": -0.5,
        "rows": [
            {"param": "base", "metric": -0.5},
            {"param": "x", "metric": -0.42},
            {"param": "x", "metric": -0.61},
        ],
        "time": {
            "best_year_share_of_gain": None,
            "positive_years": 0,
            "years": [{"year": "2024", "return": -0.2}, {"year": "2025", "return": -0.65}],
        },
        "starts": {
            "rows": [
                {"start": "2024-07-31", "metric": -0.5},
                {"start": "2025-01-27", "metric": -0.49},
            ]
        },
    }


def test_credibility_rewards_consistently_negative_conclusion():
    """全负但处处一致 = 结论可靠，稳健性应满分（衡量的是结论，不是赚钱）。"""
    r = _result(excess_ann=-0.5)
    mt = methodology.multiple_testing_for_results([r])
    out = methodology.credibility(
        r,
        mt,
        _consistent_negative_robustness(),
        {"percentile": 0.0},
        {"survives": False, "death": None, "worst_case": {"metric": -0.6}},
    )
    assert out["direction"] == -1
    assert out["components"]["robustness"]["score"] == 3
    assert "全部为负" in out["components"]["robustness"]["note"]
    assert out["rating"] in {"中", "高"}


def test_credibility_rewards_consistently_positive_conclusion():
    r = _result(excess_ann=0.4)
    mt = methodology.multiple_testing_for_results([r])
    rob = {
        "fragile_params": [],
        "base": 0.4,
        "rows": [{"param": "base", "metric": 0.4}, {"param": "x", "metric": 0.35}],
        "time": {"years": [{"year": "2024", "return": 0.2}, {"year": "2025", "return": 0.3}]},
        "starts": {"rows": [{"start": "2024-07-31", "metric": 0.4}]},
    }
    out = methodology.credibility(
        r, mt, rob, {"percentile": 0.99}, {"survives": True, "death": None}
    )
    assert out["direction"] == 1
    assert out["components"]["robustness"]["score"] == 3


def test_credibility_penalizes_sign_flip_not_low_performance():
    """证据方向自相矛盾才扣分；这不是「策略差」的惩罚。"""
    r = _result(excess_ann=-0.5)
    mt = methodology.multiple_testing_for_results([r])
    out = methodology.credibility(
        r,
        mt,
        {
            "fragile_params": ["x"],
            "base": -0.5,
            "rows": [{"param": "x", "metric": 0.02}],
            "time": {"years": [{"year": "2024", "return": 0.1}, {"year": "2025", "return": -0.3}]},
            "starts": {"rows": [{"start": "2024-07-31", "metric": 0.05}]},
        },
        {"percentile": 0.9},
        {"survives": False, "death": None},
    )
    assert out["components"]["robustness"]["score"] == 0
    assert "方向反转" in out["components"]["robustness"]["note"]


def test_credibility_random_benchmark_negative_needs_below_median():
    """负结论要拿随机基准分，必须严格低于随机中位数；恰好 50% 不算。"""
    r = _result(excess_ann=-0.5)
    mt = methodology.multiple_testing_for_results([r])
    # 只保留随机基准这一项，避免 3 分上限把差别吃掉。
    rob = {"fragile_params": [], "base": -0.5}
    cost = {"survives": False, "death": None}
    at_median = methodology.credibility(r, mt, rob, {"percentile": 0.5}, cost)
    below = methodology.credibility(r, mt, rob, {"percentile": 0.3}, cost)
    assert at_median["components"]["robustness"]["score"] == 0
    assert below["components"]["robustness"]["score"] == 1


def test_verdict_stronger_when_all_negative():
    results = [_result(excess_ann=-0.2), _result(params={"x": 2}, excess_ann=-0.1)]
    mt = methodology.multiple_testing_for_results(results)
    out = methodology.verdict(results, mt, {}, None, {})
    assert out["verdict"] == "stronger"
    assert out["n_positive"] == 0


def test_verdict_uncertain_when_mixed_without_robust_winner():
    results = [_result(excess_ann=0.1), _result(params={"x": 2}, excess_ann=-0.1)]
    mt = methodology.multiple_testing_for_results(results)
    out = methodology.verdict(results, mt, {}, {"percentile": 0.5}, {})
    assert out["verdict"] == "uncertain"


def test_verdict_overturned_requires_all_checks():
    dates = [f"2024-01-{i:02d}" for i in range(2, 32)]
    import random

    rng = random.Random(4)
    eq = [1.0]
    for _ in dates[1:]:
        eq.append(eq[-1] * (1.0 + 0.002 + rng.gauss(0.0, 0.001)))
    r = _result(excess_ann=0.5, equity=eq, bench=[1.0] * len(dates), dates=dates)
    mt = methodology.multiple_testing_for_results([r])
    rob = {"fragile_params": []}
    out = methodology.verdict(
        [r],
        mt,
        {"sig": rob},
        {"percentile": 0.99},
        {"sig": {"death": None}},
        {"sig": {"n": 20, "positive": 20}},
    )
    assert out["verdict"] == "overturned"
    assert out["overturned_configs"]


def test_checks_mention_both_exclusions():
    out = methodology.checks()
    assert "multiple_testing" in out
    assert "lookahead" in out
    assert "Newey-West" in out["multiple_testing"]["overlap"]
    assert "T+1" in out["lookahead"]["execution"]
    assert "BH" in out["multiple_testing"]["dependence"]


def test_multiple_testing_documents_dependence_and_fp_scope():
    results = [_result(params={"x": i}) for i in range(4)]
    mt = methodology.multiple_testing_for_results(results)
    assert mt["dependence"]["assumption"] == "approximate"
    assert "PRDS" in mt["dependence"]["reason"]
    assert "complete null" in mt["expected_false_positives_note"]


def test_cost_gate_does_not_treat_never_profitable_as_pass():
    """成本门槛必须是「基准为正且最苛刻档仍为正」，不是「没有死亡点」。"""
    losing = _result(excess_ann=-0.2)
    mt = methodology.multiple_testing_for_results([losing])
    out = methodology.credibility(
        losing,
        mt,
        {"fragile_params": []},
        {"percentile": 0.2},
        {
            "death": None,
            "base": -0.4,
            "survives": False,
            "worst_case": {"metric": -0.5},
        },
    )
    note = out["components"]["robustness"]["note"]
    assert "成本门槛未过" in note
    assert "死亡成本" not in note


def test_verdict_does_not_overturn_on_never_profitable_cost():
    dates = [f"2024-01-{i:02d}" for i in range(2, 32)]
    import random

    rng = random.Random(4)
    eq = [1.0]
    for _ in dates[1:]:
        eq.append(eq[-1] * (1.0 + 0.002 + rng.gauss(0.0, 0.001)))
    r = _result(excess_ann=0.5, equity=eq, bench=[1.0] * len(dates), dates=dates)
    mt = methodology.multiple_testing_for_results([r])
    out = methodology.verdict(
        [r],
        mt,
        {"sig": {"fragile_params": []}},
        {"percentile": 0.99},
        # death=None 但 survives=False：不应算通过成本门槛
        {"sig": {"death": None, "base": -0.1, "survives": False}},
        {"sig": {"n": 20, "positive": 20}},
    )
    assert out["verdict"] != "overturned"


def test_time_evidence_from_result():
    dates = ["2024-01-02", "2024-12-31", "2025-01-02", "2025-12-31"]
    eq = [1.0, 1.2, 1.2, 1.1]
    r = _result(equity=eq, dates=dates, bench=[1.0] * 4)
    out = methodology.time_evidence_from_result(r)
    assert out["years"]
    assert out["best_year"] in {"2024", "2025"}
