"""股票池覆盖率：池全部覆盖 / 池部分覆盖 / 按交易所与板块拆分。"""
from __future__ import annotations

from data.quality.checks import pool_coverage
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def _add_meta(con, codes, board=None):
    for code in codes:
        con.execute(
            "INSERT INTO stock_meta(code,name,is_st,board,as_of) VALUES(?,?,?,?,?)",
            (code, code, 0, board, "2026-12-04 16:00:00"))
    con.commit()


def test_pool_fully_covered(con):
    codes = ["600000.SH", "000001.SZ", "300001.SZ", "688001.SH"]
    _add_meta(con, codes)
    insert_rows(con, [stock_row(code=c) for c in codes])
    res = pool_coverage.run(con, Context())
    assert res.findings == []
    assert res.metrics["pool_total"] == 4
    assert res.metrics["covered"] == 4
    assert res.metrics["coverage_rate"] == 1.0
    assert res.metrics["uncovered"] == 0


def test_pool_partially_covered_reports_numbers(con):
    pool = ["600000.SH", "600001.SH", "000001.SZ", "300001.SZ"]
    _add_meta(con, pool)
    insert_rows(con, [stock_row(code="600000.SH"), stock_row(code="000001.SZ")])
    res = pool_coverage.run(con, Context(partial=True))
    f = next(f for f in res.findings if f.kind == "pool_uncovered")
    assert f.severity == "INFO"  # 回填期间降级，但数字必须明确
    assert res.metrics["pool_total"] == 4
    assert res.metrics["covered"] == 2
    assert res.metrics["coverage_rate"] == 0.5
    assert f.impact["uncovered"] == 2
    assert "2/4" in f.message and "50.0%" in f.message
    assert len(f.samples) == 2
    assert {s["code"] for s in f.samples} == {"600001.SH", "300001.SZ"}


def test_pool_partial_warn_when_not_partial(con):
    _add_meta(con, ["600000.SH", "600001.SH"])
    insert_rows(con, [stock_row(code="600000.SH")])
    res = pool_coverage.run(con, Context(partial=False))
    f = next(f for f in res.findings if f.kind == "pool_uncovered")
    assert f.severity == "WARN"


def test_pool_breakdown_by_exchange_and_board(con):
    pool = ["600000.SH", "688001.SH", "000001.SZ", "300001.SZ"]
    _add_meta(con, pool)
    insert_rows(con, [stock_row(code="600000.SH"), stock_row(code="000001.SZ")])
    res = pool_coverage.run(con, Context())
    by_ex = res.metrics["by_exchange"]
    assert by_ex["SH"] == {"total": 2, "covered": 1, "coverage_rate": 0.5}
    assert by_ex["SZ"] == {"total": 2, "covered": 1, "coverage_rate": 0.5}
    by_board = res.metrics["by_board"]
    assert by_board["star"]["total"] == 1 and by_board["star"]["covered"] == 0
    assert by_board["chinext"]["total"] == 1 and by_board["chinext"]["covered"] == 0
    assert by_board["main"]["covered"] == 2


def test_pool_empty_skips(con):
    res = pool_coverage.run(con, Context())
    assert res.skipped and "为空" in res.skipped
