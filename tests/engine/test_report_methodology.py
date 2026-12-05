"""报告方法论段落：多重检验、参数/分年/起点/随机基准/成本、可信度。"""

from __future__ import annotations

import pytest

from engine import methodology, report
from tests.engine.test_report_aux import main_db  # noqa: F401 - pytest fixture


@pytest.fixture()
def payload(main_db):  # noqa: F811 - fixture injection
    return report.run_suite(main_db, start="2023-07-03", end="2024-10-04")


def test_payload_has_evidence_and_seed(payload):
    ev = payload["evidence"]
    assert ev["seed"] == report.EVIDENCE_SEED
    assert ev["random_draws"] == report.RANDOM_DRAWS
    assert ev["universe_boot"] == report.UNIVERSE_BOOT
    assert ev["multiple_testing"]["tested_n"] == len(payload["results"]) + len(
        payload["st_control"]
    )
    assert ev["multiple_testing"]["expected_false_positives"] == pytest.approx(
        0.05 * ev["multiple_testing"]["tested_n"]
    )


def test_every_main_result_has_significance_and_credibility(payload):
    for r in payload["results"]:
        assert "significance" in r
        assert "credibility" in r
        assert 0 <= r["credibility"]["score"] <= 9
        assert r["credibility"]["rating"] in {"低", "中", "高"}
        assert r["significance"]["p_value"] == pytest.approx(r["significance"]["p_value"])
    assert any(
        r["credibility"]["components"]["robustness"]["score"] == 0
        and "未单独评估" in r["credibility"]["components"]["robustness"]["note"]
        for r in payload["results"]
    )


def test_evidence_per_signal_has_all_required_blocks(payload):
    for e in payload["evidence"]["per_signal"]:
        assert e["parameter"]["rows"]
        assert e["time"]["years"]
        assert e["starts"]["rows"]
        assert e["random_benchmark"]["annual_returns"]
        assert e["universe_bootstrap"]["annual_returns"]
        assert e["cost"]["rows"]
        assert e["random_benchmark"]["seed"] == report.EVIDENCE_SEED
        assert e["universe_bootstrap"]["seed"] == report.EVIDENCE_SEED


def test_evidence_period_matches_walkforward_oos(payload):
    """证据块必须跑在主表同一段样本外区间上，否则随机基准不可与主表对照。"""
    windows = payload["results"][0]["windows"]
    oos_start, oos_end = windows[0]["test"][0], windows[-1]["test"][1]
    ev = payload["evidence"]
    assert ev["period"]["start"] == oos_start
    assert ev["period"]["end"] == oos_end
    assert ev["period"]["n_windows"] == len(windows)
    for e in ev["per_signal"]:
        assert e["period"]["start"] == oos_start
        assert e["period"]["end"] == oos_end
        # 起点敏感性不能早于样本外起点
        assert all(r["start"] >= oos_start for r in e["starts"]["rows"])
        # 分年表覆盖的年份不能越出样本外区间
        years = {r["year"] for r in e["time"]["years"]}
        assert years <= {oos_start[:4], oos_end[:4]} | set(
            str(y) for y in range(int(oos_start[:4]), int(oos_end[:4]) + 1)
        )


def test_report_states_evidence_period(payload):
    md = report.render_markdown(payload)
    period = payload["evidence"]["period"]
    assert f"{period['start']} ~ {period['end']}" in md
    assert "样本外" in md
    assert "BH 的近似性" in md
    assert "complete null" in md


def test_report_markdown_contains_required_sections(payload):
    md = report.render_markdown(payload)
    for heading in (
        "结论可信度",
        "多重检验校正",
        "参数扰动",
        "分年表现",
        "起点敏感性",
        "股票池 bootstrap",
        "随机选股基准",
        "成本敏感性",
        "排除检查",
    ):
        assert heading in md
    assert "期望假阳性" in md
    assert "Newey-West" in md
    assert "双侧" in md
    assert str(report.EVIDENCE_SEED) in md


def test_report_markdown_does_not_crash_without_evidence():
    md = report.render_markdown(
        {
            "data_version": {
                "rows": 0,
                "codes": 0,
                "first_date": None,
                "last_date": None,
                "sha256": "0" * 64,
            },
            "aux": {},
            "start": "2024-01-01",
            "end": "2024-12-31",
            "walkforward": {"train": 250, "test": 60, "step": 60},
            "top_n": 5,
            "results": [],
            "st_control": [],
            "content_hash": "x",
            "total_seconds": 0,
        }
    )
    assert "历史版本" in md


def test_credibility_rewards_all_components():
    r = {
        "signal": "s",
        "params": {"x": 1},
        "holding_days": 5,
        "metrics": {"n_trades": 500},
        "windows": [{}] * 9,
        "excess": {"annual_return": 0.1},
        "excess_returns": [0.01] * 60,
    }
    mt = methodology.multiple_testing_for_results([r])
    out = methodology.credibility(
        r,
        mt,
        {
            "fragile_params": [],
            "base": 0.1,
            "rows": [{"param": "base", "metric": 0.1}, {"param": "x", "metric": 0.12}],
            "time": {"years": [{"year": "2024", "return": 0.1}, {"year": "2025", "return": 0.2}]},
            "starts": {"rows": [{"start": "2024-07-31", "metric": 0.1}]},
        },
        {"percentile": 0.99},
        {"death": None, "survives": True},
    )
    assert out["components"]["sample"]["score"] == 3
    assert out["components"]["robustness"]["score"] == 3
    assert out["score"] >= 6
