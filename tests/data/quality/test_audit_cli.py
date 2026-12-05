"""巡检 CLI：JSON/Markdown 产物、分级、快照历史与趋势 diff。"""
from __future__ import annotations

import json

from data.quality.audit import (
    diff_reports,
    load_previous,
    main,
    render_diff,
    render_markdown,
    run_audit,
    save_snapshot,
)
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def _clean(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", adj_factor=1.0),
        stock_row(code="000001.SZ", trade_date="2026-12-02", adj_factor=1.0),
    ])


def test_run_audit_structure(db_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _clean(con)
    con.close()
    result = run_audit(db_path, Context())
    payload = result.as_dict()
    assert payload["schema"] == "data-quality-audit/1"
    assert {c["id"] for c in payload["checks"]} >= {
        "breadth_11buckets", "pct_chg_consistency", "limit_flags", "ohlc_relation",
        "price_volume", "four_equal", "adj_factor", "trade_calendar", "as_of",
        "is_st", "delisted_coverage"}
    assert payload["overall_ok"] is True


def test_markdown_has_findings_and_samples(db_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    insert_rows(con, [stock_row(close=10.0, pre_close=9.8, pct_chg=8.0)])
    con.close()
    result = run_audit(db_path, Context())
    md = render_markdown(result)
    assert "pct_chg_consistency" in md
    assert "样本" in md and "000001.SZ" in md
    assert "只读 mode=ro" in md


def test_save_and_diff_two_snapshots(db_path, tmp_path):
    from tests.data.quality.conftest import make_con
    out = tmp_path / "reports"
    con = make_con(db_path.parent)

    # 第一次：pct 不一致 → ERROR
    insert_rows(con, [stock_row(code="000001.SZ", trade_date="2026-12-04",
                                close=10.0, pre_close=9.8, pct_chg=8.0)])
    first = run_audit(db_path, Context())
    save_snapshot(first, out)

    # 修掉问题
    con.execute("UPDATE stock_daily SET pct_chg=2.0408")
    con.commit()
    con.close()
    second = run_audit(db_path, Context())
    previous = load_previous(out)
    assert previous is not None
    diff = diff_reports(second.as_dict(), previous)
    assert diff["counts"]["resolved"] >= 1
    assert diff["counts"]["added"] == 0
    md = render_diff(diff)
    assert "已消失问题" in md


def test_cli_exit_code_and_no_save(db_path, capsys):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    insert_rows(con, [stock_row(close=10.0, pre_close=9.8, pct_chg=8.0)])
    con.close()
    code = main(["--db", str(db_path), "--no-save", "--json"])
    assert code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["ERROR"] >= 1


def test_cli_clean_returns_zero(db_path, capsys):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _clean(con)
    con.close()
    code = main(["--db", str(db_path), "--no-save", "--json"])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["overall_ok"] is True


def test_cli_writes_snapshot_files(db_path, tmp_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _clean(con)
    con.close()
    out = tmp_path / "reports"
    main(["--db", str(db_path), "--out", str(out), "--json"])
    jsons = list(out.glob("audit_*.json"))
    mds = [p for p in out.glob("audit_*.md") if ".diff." not in p.name]
    assert len(jsons) == 1 and len(mds) == 1
    payload = json.loads(jsons[0].read_text(encoding="utf-8"))
    assert "diff" in payload


def test_diff_baseline_note():
    diff = diff_reports({"checks": []}, None)
    assert diff["baseline"] is None
    assert "基线" in render_diff(diff)
