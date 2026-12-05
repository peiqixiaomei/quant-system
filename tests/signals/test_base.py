"""基类与防未来函数。"""
from __future__ import annotations

import pytest

from signals.base import (
    AsOfViolation,
    Bar,
    DeclarationError,
    ParamError,
    Signal,
    SignalResult,
    guard_as_of,
)


def test_guard_as_of_rejects_future_bar():
    rows = [Bar("000001.SZ", "2026-12-05", 1, 1, 1, 1, 1, 1)]
    with pytest.raises(AsOfViolation):
        guard_as_of(rows, "2026-12-04")


def test_guard_as_of_accepts_boundary():
    rows = [Bar("000001.SZ", "2026-12-04", 1, 1, 1, 1, 1, 1)]
    guard_as_of(rows, "2026-12-04")  # 恰好等于 as_of 允许


class _Bad(Signal):
    id = "bad"
    name = "bad"
    version = "0.1.0"
    inputs = [{"dataset": "stock_daily", "fields": ["close"]}]
    params = {"n": {"type": "int", "default": 3, "min": 1, "max": 10}}
    as_of_rule = "x"
    output = {"direction": "1", "reason": "x"}
    sample_gate = 1
    status = "draft"

    def evaluate(self, view, trade_date, params):  # pragma: no cover - 不执行
        return [], {}


def test_declaration_requires_disclaimer():
    class NoDisclaimer(_Bad):
        id = "bad2"
        disclaimer = "随便写"

    with pytest.raises(DeclarationError):
        NoDisclaimer().validate_declarations()


def test_declaration_rejects_bad_status():
    class BadStatus(_Bad):
        id = "bad3"
        status = "live"

    with pytest.raises(DeclarationError):
        BadStatus().validate_declarations()


def test_param_range_and_choices():
    sig = _Bad()
    assert sig.resolve_params({}) == {"n": 3}
    assert sig.resolve_params({"n": "5"}) == {"n": 5}
    with pytest.raises(ParamError):
        sig.resolve_params({"n": 99})
    with pytest.raises(ParamError):
        sig.resolve_params({"unknown": 1})


def test_score_bounds_enforced():
    class _Echo(_Bad):
        id = "echo"

        def evaluate(self, view, trade_date, params):
            return [SignalResult("000001.SZ", trade_date, 1, 1.5, "x")], {}

    with pytest.raises(Exception):
        # run 会校验 view.as_of == trade_date，这里用最小 stub
        class V:
            as_of = "2026-12-04"
            aux = type("A", (), {"st_source": "none", "industry_source": "none",
                                 "has_st": False, "has_industry": False})()
        _Echo().run(V(), "2026-12-04")
