"""Conclusion-rule tests: monotonicity tolerance and top-group reversal."""

from __future__ import annotations

import numpy as np
import pandas as pd

from research.report import _coverage_banner
from research.run import _board, _conclusion, _raw_distinct


def test_board_counts_all_chinext_prefixes():
    assert _board("300001.SZ") == "ChiNext"
    assert _board("301000.SZ") == "ChiNext"
    assert _board("302132.SZ") == "ChiNext"
    assert _board("688001.SH") == "STAR"
    assert _board("600000.SH") == "SH main"
    assert _board("000001.SZ") == "SZ main"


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
        _coverage_banner({"sample": _sample(1500, 500, 1800, 10, pool_growth=500)})
    )
    assert "部分回填" in banner
    assert "回填完成后必须用同一代码重跑" in banner
    assert "成长板块覆盖仍然有限" in banner
    assert "完全缺席" not in banner


def test_coverage_banner_stays_partial_when_total_is_below_market_scale():
    # 成长板只数看着够，但总数远低于全市场规模 → 仍是部分回填。
    banner = "\n".join(
        _coverage_banner({"sample": _sample(2500, 1500, 3000, 10, pool_growth=1500)})
    )
    assert "部分回填" in banner
    assert "全量" not in banner
    assert "回填完成后必须用同一代码重跑" in banner


def test_coverage_banner_reports_full_coverage_at_market_scale():
    sample = {
        "boards": {
            "SH main": 1743,
            "SZ main": 1536,
            "ChiNext": 952,
            "STAR": 620,
            "other": 476,
        },
        "pool_codes": 5303,
        "pool_boards": {
            "SH main": 1737,
            "SZ main": 1529,
            "ChiNext": 952,
            "STAR": 616,
            "other": 469,
        },
        "all_null_st_codes": 0,
    }
    banner = "\n".join(_coverage_banner({"sample": sample}))
    assert "5327 只股票的**全量**快照" in banner
    # 合格池口径（pool_boards）：科创板 616 只。
    assert (
        "合格池 5303 只（沪市主板 1737 只、深市主板 1529 只、"
        "创业板 952 只、科创板 616 只、其他 469 只）"
    ) in banner
    # 快照口径（boards）：同一段后半句必须明说口径，科创板是 620 只，不能与 616 混用。
    assert "快照中创业板 952 只、科创板 620 只" in banner
    assert "部分回填" not in banner
    assert "回填完成后必须用同一代码重跑" not in banner
    assert "覆盖仍然有限" not in banner
    assert "幸存者偏差" in banner
    assert "0 只全为 NULL 被剔除" in banner
    assert "不能当作已验证" in banner


def _render_sample_section(monkeypatch, sample_overrides: dict) -> str:
    """Render the report with a stubbed sample block and return section 2."""
    import research.report as report

    results = _report_inputs()
    results["sample"].update(sample_overrides)
    text = report.render_report(results)
    start = text.index("## 2. 数据与样本")
    end = text.index("## 3. 方法论")
    return text[start:end]


def _render_limits_section(sample_overrides: dict) -> str:
    """Render the report and return the sample-limitations section."""
    import research.report as report

    results = _report_inputs()
    results["sample"].update(sample_overrides)
    text = report.render_report(results)
    start = text.index("## 5. 样本局限")
    end = text.index("## 6. 复现命令")
    return text[start:end]


def _render_advice_section(sample_overrides: dict) -> str:
    """Render the report and return the next-steps section."""
    import research.report as report

    results = _report_inputs()
    results["sample"].update(sample_overrides)
    text = report.render_report(results)
    start = text.index("## 7. 下一步建议")
    end = text.index("## 8. ST 事件研究")
    return text[start:end]


def _report_inputs() -> dict:
    return {
        "generated_at": "2026-12-05T00:00:00",
        "snapshot": {
            "path": "/tmp/snap.db",
            "rows": 100,
            "codes": 3,
            "start": "2020-09-30",
            "end": "2026-12-04",
            "mtime": "2026-12-05T00:00:00",
            "sha256": "deadbeef",
            "size_bytes": 1024,
        },
        "market": {"as_of": "2026-12-04", "rows": 100, "codes": 3},
        "config": {},
        "split": {
            "train_start": "2020-09-30",
            "train_end": "2024-10-10",
            "train_days": 1,
            "test_start": "2024-10-11",
            "test_end": "2026-12-04",
            "test_days": 1,
            "cut": "2024-10-11",
        },
        "label_stats": {
            "rebalance_dates_total": 1,
            "rebalance_sections": 1,
            "mean_pool": 3.0,
            "mean_labeled": 3.0,
            "drop_ratio": 0.0,
        },
        "sample": {
            "boards": {"SZ main": 3},
            "pool_codes": 3,
            "pool_boards": {"SZ main": 3},
            "st_null_rows": 0,
            "all_null_st_codes": 0,
            "all_null_st_boards": {},
            "ended_early": 0,
            "ended_last_st": {"st": 0, "normal": 0, "unknown": 0},
        },
        "industry_coverage": 3,
        "industry_sectors": 1,
        "factors": {},
        "st_event_study": {"summary": {"n_events": 0, "by_event": {}}, "events": []},
    }


