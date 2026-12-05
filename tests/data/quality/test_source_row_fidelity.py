"""逐行覆盖比对：完全一致 / 源多一行 ERROR / canonical 多行 INFO / 旧库缺失 skipped。"""
from __future__ import annotations

import sqlite3

from data.quality.checks import source_row_fidelity as srf
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def _make_legacy(tmp_path, rows) -> tuple[str, str]:
    """rows: [(code_bare, trade_date, close)]"""
    p = tmp_path / "legacy.db"
    c = sqlite3.connect(str(p))
    c.execute("CREATE TABLE st_stock_daily(code TEXT, trade_date TEXT, "
              "close REAL, volume REAL)")
    c.executemany("INSERT INTO st_stock_daily VALUES(?,?,?,?)",
                  [(c_, d, cl, 1000.0) for c_, d, cl in rows])
    c.commit()
    c.close()
    return str(p), "st_stock_daily"


def _ctx(tmp_path, rows):
    db, table = _make_legacy(tmp_path, rows)
    return Context(legacy_db=db, legacy_table_stock_daily=table)


def test_identical_rows_no_findings(con, tmp_path):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-03"),
        stock_row(code="000001.SZ", trade_date="2026-12-04"),
    ])
    res = srf.run(con, _ctx(tmp_path, [
        ("000001", "2026-12-03", 10.0),
        ("000001", "2026-12-04", 10.0),
    ]))
    assert res.findings == []
    assert res.metrics["source_only_rows"] == 0


def test_source_only_row_is_error(con, tmp_path):
    insert_rows(con, [
        stock_row(code="002087.SZ", trade_date="2024-06-12"),
        stock_row(code="002087.SZ", trade_date="2024-06-14"),
    ])
    res = srf.run(con, _ctx(tmp_path, [
        ("002087", "2024-06-12", 0.17),
        ("002087", "2024-06-13", 0.16),
        ("002087", "2024-06-14", 0.16),
    ]))
    f = next(f for f in res.findings if f.kind == "source_row_missing")
    assert f.severity == "ERROR"
    assert f.impact["rows"] == 1
    assert f.impact["by_date"] == {"2024-06-13": 1}
    assert f.samples[0]["code"] == "002087.SZ"
    assert f.samples[0]["trade_date"] == "2024-06-13"
    assert f.samples[0]["legacy_close"] == 0.16


def test_canonical_only_rows_is_info(con, tmp_path):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2021-01-04"),
        stock_row(code="000001.SZ", trade_date="2026-12-04"),
    ])
    res = srf.run(con, _ctx(tmp_path, [("000001", "2026-12-04", 10.0)]))
    kinds = {f.kind: f for f in res.findings}
    assert "source_row_missing" not in kinds
    f = kinds["canonical_only_rows"]
    assert f.severity == "INFO"
    assert f.impact["rows"] == 1


def test_legacy_missing_skips(con, tmp_path):
    insert_rows(con, [stock_row()])
    res = srf.run(con, Context(legacy_db=str(tmp_path / "nope.db"),
                               legacy_table_stock_daily="st_stock_daily"))
    assert res.skipped


def test_legacy_table_missing_skips(con, tmp_path):
    db, _ = _make_legacy(tmp_path, [("000001", "2026-12-04", 10.0)])
    insert_rows(con, [stock_row()])
    res = srf.run(con, Context(legacy_db=db,
                               legacy_table_stock_daily="not_a_table"))
    assert res.skipped


def test_only_covered_codes_compared(con, tmp_path):
    """旧库里 canonical 未覆盖的 code 不参与比较，避免覆盖差异假阳性。"""
    insert_rows(con, [stock_row(code="000001.SZ", trade_date="2026-12-04")])
    res = srf.run(con, _ctx(tmp_path, [
        ("000001", "2026-12-04", 10.0),
        ("600000", "2026-12-04", 9.0),   # canonical 未覆盖
    ]))
    assert res.metrics["source_only_rows"] == 0
    assert res.metrics["codes_compared"] == 1
