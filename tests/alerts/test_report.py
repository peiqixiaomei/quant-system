"""报告生成：各区块覆盖、幂等、无未来函数、空数据日、t 值口径。"""
from __future__ import annotations

import json
import sqlite3

import pytest

from alerts.base import Alert, DISCLAIMER
from alerts.context import Dataset
from alerts.engine import DayResult
from alerts.report import (
    BUCKETS,
    build_daily_review,
    build_research,
    canonical_json,
    classify,
    histogram,
    render_markdown,
)
from alerts.reports import (
    build_and_store,
    get_report,
    list_reports,
    store_report,
)

BASE = "600000.SH"
TRADE_DATE = "2025-01-10"  # dates 夹具里第 8 个工作日


def _day(alerts=None, trade_date=TRADE_DATE) -> DayResult:
    return DayResult(trade_date=trade_date, alerts=list(alerts or []))


def _alert(rule_id="high_position_zhaban", symbol="600001.SH", severity="high", key="k"):
    return Alert(
        rule_id=rule_id,
        rule_version="1.0.0",
        trade_date=TRADE_DATE,
        symbol=symbol,
        severity=severity,
        evidence_key=key,
        reason="测试用",
        evidence={"x": 1},
    )


# ---------------------------------------------------------------- 涨跌分布
def test_buckets_cover_all_real_values_and_sum_to_sample():
    vals = [-11.0, -10.0, -9.99, -7.0, -1.0, 0.0, 1.0, 9.99, 10.0, 11.0]
    counts = histogram(vals)
    assert list(counts) == [name for name, _, _ in BUCKETS]
    assert sum(counts.values()) == len(vals)
    assert counts["<=-10"] == 1      # -11（左闭右开，-10 归下一档）
    assert counts["-10~-7"] == 2     # -10, -9.99（-7 归下一档）
    assert counts["1~3"] == 1        # 1.0
    assert counts[">=10"] == 2       # 10, 11
    with pytest.raises(ValueError):
        classify(float("nan"))


# ---------------------------------------------------------------- 日报各区块
def test_daily_review_has_all_sections(dataset, dates):
    def fill(b):
        b.flat(BASE, dates, price=10.0)
        b.bar("600001.SH", TRADE_DATE, close=11.0, pre_close=10.0)   # 涨停
        b.bar("600002.SZ", TRADE_DATE, close=9.0, pre_close=10.0)    # 跌停
        b.bar("600003.SH", TRADE_DATE, close=10.2, pre_close=10.0, high=11.0)  # 触板未封

    ds, _, _ = dataset(fill)
    pool = [
        {"code": "600001.SH", "limit_type": "up", "board_count": 1},
        {"code": "600003.SH", "limit_type": "break", "board_count": None},
    ]
    rep = build_daily_review(
        ds,
        TRADE_DATE,
        day_result=_day([_alert(severity="high")]),
        pool_rows=pool,
        signal_runs=[{"signal_id": "s1", "status": "ok", "count": 1, "codes": ["600001.SH"]}],
    )
    assert rep["report_type"] == "daily_review"
    assert rep["has_data"] is True
    assert rep["disclaimer"] == DISCLAIMER
    assert rep["data_as_of"] == TRADE_DATE

    b = rep["breadth"]
    assert len(b["buckets"]) == 11
    assert sum(x["count"] for x in b["buckets"]) == b["sample"] == b["total"]
    assert b["sum_matches_sample"] is True
    assert "左闭右开" in b["spec"]
    assert b["up_count"] + b["down_count"] + b["flat_count"] == b["sample"]

    lad = rep["limit_ladder"]
    assert lad["up_total"] == 1 and lad["break_total"] == 1
    assert lad["tiers"] == [
        {"tier": "首板", "count": 1},
        {"tier": "二板", "count": 0},
        {"tier": "三板+", "count": 0},
    ]
    assert lad["break_rate"]["numerator"] == 1
    assert lad["break_rate"]["denominator"] == 2
    assert lad["break_rate"]["value"] == pytest.approx(0.5)
    assert "分子" in lad["break_rate"]["spec"] and "分母" in lad["break_rate"]["spec"]
    # 价格复算对照：600001 封板，600003 触板未封
    assert lad["price_check"]["sealed_up"] >= 1
    assert lad["price_check"]["touched_up"] >= 2

    al = rep["alerts"]
    assert al["total"] == 1
    assert {x["severity"] for x in al["by_severity"]} == {"info", "low", "medium", "high"}
    assert al["by_severity"][-1]["count"] == 1  # high
    assert al["by_rule"][0]["rule_id"] == "high_position_zhaban"
    assert rep["signals"]["items"][0]["signal_id"] == "s1"
    assert any("研究参考" in n for n in rep["risk_notes"])