def test_sample_section_drops_st_line_when_nothing_was_excluded():
    section = _render_sample_section(None, {})
    assert "全 NULL 被排除" not in section
    assert "板块构成 " not in section
    limits = _render_limits_section({})
    assert "行 NULL" not in limits
    # 全库无 NULL 时不得再写「非深市主板 is_st 全空」的错误前提。
    assert "非深市主板" not in limits
    assert "`is_st` 全库无 NULL" in limits


def test_limits_section_warns_when_st_history_is_incomplete():
    limits = _render_limits_section(
        {"st_null_rows": 500, "all_null_st_codes": 2, "all_null_st_boards": {"SH main": 2}}
    )
    assert "非深市主板" not in limits
    assert "`is_st` 有 2 只全空" in limits
    assert "沪市主板 2 只" in limits


def test_limits_section_full_coverage_drops_backfill_rerun_wording():
    limits = _render_limits_section(
        {
            "boards": {
                "SH main": 1743,
                "SZ main": 1536,
                "ChiNext": 1428,
                "STAR": 620,
            },
            "pool_boards": {
                "SH main": 1737,
                "SZ main": 1529,
                "ChiNext": 1421,
                "STAR": 616,
            },
            "pool_codes": 5303,
        }
    )
    assert "数据补齐后必须重跑" not in limits
    assert "回填仍在进行" not in limits
    assert "样本期 2020-09 至 2026-12、test 窗口仍短" in limits
    assert "样本期延长后需重跑" in limits


def test_limits_section_partial_coverage_keeps_backfill_wording():
    limits = _render_limits_section({"pool_codes": 579})
    assert "回填仍在进行" in limits
    assert "数据补齐后必须重跑" in limits


def test_advice_section_full_coverage_drops_backfill_wording():
    section = _render_advice_section(
        {
            "boards": {
                "SH main": 1743,
                "SZ main": 1536,
                "ChiNext": 1428,
                "STAR": 620,
            },
            "pool_codes": 5303,
        }
    )
    assert "数据补齐后" not in section
    assert "字段补齐、样本期延长后按同一代码重跑" in section


def test_advice_section_partial_coverage_keeps_backfill_wording():
    section = _render_advice_section({"pool_codes": 579})
    assert "数据补齐后按同一代码重跑" in section


def test_partial_banner_uses_shared_market_size_constant():
    from research.report import FULL_MARKET_CODES

    banner = "\n".join(_coverage_banner({"sample": _sample(768, 0, 579, 187)}))
    assert f"全市场约 {FULL_MARKET_CODES:,} 只" in banner
    assert "全市场约 5,300 只" in banner


def test_st_section_coverage_uses_canonical_codes():
    import research.report as report

    results = _report_inputs()
    results["sample"]["st_ever_codes"] = 578
    results["snapshot"]["codes"] = 5327
    results["snapshot"]["codes_canonical"] = 5326
    text = report.render_report(results)
    start = text.index("## 8. ST 事件研究")
    section = text[start:]
    # 面向用户的覆盖数字一律用映射口径，不用库级 5327。
    assert "5326 只中 578 只曾为 ST" in section
    assert "5327 只中" not in section
    assert "约 584" not in section


def test_report_never_mixes_library_and_canonical_code_counts_in_one_section():
    """同一段里不能同时出现 5327（库级）与 5326（映射口径）。"""
    import research.report as report

    results = _report_inputs()
    results["snapshot"].update({"codes": 5327, "codes_canonical": 5326, "rows_canonical": 7252512})
    results["sample"]["boards"] = {"SZ main": 5326}
    results["sample"]["st_ever_codes"] = 578
    text = report.render_report(results)

    for heading, next_heading in (
        ("## 1. 摘要", "## 2. 数据与样本"),
        ("## 5. 样本局限", "## 6. 复现命令"),
        ("## 8. ST 事件研究", None),
    ):
        start = text.index(heading)
        end = text.index(next_heading) if next_heading else len(text)
        section = text[start:end]
        assert "5326" in section
        assert "5327" not in section, heading
    # 第 2 节只有 provenance 那一行允许出现库级 5327，并注明含旧代码。
    section2 = text[text.index("## 2. 数据与样本") : text.index("## 3. 方法论")]
    provenance = [ln for ln in section2.splitlines() if "5327" in ln]
    assert len(provenance) == 1
    assert "库级原始计数" in provenance[0]
    assert "含换代码前的旧代码" in provenance[0]
    assert "映射口径多 1 只" in provenance[0]


def test_sample_section_keeps_st_line_when_something_was_excluded():
    section = _render_sample_section(
        None,
        {
            "st_null_rows": 500,
            "all_null_st_codes": 2,
            "all_null_st_boards": {"SZ main": 2},
        },
    )
    assert "全 NULL 被排除 2 只，板块构成 深市主板 2 只" in section
    limits = _render_limits_section(
        {"st_null_rows": 500, "all_null_st_codes": 2}
    )
    assert "500 行 NULL" in limits
