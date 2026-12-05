"""稳健性工具：参数扰动、分年、起点敏感、固定 seed 的股票池 bootstrap。"""

from __future__ import annotations

import pytest

from engine import robustness
from engine.calendar import TradingCalendar
from engine.data import DataStore
from tests.engine.conftest import make_bar


def test_perturb_params_plus_minus_20_percent():
    out = robustness.perturb_params({"lookback": 20, "body_pct": 0.05}, pct=0.2)
    by_key = {(r["param"], r["delta_pct"]): r for r in out}
    assert by_key[("lookback", -0.2)]["value"] == 16
    assert by_key[("lookback", 0.2)]["value"] == 24
    assert by_key[("body_pct", -0.2)]["value"] == pytest.approx(0.04)
    assert by_key[("body_pct", 0.2)]["value"] == pytest.approx(0.06)
    # 每个变体只改一个参数
    for row in out:
        changed = [
            k for k in row["params"] if row["params"][k] != {"lookback": 20, "body_pct": 0.05}[k]
        ]
        assert changed == [row["param"]]


def test_perturb_params_skips_bool_and_string():
    out = robustness.perturb_params({"exclude_st": True, "scope": "sector", "min_streak": 3})
    assert {r["param"] for r in out} == {"min_streak"}
    assert all(r["value"] >= 1 for r in out)


def test_perturb_params_rejects_bad_pct():
    with pytest.raises(ValueError):
        robustness.perturb_params({"x": 1}, pct=0.0)
    with pytest.raises(ValueError):
        robustness.perturb_params({"x": 1}, pct=1.0)


def test_parameter_robustness_flags_fragile_param():
    def run(params):
        return {"annual_return": 0.10 if params["lookback"] >= 18 else -0.10}

    out = robustness.parameter_robustness({"lookback": 20}, run, pct=0.2)
    assert out["base"] == pytest.approx(0.10)
    assert out["fragile_params"] == ["lookback"]
    assert len(out["rows"]) == 3
    assert out["max_abs_change"] == pytest.approx(0.20)


def test_parameter_robustness_records_error_without_aborting():
    def run(params):
        if params["lookback"] < 20:
            raise ValueError("too small")
        return {"annual_return": 0.1}

    out = robustness.parameter_robustness({"lookback": 20}, run)
    assert any(r["error"] for r in out["rows"])
    assert out["fragile_params"] == ["lookback"]


def test_yearly_metrics_hand_computed():
    dates = ["2023-12-29", "2024-01-02", "2024-12-31", "2025-01-02", "2025-12-31"]
    equity = [100.0, 110.0, 121.0, 121.0, 108.9]
    out = robustness.yearly_metrics(dates, equity)
    assert [r["year"] for r in out] == ["2023", "2024", "2025"]
    assert out[0]["return"] == pytest.approx(0.0)
    assert out[1]["return"] == pytest.approx(0.21)
    assert out[2]["return"] == pytest.approx(-0.10)
    assert out[2]["max_drawdown"] == pytest.approx(0.10)


def test_time_robustness_best_year_share():
    dates = ["2024-01-02", "2024-12-31", "2025-01-02", "2025-12-31"]
    equity = [100.0, 200.0, 200.0, 220.0]
    out = robustness.time_robustness(dates, equity)
    assert out["best_year"] == "2024"
    assert out["worst_year"] == "2025"
    assert out["positive_years"] == 2
    assert out["best_year_share_of_gain"] == pytest.approx(1.0 / 1.2)


def test_start_dates_respect_step_and_cap():
    dates = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(400)]
    cal = TradingCalendar.from_dates(sorted(set(dates)))
    starts = robustness.start_dates(cal, cal.dates[0], cal.dates[-1], step_sessions=60, max_runs=4)
    assert len(starts) == 4
    assert starts[0] == cal.dates[0]


def test_start_date_sensitivity_collects_errors():
    def run(start):
        if start == "2024-01-03":
            raise RuntimeError("boom")
        return {"annual_return": 0.1 if start == "2024-01-02" else -0.1}

    out = robustness.start_date_sensitivity(["2024-01-02", "2024-01-03", "2024-01-04"], run)
    assert out["n"] == 2
    assert out["positive"] == 1
    assert out["min"] == pytest.approx(-0.1)
    assert any(r["error"] for r in out["rows"])


def _store():
    dates = ["2024-01-02", "2024-01-03", "2024-01-04"]
    rows = []
    for i, d in enumerate(dates):
        for k, code in enumerate(("600000.SH", "000001.SZ", "000002.SZ", "600519.SH", "000858.SZ")):
            base = 10.0 + k
            rows.append(make_bar(code, d, base + i * 0.1, base + i * 0.1, base + (i - 1) * 0.1))
    return DataStore.from_rows(rows), dates


def test_universe_bootstrap_reproducible_and_fraction():
    store, dates = _store()
    a = robustness.universe_bootstrap(store, dates, n_boot=50, seed=11)
    b = robustness.universe_bootstrap(store, dates, n_boot=50, seed=11)
    c = robustness.universe_bootstrap(store, dates, n_boot=50, seed=12)
    assert a["annual_returns"] == b["annual_returns"]
    assert a["seed"] == 11
    assert a["fraction"] == 0.80
    assert a["subset_size"] == 4
    assert a["p5"] <= a["p50"] <= a["p95"]
    assert a["annual_returns"] != c["annual_returns"]


def test_random_stock_benchmark_reproducible():
    store, dates = _store()
    a = robustness.random_stock_benchmark(store, dates, n_stocks=2, n_draws=100, seed=3)
    b = robustness.random_stock_benchmark(store, dates, n_stocks=2, n_draws=100, seed=3)
    assert a["annual_returns"] == b["annual_returns"]
    assert a["n_stocks"] == 2
    assert a["n_draws"] == 100
    assert a["seed"] == 3
    assert len(a["annual_returns"]) == 100


def test_random_stock_benchmark_caps_to_available_codes():
    store, dates = _store()
    out = robustness.random_stock_benchmark(store, dates, n_stocks=99, n_draws=5)
    assert out["effective_stocks"] == 5
    assert out["n_stocks"] == 99


def test_percentile_rank():
    xs = [0.0, 0.1, 0.2, 0.3, 0.4]
    assert robustness.percentile_rank(xs, -1.0) == 0.0
    assert robustness.percentile_rank(xs, 1.0) == 1.0
    assert robustness.percentile_rank(xs, 0.2) == pytest.approx(0.5)


def test_bootstrap_trade_returns_empty_and_seeded():
    empty = robustness.bootstrap_trade_returns([])
    assert empty["n"] == 0
    xs = [100.0, -50.0, 20.0, -10.0, 30.0]
    a = robustness.bootstrap_trade_returns(xs, n_boot=200, seed=5)
    b = robustness.bootstrap_trade_returns(xs, n_boot=200, seed=5)
    assert a == b
    assert a["ci_low"] <= a["mean"] <= a["ci_high"]