def test_daily_review_tier_buckets(dataset, dates):
    ds, _, _ = dataset()
    pool = [
        {"code": f"60{i:04d}.SH", "limit_type": "up", "board_count": bc}
        for i, bc in enumerate([1, 1, 2, 3, 5, None])
    ]
    rep = build_daily_review(ds, TRADE_DATE, day_result=_day(), pool_rows=pool)
    tiers = {t["tier"]: t["count"] for t in rep["limit_ladder"]["tiers"]}
    assert tiers == {"首板": 2, "二板": 1, "三板+": 2}
    assert rep["limit_ladder"]["unknown_board_count"] == 1
    assert rep["limit_ladder"]["break_rate"]["value"] == 0.0  # 无炸板
    empty = build_daily_review(ds, TRADE_DATE, day_result=_day(), pool_rows=[])
    assert empty["limit_ladder"]["break_rate"]["value"] is None  # 分母 0 不除零


def test_markdown_is_deterministic_and_timestamp_free(dataset, dates):
    ds, _, _ = dataset()
    rep = build_daily_review(ds, TRADE_DATE, day_result=_day([_alert()]), pool_rows=[])
    md1 = render_markdown(rep)
    md2 = render_markdown(
        build_daily_review(ds, TRADE_DATE, day_result=_day([_alert()]), pool_rows=[])
    )
    assert md1 == md2
    assert "2026-" not in md1  # 无生成时间戳
    assert DISCLAIMER in md1


# ---------------------------------------------------------------- 回填文案两态
def _two_code_ds(dataset, dates):
    def fill(b):
        b.flat(BASE, dates, price=10.0)
        b.bar("600001.SH", TRADE_DATE, close=11.0, pre_close=10.0)

    return dataset(fill)[0]


def test_daily_review_partial_coverage_keeps_backfill_warning(dataset, dates):
    """部分覆盖：库内覆盖 2 只 / 全市场 5327 只，保留「仍在回填 / 需重跑」警示。"""
    ds = _two_code_ds(dataset, dates)
    rep = build_daily_review(
        ds, TRADE_DATE, day_result=_day(), pool_rows=[], market_pool_size=5327
    )
    notes = " ".join(rep["risk_notes"])
    assert "库内覆盖 2 只 / 全市场 5327 只" in notes
    assert "仍在回填" in notes
    assert "需重跑" in notes
    assert "横截面统计基于全市场股票池" not in notes
    md = render_markdown(rep)
    assert "仍在回填" in md
    assert "需重跑" in md


def test_daily_review_full_coverage_drops_backfill_warning(dataset, dates):
    """全量覆盖：库内覆盖 2 只 / 池 2 只，改写成库级覆盖率并保留当日 bars 信息。"""
    ds = _two_code_ds(dataset, dates)
    rep = build_daily_review(
        ds, TRADE_DATE, day_result=_day(), pool_rows=[], market_pool_size=2
    )
    notes = " ".join(rep["risk_notes"])
    assert "库内覆盖 2 只 / 全市场 2 只（100.0%）" in notes
    assert "当日有行情 2 只" in notes
    assert "长期停牌/退市" in notes
    assert "仍在回填" not in notes
    assert "需重跑" not in notes
    md = render_markdown(rep)
    assert "仍在回填" not in md
    assert "需重跑" not in md


