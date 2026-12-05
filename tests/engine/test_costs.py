"""成本敏感性：滑点/佣金档位、死亡成本判定、固定 seed 无关的确定性。"""

from __future__ import annotations

import pytest

from engine import costs
from engine.matcher import FeeModel


def test_scale_fees_only_commission():
    base = FeeModel()
    doubled = costs.scale_fees(base, 2.0)
    assert doubled.commission_bps == pytest.approx(base.commission_bps * 2)
    assert doubled.min_commission == pytest.approx(base.min_commission * 2)
    assert doubled.stamp_duty_bps == base.stamp_duty_bps
    assert doubled.transfer_fee_bps == base.transfer_fee_bps


def test_cost_scenarios_order_and_size():
    rows = costs.cost_scenarios((0, 5, 10, 20), (1, 2))
    assert len(rows) == 8
    assert rows[0]["slippage_bps"] == 0
    assert rows[0]["commission_multiplier"] == 1
    assert rows[-1]["slippage_bps"] == 20
    assert rows[-1]["commission_multiplier"] == 2


def test_cost_sensitivity_detects_death_cost():
    def run(matcher):
        # 0bps +10%，每 5bps 扣 4%，20bps 时为 -6%
        return {"annual_return": 0.10 - matcher.slippage_bps * 0.008}

    out = costs.cost_sensitivity(run)
    assert out["base"] == pytest.approx(0.06)
    assert out["death"] == {
        "slippage_bps": 20.0,
        "commission_multiplier": 1.0,
    }
    assert len(out["rows"]) == 8


def test_cost_sensitivity_no_death_when_always_positive():
    def run(matcher):
        return {"annual_return": 0.5}

    out = costs.cost_sensitivity(run)
    assert out["death"] is None
    assert out["base_positive"] is True
    assert out["survives"] is True
    assert out["worst_case"]["metric"] == pytest.approx(0.5)


def test_cost_gate_rejects_strategy_negative_at_every_cost():
    """全程为负 = 没有死亡点，但不能算通过成本检查。"""

    def run(matcher):
        return {"annual_return": -0.4}

    out = costs.cost_sensitivity(run)
    assert out["death"] is None
    assert out["base_positive"] is False
    assert out["survives"] is False


def test_cost_gate_fails_when_only_worst_case_is_negative():
    """基准档为正，但 20bps/2x 档转负：不通过成本检查。"""
    base_commission = FeeModel().commission_bps

    def run(matcher):
        penalty = 0.01 * matcher.slippage_bps + 0.1 * (
            matcher.fees.commission_bps - base_commission
        )
        return {"annual_return": 0.30 - penalty}

    out = costs.cost_sensitivity(run)
    assert out["base_positive"] is True
    assert out["worst_case"]["slippage_bps"] == 20.0
    assert out["worst_case"]["commission_multiplier"] == 2.0
    assert out["worst_case"]["metric"] <= 0
    assert out["survives"] is False


def test_cost_sensitivity_doubled_commission_lowers_metric():
    def run(matcher):
        return {"annual_return": 0.20 - matcher.fees.commission_bps / 1000}

    out = costs.cost_sensitivity(run)
    one = next(r for r in out["rows"] if r["slippage_bps"] == 5 and r["commission_multiplier"] == 1)
    two = next(r for r in out["rows"] if r["slippage_bps"] == 5 and r["commission_multiplier"] == 2)
    assert two["metric"] < one["metric"]


def test_b5_base_scenario_is_explicit_and_reported():
    def run(matcher):
        return {"annual_return": 0.1}

    out = costs.cost_sensitivity(run, base_slippage_bps=10.0, base_commission_multiplier=2.0)
    assert out["base_scenario"] == {
        "slippage_bps": 10.0,
        "commission_multiplier": 2.0,
        "label": "slip=10bps, comm×2",
    }
    # 基准档随参数变化，不再写死 5bps/1x
    assert out["base"] == pytest.approx(0.1)


def test_b5_default_base_is_still_5bps_1x():
    """默认基准档必须是 5bps/1x：survives 依赖那一行，默认值一变全被挡在门外。"""

    def run(matcher):
        # 只有 5bps/1x 那档为正，其他档为负
        if matcher.slippage_bps == 5 and matcher.fees.commission_bps == FeeModel().commission_bps:
            return {"annual_return": 0.2}
        return {"annual_return": -0.1}

    out = costs.cost_sensitivity(run)
    assert out["base_scenario"]["slippage_bps"] == 5.0
    assert out["base_scenario"]["commission_multiplier"] == 1.0
    assert out["base"] == pytest.approx(0.2)
    # 基准档落在正确的行上；最苛刻档为负，所以不通过成本检查
    assert out["base_positive"] is True
    assert out["survives"] is False


def test_b6_turnover_is_two_sided():
    from engine import metrics

    # traded_notional 同时累加买卖两边，换手是双边口径
    assert metrics.turnover(200.0, [100.0]) == pytest.approx(2.0)
    assert metrics.summarize([100.0, 100.0], [], 200.0)["turnover_side"] == "two-sided"


def test_cost_sensitivity_records_error():
    def run(matcher):
        if matcher.slippage_bps == 10:
            raise RuntimeError("boom")
        return {"annual_return": 0.1}

    out = costs.cost_sensitivity(run)
    assert any(r["error"] for r in out["rows"])
    assert out["base"] == pytest.approx(0.1)
