"""Conclusion-rule tests: monotonicity tolerance and top-group reversal."""

from __future__ import annotations

import numpy as np
import pandas as pd

from research.report import _coverage_banner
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


def _sample(
    total_main: int,
    total_growth: int,
    pool: int,
    null_st: int,
    pool_growth: int = 0,
) -> dict:
    return {
        "boards": {"SZ main": total_main, "ChiNext": total_growth},
        "pool_codes": pool,
        "pool_boards": {"SZ main": pool - pool_growth, "ChiNext": pool_growth}
        if pool_growth
        else {"SZ main": pool},
        "all_null_st_codes": null_st,
    }


def test_coverage_banner_states_actual_counts_and_survivorship():
    banner = "\n".join(_coverage_banner({"sample": _sample(764, 3, 579, 187)}))
    assert "767 只" in banner
    assert "合格池 579 只" in banner
    assert "创业板/科创板仅 3 只" in banner
    assert "幸存者偏差" in banner
    assert "187 只全为 NULL" in banner
    assert "不能当作已验证" in banner


def test_coverage_banner_flags_growth_board_absence():
    banner = "\n".join(_coverage_banner({"sample": _sample(768, 0, 579, 187)}))
    assert "创业板/科创板完全缺席" in banner


def test_coverage_banner_softens_wording_when_growth_board_is_covered():
    banner = "\n".join(
        _coverage_banner({"sample": _sample(3000, 1500, 4000, 10, pool_growth=1500)})
    )
    assert "成长板块覆盖仍然有限" in banner
    assert "完全缺席" not in banner