def test_research_partial_coverage_keeps_backfill_warning(dataset):
    ds, _, _ = dataset()
    rep = build_research(
        ds, TRADE_DATE, day_result=_day([_alert()]), market_pool_size=5327
    )
    notes = " ".join(rep["risk_notes"])
    assert "库内覆盖 1 只 / 全市场 5327 只" in notes
    assert "仍在回填" in notes
    assert "需重跑" in notes


def test_research_full_coverage_drops_backfill_warning(dataset):
    ds, _, _ = dataset()
    rep = build_research(
        ds, TRADE_DATE, day_result=_day([_alert()]), market_pool_size=1
    )
    notes = " ".join(rep["risk_notes"])
    assert "库内覆盖 1 只 / 全市场 1 只（100.0%）" in notes
    assert "仍在回填" not in notes
    assert "需重跑" not in notes


def test_coverage_judge_on_real_canonical_numbers():
    """真实数字：全量 5327/5327 判全量；回填期 1400/5327 判部分。"""
    from engine.report import coverage_ratio, is_full_coverage

    assert is_full_coverage(5327, 5327) is True
    assert coverage_ratio(5327, 5327) == pytest.approx(1.0)
    assert is_full_coverage(1400, 5327) is False
    assert coverage_ratio(1400, 5327) == pytest.approx(0.2628, abs=1e-4)
    # 单日 bars（5219）不参与判定，仅作信息展示。
    assert is_full_coverage(5219, 5327) is False


def test_missing_stock_meta_falls_back_to_constant(dataset):
    """stock_meta 不可用（分母 None）时回退 5327 并注明回退原因。"""
    ds, _, _ = dataset()
    rep = build_daily_review(ds, TRADE_DATE, day_result=_day(), pool_rows=[])
    notes = " ".join(rep["risk_notes"])
    assert "全市场 5327 只" in notes
    assert "全市场分母为回退值" in notes
    assert "仍在回填" in notes


def test_library_level_coverage_judges_backfilled(dataset):
    """库级口径：分子传库内全表 distinct code，历史日也判全量（不再误报回填）。"""
    ds, _, _ = dataset()
    for builder in (build_daily_review, build_research):
        rep = builder(
            ds, TRADE_DATE, day_result=_day(), market_pool_size=2,
            **({"pool_rows": []} if builder is build_daily_review else {}),
            market_pool_covered=2,
        )
        notes = " ".join(rep["risk_notes"])
        assert "库内覆盖 2 只 / 全市场 2 只（100.0%）" in notes
        assert "仍在回填" not in notes
        assert "数据补齐后" not in notes


def test_library_level_coverage_flags_partial_snapshot(dataset):
    """区分力：stock_meta 5327 + stock_daily 仅 1 只 → 仍判回填中，比值明显 <0.99。"""
    ds, _, _ = dataset()
    rep = build_daily_review(
        ds, TRADE_DATE, day_result=_day(), pool_rows=[],
        market_pool_size=5327, market_pool_covered=1,
    )
    notes = " ".join(rep["risk_notes"])
    assert "库内覆盖 1 只 / 全市场 5327 只（0.0%）" in notes
    assert "仍在回填" in notes
    assert "数据补齐后需重跑" in notes
    from engine.report import coverage_ratio

    assert coverage_ratio(1, 5327) < 0.99
    assert coverage_ratio(1400, 5327) < 0.99  # 回填中途快照（按股票整段补）


