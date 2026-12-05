"""is_st 逐日列 / 退市股票缺失（幸存者偏差）。"""
from __future__ import annotations

import sqlite3

from data.quality.checks import delisted, is_st
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


# ------------------------------------------------------------------ is_st
def test_is_st_compliant(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-03", is_st=0),
        stock_row(code="000001.SZ", trade_date="2026-12-04", is_st=1),
    ])
    res = is_st.run(con, Context())
    assert res.findings == []
    assert res.metrics["fill_rate"] == 1.0


def test_is_st_all_null_downgraded_info(con):
    insert_rows(con, [stock_row(code="000001.SZ", is_st=None)])
    res = is_st.run(con, Context(partial=True))
    f = next(f for f in res.findings if f.kind == "is_st_all_null_codes")
    assert f.severity == "INFO"
    assert f.impact["codes"] == 1


def test_is_st_all_null_warn_when_not_partial(con):
    insert_rows(con, [stock_row(code="000001.SZ", is_st=None)])
    res = is_st.run(con, Context(partial=False))
    f = next(f for f in res.findings if f.kind == "is_st_all_null_codes")
    assert f.severity == "WARN"


def test_is_st_partial_coverage_flagged(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-03", is_st=0),
        stock_row(code="000001.SZ", trade_date="2026-12-04", is_st=None),
    ])
    res = is_st.run(con, Context(partial=False))
    f = next(f for f in res.findings if f.kind == "is_st_partial_coverage")
    assert f.severity == "WARN"
    assert f.impact["codes"] == 1 and f.impact["days"] == 1


def test_is_st_bad_domain_error(con):
    insert_rows(con, [stock_row(is_st=2)])
    res = is_st.run(con, Context())
    f = next(f for f in res.findings if f.kind == "is_st_bad_domain")
    assert f.severity == "ERROR"


def test_is_st_latest_vs_meta_mismatch(con):
    insert_rows(con, [stock_row(code="000001.SZ", trade_date="2026-12-04", is_st=0)])
    con.execute(
        "INSERT INTO stock_meta(code,name,is_st,board,as_of) VALUES(?,?,?,?,?)",
        ("000001.SZ", "测试", 1, "main", "2026-12-04 16:00:00"))
    con.commit()
    res = is_st.run(con, Context())
    f = next(f for f in res.findings if f.kind == "is_st_latest_vs_meta")
    assert f.severity == "WARN"
    assert f.samples[0]["meta_is_st"] == 1


# ------------------------------------------------------------------ 退市清单
def _make_delisted_db(tmp_path, rows) -> tuple[str, str]:
    p = tmp_path / "basic.db"
    c = sqlite3.connect(str(p))
    c.execute("CREATE TABLE stock_basic(code TEXT, outDate TEXT)")
    c.executemany("INSERT INTO stock_basic VALUES (?,?)", rows)
    c.commit()
    c.close()
    return str(p), "stock_basic"


def test_delisted_all_covered_ok(con, tmp_path):
    insert_rows(con, [stock_row(code="600001.SH"), stock_row(code="000003.SZ")])
    db, table = _make_delisted_db(tmp_path, [("sh.600001", "2009-12-29"),
                                             ("sz.000003", "2002-06-14")])
    res = delisted.run(con, Context(delisted_db=db, delisted_table=table))
    assert res.findings == []
    assert res.metrics["delisted_total"] == 2
    assert res.metrics["delisted_uncovered"] == 0


def test_delisted_partially_uncovered_reports_count(con, tmp_path):
    insert_rows(con, [stock_row(code="600001.SH")])
    db, table = _make_delisted_db(tmp_path, [("sh.600001", "2009-12-29"),
                                             ("sz.000003", "2002-06-14")])
    res = delisted.run(con, Context(delisted_db=db, delisted_table=table))
    f = next(f for f in res.findings if f.kind == "delisted_uncovered")
    assert f.severity == "INFO"  # 回填未完成降级
    assert f.impact["delisted_uncovered"] == 1
    assert f.samples[0]["code"] == "000003.SZ"
    assert res.metrics["delisted_total"] == 2


def test_delisted_unavailable_emits_info_with_facts(con):
    insert_rows(con, [stock_row()])
    res = delisted.run(con, Context())
    assert len(res.findings) == 1
    f = res.findings[0]
    assert f.severity == "INFO"
    assert f.kind == "delisted_list_unavailable"
    assert "600001" in f.note and "股票池口径" in f.note
