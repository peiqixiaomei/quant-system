"""canonical 组装/校验离线测试：临时小库验证幂等、不误改 stock_daily、主键冲突跳过。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from data.canonical import assemble as A
from data.canonical import verify as V

MASTER = list(A.DERIVED_TABLES)


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(A.contract_ddl(A.DEFAULT_TABLES + ["stock_daily"] + MASTER))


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
                ("ths-gn-1", "算力", "2026-12-03", 1.2,
                 None, None, None, None, "2026-12-03 15:30:00"),
                # 一级行业，供 stock_industry.sector_code 外键校验
                ("ths-hy-881101", "种植业", "2026-12-03", 0.8,
                 None, None, None, None, "2026-12-03 15:30:00"),
                ("ths-hy-881102", "养殖业", "2026-12-03", 1.1,
                 None, None, None, None, "2026-12-03 15:30:00"),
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


def _make_master(path: Path) -> None:
    """旧库主数据（裸码 + market/symbol；行业 node 用 ths-hy-*）。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            """
            CREATE TABLE st_stock_universe (
                code TEXT, symbol TEXT, name TEXT, market TEXT, board TEXT,
                is_st INTEGER, first_seen_at TEXT, last_seen_at TEXT);
            CREATE TABLE st_sector_member (
                id INTEGER PRIMARY KEY, node TEXT, code TEXT, name TEXT,
                rank INTEGER, complete INTEGER, fetched_at TEXT);
            CREATE TABLE st_sector_daily (
                id INTEGER PRIMARY KEY, node TEXT, trade_date TEXT, name TEXT,
                kind TEXT, change_pct REAL, main_net REAL, turnover_rate REAL,
                created_at TEXT);
            """
        )
        conn.executemany(
            "INSERT INTO st_stock_universe VALUES (?,?,?,?,?,?,?,?)",
            [
                ("600000", "sh600000", "浦发银行", "sh", "main", 0, None, None),
                ("000001", "sz000001", "平安银行", "sz", "main", 1, None, None),
                ("300750", "sz300750", "宁德时代", "sz", "chinext", 0, None, None),
                # is_st 存成文本 'true'，应归一为 1
                ("688981", "sh688981", "中芯国际", "sh", "star", "true", None, None),
                # market 缺失，按 symbol 前缀推导
                ("002415", "sz002415", "海康威视", "", "main", 0, None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO st_sector_daily VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (1, "ths-hy-881101", "2026-12-04", "种植业", "hy", 1.0, None, None, None),
                (2, "ths-hy-881102", "2026-12-04", "养殖业", "hy", 2.0, None, None, None),
                # gn 概念不应被当作行业
                (3, "ths-gn-885311", "2026-12-04", "算力", "gn", 3.0, None, None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO st_sector_member VALUES (?,?,?,?,?,?,?)",
            [
                (1, "ths-hy-881101", "600000", "浦发银行", 1, 1, None),
                (2, "ths-hy-881101", "000001", "平安银行", 2, 1, None),
                (3, "ths-hy-881102", "300750", "宁德时代", 1, 1, None),
                (4, "ths-hy-881102", "002415", "海康威视", 2, 1, None),
                # 概念板块成员不应进入一级行业映射
                (5, "ths-gn-885311", "688981", "中芯国际", 1, 1, None),
            ],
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


@pytest.fixture()
def master(tmp_path: Path) -> Path:
    path = tmp_path / "master.db"
    _make_master(path)
    return path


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
    assert first["sector_daily"] == 3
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


def test_verify_passes(dbs, master):
    src, tgt = dbs
    _run(tgt, src)
    A.run(tgt, master, list(MASTER), dry_run=False, wait_seconds=0, force=True,
          as_of="2026-12-04 20:00:00")
    res = V.verify(tgt, src, ["2026-12-03"])
    assert res["ok"], [c for c in res["checks"] if not c["ok"]]
    assert res["tables"]["limit_up_pool"]["rows"] == 3
    assert res["tables"]["lhb_seat"]["duplicate_rows"] == 0
    assert res["breadth"][0]["sum_equals_sample"]


def _master_rows(tgt: Path) -> dict:
    conn = sqlite3.connect(str(tgt))
    try:
        meta = dict(conn.execute("SELECT code, is_st FROM stock_meta").fetchall())
        ind = dict(conn.execute(
            "SELECT code, sector_code FROM stock_industry").fetchall())
        boards = dict(conn.execute("SELECT code, board FROM stock_meta").fetchall())
        return {"meta": meta, "ind": ind, "boards": boards}
    finally:
        conn.close()


def test_master_suffix_mapping(dbs, master):
    _, tgt = dbs
    A.run(tgt, master, list(MASTER), dry_run=False, wait_seconds=0, force=True,
          as_of="2026-12-04 20:00:00")
    got = _master_rows(tgt)
    assert set(got["meta"]) == {
        "600000.SH", "000001.SZ", "300750.SZ", "688981.SH", "002415.SZ"}
    # market 为空时按 symbol 前缀推 sz
    assert "002415.SZ" in got["meta"]
    assert got["boards"]["688981.SH"] == "star"


def test_master_is_st_boolean(dbs, master):
    _, tgt = dbs
    A.run(tgt, master, list(MASTER), dry_run=False, wait_seconds=0, force=True,
          as_of="2026-12-04 20:00:00")
    got = _master_rows(tgt)
    assert got["meta"]["000001.SZ"] == 1      # 整数 1
    assert got["meta"]["688981.SH"] == 1      # 文本 'true' 归一为 1
    assert got["meta"]["600000.SH"] == 0
    assert set(got["meta"].values()) <= {0, 1}


def test_master_industry_hy_only(dbs, master):
    _, tgt = dbs
    A.run(tgt, master, list(MASTER), dry_run=False, wait_seconds=0, force=True,
          as_of="2026-12-04 20:00:00")
    got = _master_rows(tgt)
    assert got["ind"] == {
        "600000.SH": "ths-hy-881101",
        "000001.SZ": "ths-hy-881101",
        "300750.SZ": "ths-hy-881102",
        "002415.SZ": "ths-hy-881102",
    }
    assert "688981.SH" not in got["ind"]  # gn 概念成员不入一级行业


def test_master_idempotent(dbs, master):
    _, tgt = dbs
    args = {"dry_run": False, "wait_seconds": 0, "force": True,
            "as_of": "2026-12-04 20:00:00"}
    A.run(tgt, master, list(MASTER), **args)
    first = _master_rows(tgt)
    res = A.run(tgt, master, list(MASTER), **args)
    assert _master_rows(tgt) == first
    assert all(r.written == 0 for r in res)


def test_master_verify_reports_is_st_and_orphans(dbs, master):
    src, tgt = dbs
    _run(tgt, src)
    A.run(tgt, master, list(MASTER), dry_run=False, wait_seconds=0, force=True,
          as_of="2026-12-04 20:00:00")
    res = V.verify(tgt, src, ["2026-12-03"])
    assert res["tables"]["stock_meta"]["rows"] == 5
    assert res["tables"]["stock_industry"]["rows"] == 4
    assert res["is_st"] == {"0": 3, "1": 2}
    # 两个 hy 行业都在 sector_daily 里 → 无孤儿
    assert res["industry_orphans"] == 0
    assert next(c for c in res["checks"]
                if c["name"] == "stock_industry_sector_fk")["ok"]
    # 手工塞一个不存在的行业 → 孤儿计数与检查项同步失败
    conn = sqlite3.connect(str(tgt))
    try:
        conn.execute("INSERT INTO stock_industry VALUES "
                     "('601000.SH','ths-hy-999999','幽灵行业','2026-12-04 20:00:00')")
        conn.commit()
    finally:
        conn.close()
    res2 = V.verify(tgt, src, ["2026-12-03"])
    assert res2["industry_orphans"] == 1
    assert not next(c for c in res2["checks"]
                    if c["name"] == "stock_industry_sector_fk")["ok"]