def test_build_and_store_uses_library_level_coverage(make_db, tmp_path):
    """落库路径：stock_meta 5327 与库内 distinct code 全表计数决定判据，不看当日 bars。"""

    def fill(b):
        b.flat(BASE, ["2025-01-06", "2025-01-07", "2025-01-08"], price=10.0)
        b.bar("600001.SH", "2025-01-08", close=11.0, pre_close=10.0)

    market = make_db(fill)
    conn = sqlite3.connect(market)
    try:
        conn.execute("CREATE TABLE stock_meta (code TEXT PRIMARY KEY, as_of TEXT)")
        conn.executemany(
            "INSERT INTO stock_meta VALUES (?, ?)",
            [(c, "2026-12-05 00:00:00") for c in ("600000.SH", "600001.SH")],
        )
        conn.commit()
    finally:
        conn.close()
    stored = build_and_store(
        "2025-01-08", market, alerts_db=tmp_path / "missing.sqlite",
        out_db=tmp_path / "reports.sqlite", include_signals=False,
    )
    notes = " ".join(stored["content"]["risk_notes"])
    assert "库内覆盖 2 只 / 全市场 2 只（100.0%）" in notes
    assert "仍在回填" not in notes
    assert "当日有行情 2 只" in notes


def test_load_market_pool_size_reads_stock_meta(make_db, tmp_path):
    from alerts.reports import load_market_pool_size

    def fill(b):
        b.flat(BASE, ["2025-01-06", "2025-01-07"], price=10.0)

    path = make_db(fill)
    assert load_market_pool_size(path) is None  # 无 stock_meta 表
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE stock_meta (code TEXT PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO stock_meta VALUES (?)",
            [("600000.SH",), ("600001.SH",), ("600002.SZ",)],
        )
        conn.commit()
    finally:
        conn.close()
    assert load_market_pool_size(path) == 3


def test_load_market_pool_covered_counts_distinct_codes(make_db):
    from alerts.reports import load_market_pool_covered

    def fill(b):
        b.flat(BASE, ["2025-01-06", "2025-01-07"], price=10.0)
        b.bar("600001.SH", "2025-01-07", close=11.0, pre_close=10.0)

    path = make_db(fill)
    # 全表 distinct code：与 trade_date 无关（库级判据的分子）。
    assert load_market_pool_covered(path) == 2
    assert load_market_pool_covered("missing.db") is None


def test_load_market_pool_covered_folds_code_changes(make_db):
    """分子与分母同口径：换代码的两个代码只算一只。"""
    from alerts.reports import load_market_pool_covered

    def fill(b):
        b.flat(BASE, ["2025-01-06", "2025-01-07"], price=10.0)
        b.bar("300114.SZ", "2025-01-07", close=11.0, pre_close=10.0)
        b.bar("302132.SZ", "2025-01-07", close=11.0, pre_close=10.0)

    path = make_db(fill)
    # 600000.SH + 300114.SZ/302132.SZ（折叠为 1）= 2。
    assert load_market_pool_covered(path) == 2


# ---------------------------------------------------------------- 空数据日
def test_empty_day_does_not_crash_and_says_no_data(dataset):
    ds, _, _ = dataset()
    rep = build_daily_review(ds, "2024-06-03", day_result=None)
    assert rep["has_data"] is False
    assert "无行情数据" in rep["no_data_reason"]
    assert rep["breadth"]["total"] == 0
    assert rep["breadth"]["sum_matches_sample"] is True
    assert rep["limit_ladder"]["tiers"][0]["count"] == 0
    assert rep["alerts"]["total"] == 0
    assert any("无行情数据" in n for n in rep["risk_notes"])
    assert "无数据" in render_markdown(rep)


def test_empty_day_research(dataset):
    ds, _, _ = dataset()
    rep = build_research(ds, "2024-06-03")
    assert rep["has_data"] is False
    assert rep["triggered_rule_count"] == 0
    assert rep["rules"] == []
    assert "无行情数据" in rep["no_data_reason"]


