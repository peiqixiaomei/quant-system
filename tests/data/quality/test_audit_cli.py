"""巡检 CLI：JSON/Markdown 产物、分级、快照历史与趋势 diff。"""
from __future__ import annotations

import json

from data.quality.audit import (
    conclusion,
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
    # pre_close 必须等于上一交易日 close，否则 pre_close_chain 会报断链
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", close=10.0,
                  pre_close=9.9, adj_factor=1.0),
        stock_row(code="000001.SZ", trade_date="2026-12-02", close=10.1,
                  pre_close=10.0, adj_factor=1.0),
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
    code = main(["--db", str(db_path), "--legacy-db", "", "--no-save", "--json"])
    assert code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["ERROR"] >= 1


def test_cli_clean_returns_zero(db_path, capsys):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _clean(con)
    con.close()
    code = main(["--db", str(db_path), "--legacy-db", "", "--no-save", "--json"])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["overall_ok"] is True


def test_cli_writes_snapshot_files(db_path, tmp_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _clean(con)
    con.close()
    out = tmp_path / "reports"
    main(["--db", str(db_path), "--legacy-db", "", "--out", str(out), "--json"])
    jsons = list(out.glob("audit_*.json"))
    mds = [p for p in out.glob("audit_*.md") if ".diff." not in p.name]
    assert len(jsons) == 1 and len(mds) == 1
    payload = json.loads(jsons[0].read_text(encoding="utf-8"))
    assert "diff" in payload


def test_diff_baseline_note():
    diff = diff_reports({"checks": []}, None)
    assert diff["baseline"] is None
    assert "基线" in render_diff(diff)


# ---------------------------------------------------------------- 结论行带覆盖率
def _pool(con, codes, covered_codes):
    for code in codes:
        con.execute(
            "INSERT INTO stock_meta(code,name,is_st,board,as_of) VALUES(?,?,?,?,?)",
            (code, code, 0, None, "2026-12-04 16:00:00"))
    insert_rows(con, [stock_row(code=c) for c in covered_codes])


def _audit_with(con, db_path):
    con.commit()
    con.close()
    return run_audit(db_path, Context())


def test_conclusion_full_coverage_ok(db_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    codes = ["600000.SH", "000001.SZ"]
    _pool(con, codes, codes)
    result = _audit_with(con, db_path)
    line = conclusion(result)
    assert "可进入回测" in line
    assert "2/2" in line and "100.0%" in line
    assert "结论：" + line in render_markdown(result)


def test_conclusion_partial_coverage_mentions_numbers(db_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _pool(con, ["600000.SH", "600001.SH", "000001.SZ", "300001.SZ"],
          ["600000.SH", "000001.SZ"])
    result = _audit_with(con, db_path)
    line = conclusion(result)
    assert "无一致性 ERROR" in line
    assert "2/4" in line and "50.0%" in line
    assert "只对已覆盖样本成立" in line and "复跑" in line
    assert "可进入回测" not in line
    md = render_markdown(result)
    assert "2/4" in md and "50.0%" in md
    assert "- stock_daily 覆盖率：" in md


def test_conclusion_with_error_mentions_numbers(db_path):
    from tests.data.quality.conftest import make_con
    con = make_con(db_path.parent)
    _pool(con, ["600000.SH", "000001.SZ", "300001.SZ"], ["600000.SH"])
    con.execute(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,"
        "volume,amount,pct_chg,adj_factor,is_st,as_of) VALUES"
        "('000001.SZ','2026-12-04',10,10.5,9.9,10.0,9.8,1000,10000,8.0,1.0,0,"
        "'2026-12-04 16:00:00')")
    result = _audit_with(con, db_path)
    line = conclusion(result)
    assert "ERROR" in line and "不建议直接用于回测" in line
    # 覆盖按 stock_daily 出现的 code 计：000001.SZ 虽有脏行也算覆盖
    assert "2/3" in line and "66.7%" in line
