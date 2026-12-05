"""规则声明与参数校验。"""
from __future__ import annotations

import pytest

from alerts.base import (
    AlertDraft,
    DeclarationError,
    ParamError,
    Rule,
    RuleSpec,
)
from alerts.rules import all_rules, describe_all


class _Dummy(Rule):
    spec = RuleSpec(
        id="dummy",
        name="dummy",
        version="1.0.0",
        severity="low",
        condition="never",
        why="test",
        inputs=({"dataset": "stock_daily", "fields": ["close"]},),
        params={"n": {"type": "int", "default": 3, "min": 1, "max": 5}},
        as_of_rule="as-of",
    )

    def scan(self, ctx, trade_date, params):
        return [AlertDraft(symbol="X", reason="r", evidence={}, evidence_key="k")]


def _spec(**kw) -> RuleSpec:
    base = dict(
        id="ok_rule",
        name="ok",
        version="1.0.0",
        severity="low",
        condition="c",
        why="w",
        inputs=({"dataset": "stock_daily", "fields": ["close"]},),
        params={},
        as_of_rule="a",
    )
    base.update(kw)
    return RuleSpec(**base)


@pytest.mark.parametrize(
    "kw, match",
    [
        ({"id": "Bad-Id"}, "id 非法"),
        ({"name": ""}, "缺少 name"),
        ({"version": "1.0"}, "version"),
        ({"severity": "critical"}, "severity"),
        ({"scope": "sector"}, "scope"),
        ({"condition": ""}, "condition"),
        ({"why": ""}, "condition"),
        ({"inputs": ()}, "inputs"),
        ({"as_of_rule": ""}, "as_of_rule"),
        ({"status": "draft"}, "status"),
    ],
)
def test_spec_validation(kw, match):
    with pytest.raises(DeclarationError, match=match):
        _spec(**kw).validate()


def test_param_validation():
    with pytest.raises(DeclarationError, match="参数 type"):
        _spec(params={"x": {"type": "date", "default": 1}}).validate()
    with pytest.raises(DeclarationError, match="缺少 default"):
        _spec(params={"x": {"type": "int"}}).validate()
    with pytest.raises(ParamError, match="下限"):
        _spec(params={"x": {"type": "int", "default": 0, "min": 1}}).validate()


def test_resolve_params_defaults_and_overrides():
    rule = _Dummy()
    assert rule.resolve_params(None) == {"n": 3}
    assert rule.resolve_params({"n": 5}) == {"n": 5}
    with pytest.raises(ParamError, match="大于上限"):
        rule.resolve_params({"n": 9})
    with pytest.raises(ParamError, match="未知参数"):
        rule.resolve_params({"zzz": 1})


def test_evaluate_rejects_mismatched_as_of():
    from alerts.base import AsOfViolation

    class Ctx:
        as_of = "2025-01-02"

    with pytest.raises(AsOfViolation):
        _Dummy().evaluate(Ctx(), "2025-01-03")


def test_registry_has_expected_rules():
    rules = all_rules()
    assert set(rules) == {
        "high_position_zhaban",
        "streak_height_first",
        "st_designation",
        "st_removal",
        "abnormal_turnover",
        "limit_down_surge",
        "limit_up_surge",
    }
    for desc in describe_all():
        assert desc["disclaimer"] == "研究参考 · 不可执行 · 未回测"
        assert desc["condition"] and desc["why"] and desc["as_of_rule"]
        assert desc["status"] in ("active", "watch", "retired")