# ---------------------------------------------------------------- 无未来函数
def test_report_ignores_rows_after_trade_date(dataset, dates):
    """构造 trade_date 之后的行情，报告内容必须与「物理不含未来行」逐字节一致。"""

    def fill(b):
        b.flat(BASE, dates, price=10.0)
        b.bar("600001.SH", TRADE_DATE, close=11.0, pre_close=10.0)
        # 未来行：若被读取，涨停家数/分布会变
        b.bar("600002.SH", dates[20], close=20.0, pre_close=10.0)
        b.bar("600002.SH", dates[21], close=5.0, pre_close=20.0)

    ds_with_future, _, path = dataset(fill)
    # 同一份库按 end=trade_date 载入：物理裁剪，作为对照基准
    ds_from_db = Dataset.from_sqlite(path, end=TRADE_DATE)
    bars = [b for b in ds_with_future.bars if b.trade_date <= TRADE_DATE]
    ds_truncated = Dataset(bars, [d for d in ds_with_future.calendar if d <= TRADE_DATE])

    a = build_daily_review(ds_with_future, TRADE_DATE, day_result=_day([_alert()]), pool_rows=[])
    b = build_daily_review(ds_truncated, TRADE_DATE, day_result=_day([_alert()]), pool_rows=[])
    c = build_daily_review(ds_from_db, TRADE_DATE, day_result=_day([_alert()]), pool_rows=[])
    assert canonical_json(a) == canonical_json(b) == canonical_json(c)
    assert a["universe"]["rows"] == b["universe"]["rows"]
    # 未来行若被读到，样本会多 1 只（600002.SH 只在 dates[20]/[21] 出现）
    assert a["universe"]["rows"] == 2


def test_build_and_store_excludes_future_rows_from_db(make_db, tmp_path):
    """落库路径：Dataset 以 end=trade_date 载入，未来行不进报告。"""

    def fill(b):
        b.flat(BASE, ["2025-01-06", "2025-01-07", "2025-01-08"], price=10.0)
        b.bar("600001.SH", "2025-01-08", close=11.0, pre_close=10.0)
        b.bar("600001.SH", "2025-01-09", close=9.0, pre_close=11.0)  # 未来行

    path = make_db(fill)
    stored = build_and_store(
        "2025-01-08",
        path,
        report_type="daily_review",
        alerts_db=tmp_path / "missing_alerts.sqlite",
        out_db=tmp_path / "reports.sqlite",
        include_signals=False,
    )
    assert stored["content"]["has_data"] is True
    assert stored["content"]["universe"]["rows"] == 2  # BASE + 600001，不含 01-09


# ---------------------------------------------------------------- 研究报告
def test_research_cites_cluster_t_only(dataset, dates):
    ds, _, _ = dataset()
    replay_table = [
        {
            "rule_id": "high_position_zhaban",
            "scope": "symbol",
            "hits": 10,
            "hit_days": 4,
            "symbols": 3,
            "by_horizon": {
                "5": {
                    "n": 9,
                    "n_clusters": 4,
                    "abs_mean_pct": -2.0,
                    "market_mean_pct": 0.5,
                    "excess_pct": -2.5,
                    "excess_se_pct": 0.1,       # iid，不得出现在报告
                    "t": -25.0,                  # iid，不得出现
                    "excess_se_cluster_pct": 0.8,
                    "t_cluster": -3.12,
                    "win_abs_pct": 33.3,
                    "win_excess_pct": 22.2,
                }
            },
        }
    ]
    rep = build_research(
        ds,
        TRADE_DATE,
        day_result=_day([_alert()]),
        replay_table=replay_table,
        replay_window={"start": "2024-01-02", "end": TRADE_DATE, "trading_days": 250},
    )
    assert rep["has_data"] is True
    assert rep["t_method"]["name"] == "cluster_by_trade_date"
    assert "t_cluster" in rep["t_method"]["spec"]
    assert rep["rules"][0]["hits_on_date"] == 1
    h = rep["rules"][0]["history"]["by_horizon"][0]
    assert h["t_cluster"] == -3.12
    assert set(h) == {
        "n", "samples", "clusters", "abs_mean_pct", "market_mean_pct", "excess_pct",
        "excess_se_cluster_pct", "t_cluster", "win_excess_pct",
    }
    md = render_markdown(rep)
    assert "t(cluster)" in md
    assert "t(iid" not in md
    assert "研究参考 · 不可执行 · 未回测" in md
    assert f"数据截至 {TRADE_DATE}" in md
    assert "回放窗口：2024-01-02" in md
    # 未触发规则单列
    assert "abnormal_turnover" in rep["untriggered_rules"]
    assert "high_position_zhaban" not in rep["untriggered_rules"]


