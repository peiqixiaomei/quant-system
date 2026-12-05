"""种子行隔离：种子只做源库不可用时的兜底，绝不盖住真实行情。

子进程隔离 db 模块级全局（TARGET/SOURCE 在 import 时按 env 求值）。
覆盖：
- 源库有同 (code, trade_date) -> 同步前清种子，同步后取到真实 close
- 种子行 source='seed'，同步行 source='db'
- 源库可用（即使表为空）不 seed；源库不可用才 seed
- 同步失败不留半脏状态（种子已删且不回填假数据）
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_COLUMNS = (
    "code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,"
    " pre_close REAL, volume INTEGER, amount REAL, pct_chg REAL, turnover REAL,"
    " adj_factor REAL, is_limit_up INTEGER, is_limit_down INTEGER"
)


def _make_source(path: Path, rows: list[tuple] | None = None, columns: str = _COLUMNS) -> None:
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE stock_daily ({columns}, as_of TEXT NOT NULL)")
    for r in rows or []:
        conn.execute(
            f"INSERT INTO stock_daily VALUES ({','.join('?' * len(r))})", r
        )
    conn.commit()
    conn.close()


def _real_row(close: float) -> tuple:
    return ("600000.SH", "2026-12-04", 10.40, 10.44, 10.35, close, 10.15,
            78101866, 804847062.61, 0.06, 0.58, 1.0, 0, 0, "2026-12-04 15:30:00")


def _run_backend(tmp_path: Path, source: Path) -> dict:
    target = tmp_path / "target.duckdb"
    code = (
        "import json\n"
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app) as c:\n"
        "    h = c.get('/health').json()\n"
        "    d = c.get('/market/daily', params={'code': '600000.SH'}).json()\n"
        "print(json.dumps({'health': h, 'daily': d}))\n"
    )
    env = dict(os.environ)
    env["QUANT_DB"] = str(target)
    env["QUANT_SOURCE_DB"] = str(source)
    env["QUANT_BUSINESS_DB"] = str(tmp_path / "business.db")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert out.returncode == 0, f"STDOUT:\n{out.stdout}\nSTDERR:\n{out.stderr}"
    return json.loads(out.stdout.strip().splitlines()[-1])


def _source_counts(target: Path) -> dict[str, int]:
    duckdb = __import__("duckdb")
    conn = duckdb.connect(str(target), read_only=True)
    try:
        rows = conn.execute(
            "SELECT source, COUNT(*) FROM stock_daily GROUP BY source"
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: int(r[1]) for r in rows}


def test_sync_overwrites_seed_row(tmp_path):
    """先无源库跑一次（落种子），再有源库跑一次：真实 close 必须覆盖种子。"""
    missing = tmp_path / "missing.db"
    first = _run_backend(tmp_path, missing)
    assert first["health"]["source"] == "seed", first["health"]
    assert first["health"]["seed_rows"] == 8, first["health"]
    # DuckDB REAL 是 float32，8.05 会有微小误差
    assert round(first["daily"]["rows"][0]["close"], 2) == 8.05, first["daily"]

    source = tmp_path / "src.db"
    _make_source(source, [_real_row(10.41)])
    second = _run_backend(tmp_path, source)

    assert second["health"]["seed_rows"] == 0, second["health"]
    assert second["health"]["source"] == "db", second["health"]
    assert round(second["daily"]["rows"][0]["close"], 2) == 10.41, second["daily"]
    assert _source_counts(tmp_path / "target.duckdb") == {"db": 1}


def test_seed_rows_marked_seed_and_sync_rows_marked_db(tmp_path):
    missing = tmp_path / "missing.db"
    _run_backend(tmp_path, missing)
    assert _source_counts(tmp_path / "target.duckdb") == {"seed": 8}

    source = tmp_path / "src.db"
    _make_source(source, [_real_row(10.41)])
    _run_backend(tmp_path, source)
    counts = _source_counts(tmp_path / "target.duckdb")
    assert counts.get("seed", 0) == 0, counts
    assert counts.get("db", 0) == 1, counts


def test_no_seed_when_source_available_but_empty(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, [])
    out = _run_backend(tmp_path, source)
    assert out["health"]["stock_daily_rows"] == 0, out["health"]
    assert out["health"]["seed_rows"] == 0, out["health"]
    assert out["health"]["source"] == "db", out["health"]


def test_seed_only_when_source_unavailable(tmp_path):
    out = _run_backend(tmp_path, tmp_path / "missing.db")
    assert out["health"]["stock_daily_rows"] == 8, out["health"]
    assert out["health"]["seed_rows"] == 8, out["health"]
    assert out["health"]["source"] == "seed", out["health"]


def _make_legacy_target(path: Path, rows: list[tuple]) -> None:
    """造一个没有 source 列的老 DuckDB 目标库（补列前就存在的库）。"""
    duckdb = __import__("duckdb")
    conn = duckdb.connect(str(path))
    conn.execute(
        "CREATE TABLE stock_daily (code VARCHAR, trade_date DATE, open FLOAT,"
        " high FLOAT, low FLOAT, close FLOAT, pre_close FLOAT, volume BIGINT,"
        " amount FLOAT, pct_chg FLOAT, turnover FLOAT, adj_factor FLOAT,"
        " is_limit_up BOOLEAN, is_limit_down BOOLEAN, as_of TIMESTAMP NOT NULL,"
        " is_st BOOLEAN, PRIMARY KEY (code, trade_date))"
    )
    conn.execute("CREATE INDEX idx_stock_daily_date ON stock_daily(trade_date)")
    for r in rows:
        conn.execute(
            "INSERT INTO stock_daily VALUES (?,CAST(? AS DATE),CAST(? AS FLOAT),"
            "CAST(? AS FLOAT),CAST(? AS FLOAT),CAST(? AS FLOAT),CAST(? AS FLOAT),"
            "CAST(? AS BIGINT),CAST(? AS FLOAT),CAST(? AS FLOAT),CAST(? AS FLOAT),"
            "CAST(? AS FLOAT),CAST(? AS BOOLEAN),CAST(? AS BOOLEAN),"
            "CAST(? AS TIMESTAMP),NULL)",
            r,
        )
    conn.close()


def _seed_rows() -> list[tuple]:
    """导入后端 SEED_ROWS 的纯数据副本（子进程外直接读模块常量）。"""
    sys.path.insert(0, str(ROOT / "backend"))
    from app import db as _db

    return list(_db.SEED_ROWS)


def test_legacy_target_seed_rows_removed_on_migration(tmp_path):
    """老库（无 source 列）补列后，8 条种子行必须按元组删掉，真实行同步进来。"""
    target = tmp_path / "target.duckdb"
    _make_legacy_target(target, _seed_rows())

    source = tmp_path / "src.db"
    _make_source(source, [_real_row(10.41)])
    out = _run_backend(tmp_path, source)

    assert out["health"]["seed_rows"] == 0, out["health"]
    assert out["health"]["source"] == "db", out["health"]
    assert round(out["daily"]["rows"][0]["close"], 2) == 10.41, out["daily"]
    # 4 只虚构代码不该被同步回来，真实 600000.SH 应只剩一行
    assert _source_counts(target) == {"db": 1}, _source_counts(target)
    duckdb = __import__("duckdb")
    conn = duckdb.connect(str(target), read_only=True)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM stock_daily WHERE code='600001.SH'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_legacy_target_real_rows_survive_migration(tmp_path):
    """老库只有真实行时，精确删除不得误伤任何一条。"""
    target = tmp_path / "target.duckdb"
    real = [
        ("600519.SH", "2026-12-04", 1700.0, 1710.0, 1690.0, 1705.0, 1695.0,
         12345, 21000000.0, 0.6, 0.3, 1.0, 0, 0, "2026-12-04 15:30:00"),
        ("601318.SH", "2026-12-04", 45.0, 46.0, 44.5, 45.5, 44.8,
         67890, 3100000.0, 1.6, 0.9, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ]
    _make_legacy_target(target, real)

    # 源库不可用，避免同步改写；迁移只应补列 + 精确删除种子元组（无匹配）
    out = _run_backend(tmp_path, tmp_path / "missing.db")

    assert out["health"]["stock_daily_rows"] == 2, out["health"]
    assert out["health"]["seed_rows"] == 0, out["health"]
    duckdb = __import__("duckdb")
    conn = duckdb.connect(str(target), read_only=True)
    try:
        codes = {r[0] for r in conn.execute("SELECT code FROM stock_daily").fetchall()}
        closes = {r[0] for r in conn.execute("SELECT close FROM stock_daily").fetchall()}
    finally:
        conn.close()
    assert codes == {"600519.SH", "601318.SH"}, codes
    assert any(round(float(c), 1) == 1705.0 for c in closes), closes


def test_sync_failure_leaves_no_seed_rows(tmp_path):
    """attach 成功但 stock_daily 同步失败：种子已删，且不得重新灌假数据。"""
    missing = tmp_path / "missing.db"
    _run_backend(tmp_path, missing)
    assert _source_counts(tmp_path / "target.duckdb") == {"seed": 8}

    # 缺 turnover 列 -> stock_daily 同步 SQL 报错；源库本身可读。
    source = tmp_path / "src.db"
    _make_source(
        source,
        [_real_row(10.41)[:10] + _real_row(10.41)[11:]],
        columns=_COLUMNS.replace(" turnover REAL,", ""),
    )
    out = _run_backend(tmp_path, source)

    assert out["health"]["stock_daily_rows"] == 0, out["health"]
    assert out["health"]["seed_rows"] == 0, out["health"]
    assert out["health"]["source"] == "db", out["health"]
    assert _source_counts(tmp_path / "target.duckdb") == {}
