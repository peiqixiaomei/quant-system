"""Conclusion-rule tests: monotonicity tolerance and top-group reversal."""

from __future__ import annotations

import numpy as np
import pandas as pd

from research.run import _conclusion, _raw_distinct


def _result(mono: float, g4: float, g5: float, icir: float = 0.4) -> dict:
    return {
        "span": {
            "nonzero_total": 100,
            "nonzero_test_rebalance": 50,
            "nonzero_test_dates": 20,
            "raw_distinct_values": [0.0, 1.0, 2.0, 3.0],
            "n_groups": 5,
        },
        "test": {
            "ic": {"n_sections": 50, "ic_mean": 0.05, "icir": icir},
            "long_short": {"ann_return": 0.1},
            "groups": {
                "monotonicity": mono,
                "groups": {
                    "G4": {"mean": g4},
                    "G5": {"mean": g5},
                },
            },
        },
    }


def test_float_monotonicity_tolerance_is_effective_when_top_rises():
    conclusion = _conclusion(_result(0.39999999999999997, g4=0.01, g5=0.02))
    assert conclusion["status"] == "有效"


def test_top_group_reversal_stays_pending_despite_monotonicity():
    conclusion = _conclusion(_result(0.4, g4=0.02, g5=0.01))
    assert conclusion["status"] == "待定"
    assert "G5 < G4" in conclusion["reason"]
    assert conclusion["top_reversed"] is True


def test_weak_monotonicity_is_pending():
    conclusion = _conclusion(_result(0.2, g4=0.01, g5=0.02))
    assert conclusion["status"] == "待定"


def test_sparse_discrete_factor_reports_real_reason():
    result = _result(0.4, g4=0.01, g5=0.02)
    result["span"]["raw_distinct_values"] = [-1.0, 0.0, 1.0]
    result["span"]["nonzero_test_dates"] = 4
    result["span"]["nonzero_test_rebalance"] = 6
    conclusion = _conclusion(result)
    assert conclusion["status"] == "待定"
    assert "3 个值" in conclusion["reason"]
    assert "4 个截面" in conclusion["reason"]


def test_raw_distinct_serializes_only_small_value_sets():
    discrete = _raw_distinct(pd.DataFrame({"a": [-1.0, 0.0, 1.0, 0.0, np.nan]}))
    assert discrete == {"raw_distinct_count": 3, "raw_distinct_values": [-1.0, 0.0, 1.0]}

    continuous = _raw_distinct(pd.DataFrame({"a": np.linspace(0.0, 1.0, 500)}))
    assert continuous == {"raw_distinct_count": 500}