def test_research_without_replay_marks_history_null(dataset):
    ds, _, _ = dataset()
    rep = build_research(ds, TRADE_DATE, day_result=_day([_alert()]))
    assert rep["rules"][0]["history"] is None
    assert "当日无触发规则" not in render_markdown(rep)


# ---------------------------------------------------------------- 落库幂等
def test_store_is_idempotent(tmp_path, dataset):
    ds, _, _ = dataset()
    content = build_daily_review(ds, TRADE_DATE, day_result=_day([_alert()]), pool_rows=[])
    md = render_markdown(content)
    db = tmp_path / "reports.sqlite"

    first = store_report(TRADE_DATE, "daily_review", content, md, out_db=db)
    second = store_report(TRADE_DATE, "daily_review", content, md, out_db=db)

    conn = sqlite3.connect(db)
    try:
        n = conn.execute("SELECT COUNT(*) FROM report").fetchone()[0]
        rows = conn.execute(
            "SELECT content_json, markdown FROM report WHERE trade_date=?", (TRADE_DATE,)
        ).fetchall()
    finally:
        conn.close()
    assert n == 1
    assert len(rows) == 1
    assert rows[0][0] == canonical_json(content)
    assert rows[0][1] == md
    # generated_at 独立字段：两次可能不同，但不进入内容
    assert "generated_at" not in first["content"]
    assert first["content"] == second["content"]

    got = get_report(TRADE_DATE, out_db=db)
    assert got["count"] == 1
    assert got["reports"][0]["content"] == content
    assert got["reports"][0]["generated_at"]


def test_store_keeps_two_report_types(tmp_path, dataset):
    ds, _, _ = dataset()
    daily = build_daily_review(ds, TRADE_DATE, day_result=_day(), pool_rows=[])
    research = build_research(ds, TRADE_DATE, day_result=_day())
    db = tmp_path / "reports.sqlite"
    store_report(TRADE_DATE, "daily_review", daily, render_markdown(daily), out_db=db)
    store_report(TRADE_DATE, "research", research, render_markdown(research), out_db=db)

    listed = list_reports(out_db=db)
    assert listed["count"] == 2
    assert [r["report_type"] for r in listed["reports"]] == ["daily_review", "research"]
    assert list_reports("research", out_db=db)["count"] == 1


def test_build_and_store_full_path(make_db, tmp_path):
    """端到端：canonical 库 + 预警库 → 报告落库 → 读取内容一致。"""

    def fill(b):
        b.flat(BASE, ["2025-01-06", "2025-01-07", "2025-01-08"], price=10.0)
        b.bar("600001.SH", "2025-01-08", close=11.0, pre_close=10.0)

    market = make_db(fill)
    alerts_db = tmp_path / "alerts.sqlite"
    out = tmp_path / "reports.sqlite"
    stored = build_and_store(
        "2025-01-08",
        market,
        alerts_db=alerts_db,
        out_db=out,
        include_signals=False,
    )
    assert stored["content"]["limit_ladder"]["up_total"] == 0  # 无池数据
    assert stored["content"]["has_data"] is True
    got = get_report("2025-01-08", out_db=out)
    assert json.loads(canonical_json(got["reports"][0]["content"])) == got["reports"][0]["content"]
