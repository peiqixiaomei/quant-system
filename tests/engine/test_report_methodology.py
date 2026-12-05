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
    mt = ev["multiple_testing"]
    # B3：tested_n 除了主表 + ST 对照，还要计入试过又放弃的扰动/起点配置。
    assert mt["tested_n_with_pvalues"] == len(payload["results"]) + len(
        payload["st_control"]
    )
    assert mt["tested_n"] == mt["tested_n_with_pvalues"] + len(mt["extra_tested"])
    assert mt["tested_n"] >= mt["tested_n_with_pvalues"]
    assert mt["expected_false_positives"] == pytest.approx(0.05 * mt["tested_n"])


def test_multiple_testing_m_matches_each_correction(payload):
    """两个校正的 m 必须与它们各自实际使用的假设数一致（B3 的核心缺陷）。"""
    mt = payload["evidence"]["multiple_testing"]
    assert mt["correction_m"]["bonferroni"] == mt["tested_n"]
    assert mt["correction_m"]["benjamini_hochberg"] == mt["tested_n_with_pvalues"]
    assert mt["bonferroni"]["tested_n"] == mt["tested_n"]
    assert mt["benjamini_hochberg"]["tested_n"] == mt["tested_n_with_pvalues"]
    assert mt["correction_m"]["bonferroni"] > mt["correction_m"]["benjamini_hochberg"]
    assert mt["bonferroni"]["n_p_values"] == mt["tested_n_with_pvalues"]


def test_bonferroni_adjusted_p_uses_full_attempt_count(payload):
    """Bonferroni p 必须是 min(1, p * tested_n)，不能停在 p * 有 p 值的个数。"""
    mt = payload["evidence"]["multiple_testing"]
    m = mt["tested_n"]
    for row, raw, adjusted in zip(
        mt["per_config"], mt["bonferroni"]["p_values"], mt["bonferroni"]["adjusted_p_values"]
    ):
        assert raw == pytest.approx(row["p_value"])
        assert adjusted == pytest.approx(min(1.0, raw * m))
    # 拒绝数也按 m=tested_n 重算，不是按 len(results) 的旧值。
    expected_reject = sum(1 for p in mt["bonferroni"]["adjusted_p_values"] if p <= mt["alpha"])
    assert mt["bonferroni"]["n_rejected"] == expected_reject


def test_every_main_result_has_significance_and_credibility(payload):
    for r in payload["results"]:
        assert "significance" in r
        assert "credibility" in r
        assert 0 <= r["credibility"]["score"] <= 9
        assert r["credibility"]["rating"] in {"低", "中", "高"}
        # direction 是 PR #2 的 int（参与稳健性评分）；sig_direction 是展示枚举。
        assert r["credibility"]["direction"] in {-1, 0, 1}
        assert r["credibility"]["sig_direction"] in {
            "significant_positive",
            "significant_negative",
            "not_significant",
        }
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


def test_report_states_both_correction_m(payload):
    """报告散文必须把两个 m 分开写清楚，不能只出现一个 N。"""
    md = report.render_markdown(payload)
    mt = payload["evidence"]["multiple_testing"]
    mb = mt["correction_m"]["bonferroni"]
    mh = mt["correction_m"]["benjamini_hochberg"]
    assert f"m={mb}" in md
    assert f"m={mh}" in md
    assert f"Bonferroni 按 {mb} 个全试过的配置校正" in md
    assert f"{mh} 个有 p 值进入 BH" in md
    assert "评分依据 BH" in md
    assert "最保守上界" in md
    assert "两个数字不同不是矛盾，是两个问题的答案" in md
    # 表格头也必须各自标出 m，读者只看表也不能误读。
    assert f"显著性(0-3, BH m={mh})" in md
    assert f"Bonferroni p (m={mb})" in md
    assert f"BH p (m={mh})" in md


def test_report_does_not_claim_bonferroni_is_the_gate(payload):
    """认定规则必须与评分一致（BH），不能留下「两者都拒绝」这种陈旧门槛。"""
    md = report.render_markdown(payload)
    mt = payload["evidence"]["multiple_testing"]
    mb = mt["correction_m"]["bonferroni"]
    mh = mt["correction_m"]["benjamini_hochberg"]
    assert "两者都拒绝" not in md
    assert f"认定依据 BH(m={mh})" in md
    assert "即认为该配置的超额不是多重尝试的运气" in md
    assert f"Bonferroni(m={mb}) 把" in md
    assert "不作为认定门槛" in md
    assert "评分依据 BH" in md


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


def test_report_gives_each_evidence_kind_its_own_top_level_section(payload):
    """稳健性/随机基准/成本不能挂在「多重检验」章下，章节编号也不能断档。"""
    md = report.render_markdown(payload)
    headings = [line for line in md.splitlines() if line.startswith("## ")]
    numbered = [h for h in headings if h[3:4].isdigit()]
    assert [h.split(".")[0][3:] for h in numbered] == [str(n) for n in range(1, len(numbered) + 1)]
    for section in (
        "## 4. 多重检验校正",
        "## 5. 参数稳健性",
        "## 6. 时间稳健性",
        "## 7. 股票池敏感性",
        "## 8. 随机选股基准",
        "## 9. 成本敏感性",
    ):
        assert section in md

    def section_body(heading: str) -> str:
        start = md.index(heading)
        rest = md[start + len(heading) :]
        nxt = rest.find("\n## ")
        return rest if nxt < 0 else rest[:nxt]

    assert "成本敏感性" in section_body("## 9. 成本敏感性")
    assert "随机选股基准（Monte Carlo）" in section_body("## 8. 随机选股基准")
    # 第 4 节可以有导航表，但不能真的包含成本表或随机基准表。
    mt_body = section_body("## 4. 多重检验校正")
    assert "| 滑点 bps |" not in mt_body
    assert "**随机选股基准（Monte Carlo）**" not in mt_body
    assert "**参数扰动" not in mt_body


def test_report_changelog_lists_every_engine_file_this_work_touched(payload):
    md = report.render_markdown(payload)
    start = md.index("## 12. 改动清单")
    body = md[start:]
    for path in (
        "engine/stats.py",
        "engine/robustness.py",
        "engine/costs.py",
        "engine/methodology.py",
        "engine/report.py",
        "tests/engine/test_stats.py",
        "tests/engine/test_robustness.py",
        "tests/engine/test_costs.py",
        "tests/engine/test_methodology.py",
        "tests/engine/test_report_methodology.py",
        "engine/docs/backtest-report.md",
    ):
        assert f"`{path}`" in body, path


def test_sample_note_explains_codes_vs_in_range_universe(payload):
    """codes 是加载区间内的代码数，bootstrap 用的是区间内可用数，必须点明。"""
    md = report.render_markdown(payload)
    size = payload["evidence"]["per_signal"][0]["random_benchmark"]["universe_size"]
    assert f"codes={payload['data_version']['codes']}" in md
    assert f"区间内可用 {size} 只" in md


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
