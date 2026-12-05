"""canonical 组装/校验离线测试：临时小库验证幂等、不误改 stock_daily、主键冲突跳过。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from data.canonical import assemble as A
from data.canonical import verify as V


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(A.contract_ddl(A.DEFAULT_TABLES + ["stock_daily"]))


def _make_source(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        _schema(conn)
        conn.executemany(
            "INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
            [
                ("000001.SZ", "2026-12-03", "up", 2, "09:30", "14:00", "2026-12-03 15:30:00"),
                ("000002.SZ", "2026-12-03", "up", 1, "09:31", "14:01", "2026-12-03 15:30:00"),
                ("000003.SZ", "2026-12-04", "break", None, None, None, "2026-12-04 15:30:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO fund_flow VALUES (?,?,?,?,?,?,?,?)",
            [
                ("000001.SZ", "2026-12-03", 1.0e7, None, None, None, None, "2026-12-03 15:30:00"),
                ("000002.SZ", "2026-12-03", -5.0e6, None, None, None, None, "2026-12-03 15:30:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO sector_daily VALUES (?,?,?,?,?,?,?,?,?)",
            [
                ("ths-gn-1", "算力", "2026-12-03", 1.2, None, None, None, None, "2026-12-03 15:30:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO lhb_seat VALUES (?,?,?,?,?,?,?)",
            [
                ("000010.SZ", "2026-12-03", "席位A", "buy", 100.0, 0.0, "2026-12-03 15:30:00"),
                ("000010.SZ", "2026-12-03", "席位B", "sell", 0.0, 50.0, "2026-12-03 15:30:00"),
                ("000010.SZ", "2026-12-03", "席位C", "buy", 10.0, 0.0, "2026-12-03 15:30:00"),
            ],
        )
        # 源库也有 stock_daily：组装默认不得把它搬进目标库
        conn.execute(
            "INSERT INTO stock_daily (code, trade_date, close, pct_chg, as_of) "
            "VALUES ('000009.SZ','2026-12-03', 9.99, 2.0, '2026-12-03 15:30:00')"
        )
        conn.commit()
    finally:
        conn.close()


def _make_target(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        _schema(conn)
        # Baostock 前复权日线：组装必须原样保留
        conn.execute(
            "INSERT INTO stock_daily (code, trade_date, close, pct_chg, as_of) "
            "VALUES ('000001.SZ','2026-12-03', 12.34, 1.5, '2026-12-03 08:00:00')"
        )
        # 目标库已有一条同主键但值不同的 limit_up_pool：OR IGNORE 应保留目标值
        conn.execute(
            "INSERT INTO limit_up_pool VALUES "
            "('000001.SZ','2026-12-03','up',9,'00:00','00:00','2026-12-03 09:00:00')"
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def dbs(tmp_path: Path):
    src = tmp_path / "src.db"
    tgt = tmp_path / "tgt.db"
    _make_source(src)
    _make_target(tgt)
    return src, tgt


def _run(tgt: Path, src: Path, **kw):
    return A.run(tgt, src, list(A.DEFAULT_TABLES), dry_run=False,
                 wait_seconds=0, force=True, **kw)


def _counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(path))
    try:
        return {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in A.DEFAULT_TABLES + ["stock_daily"]
        }
    finally:
        conn.close()


def test_assemble_idempotent(dbs):
    src, tgt = dbs
    _run(tgt, src)
    first = _counts(tgt)
    _run(tgt, src)
    second = _counts(tgt)
    assert first == second
    assert first["limit_up_pool"] == 3
    assert first["fund_flow"] == 2
    assert first["sector_daily"] == 1
    assert first["lhb_seat"] == 3


def test_stock_daily_untouched(dbs):
    src, tgt = dbs
    _run(tgt, src)
    conn = sqlite3.connect(str(tgt))
    try:
        rows = conn.execute(
            "SELECT code, close FROM stock_daily ORDER BY code").fetchall()
    finally:
        conn.close()
    assert rows == [("000001.SZ", 12.34)]  # 源库的 000009.SZ 未搬入，目标行未改


def test_pk_conflict_skipped(dbs):
    src, tgt = dbs
    res = _run(tgt, src)
    lup = next(r for r in res if r.table == "limit_up_pool")
    assert lup.skipped == 1
    assert lup.written == 2
    conn = sqlite3.connect(str(tgt))
    try:
        board = conn.execute(
            "SELECT board_count FROM limit_up_pool "
            "WHERE code='000001.SZ' AND trade_date='2026-12-03'").fetchone()[0]
    finally:
        conn.close()
    assert board == 9  # 目标原值保留，源值未覆盖


def test_lhb_replaced_by_key(dbs):
    src, tgt = dbs
    _run(tgt, src)
    # 目标库手工加一条同键旧席位，二次组装后应被整块替换掉
    conn = sqlite3.connect(str(tgt))
    try:
        conn.execute(
            "INSERT INTO lhb_seat VALUES "
            "('000010.SZ','2026-12-03','陈旧席位','buy',1.0,0.0,'2026-12-03 09:00:00')")
        conn.commit()
    finally:
        conn.close()
    _run(tgt, src)
    conn = sqlite3.connect(str(tgt))
    try:
        seats = {r[0] for r in conn.execute(
            "SELECT seat_name FROM lhb_seat WHERE code='000010.SZ'")}
        n = conn.execute("SELECT COUNT(*) FROM lhb_seat").fetchone()[0]
    finally:
        conn.close()
    assert seats == {"席位A", "席位B", "席位C"}
    assert n == 3


def test_include_stock_daily_fills_gaps_only(dbs):
    src, tgt = dbs
    A.run(tgt, src, list(A.DEFAULT_TABLES) + ["stock_daily"],
          dry_run=False, wait_seconds=0, force=True)
    conn = sqlite3.connect(str(tgt))
    try:
        rows = dict(conn.execute("SELECT code, close FROM stock_daily").fetchall())
    finally:
        conn.close()
    assert rows == {"000001.SZ": 12.34, "000009.SZ": 9.99}


def test_dry_run_writes_nothing(dbs):
    src, tgt = dbs
    before = _counts(tgt)
    res = A.run(tgt, src, list(A.DEFAULT_TABLES), dry_run=True,
                wait_seconds=0, force=True)
    assert _counts(tgt) == before
    assert all(r.written >= 0 for r in res)


def test_verify_passes(dbs):
    src, tgt = dbs
    _run(tgt, src)
    res = V.verify(tgt, src, ["2026-12-03"])
    assert res["ok"], [c for c in res["checks"] if not c["ok"]]
    assert res["tables"]["limit_up_pool"]["rows"] == 3
    assert res["tables"]["lhb_seat"]["duplicate_rows"] == 0
    assert res["breadth"][0]["sum_equals_sample"]
