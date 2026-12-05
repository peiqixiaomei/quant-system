"""契约 v0.3：后端 DuckDB 同步 stock_daily.is_st。

用子进程隔离 db 模块级全局（TARGET/SOURCE 在 import 时按 env 求值）：
- 源库有 is_st -> 同步后能取到 True/False/NULL
- 源库没有 is_st（当前 canonical）-> 同步不报错，目标列保持 NULL
- 旧目标库缺 is_st 列 -> init 自动 ALTER 补列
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


def _make_source(path: Path, with_is_st: bool) -> None:
    conn = sqlite3.connect(path)
    cols = _COLUMNS + (", is_st INTEGER" if with_is_st else "")
    conn.execute(f"CREATE TABLE stock_daily ({cols}, as_of TEXT NOT NULL)")
    values = ["'600000.SH'", "'2026-12-04'", "8.0", "8.1", "7.9", "8.05", "7.8",
              "1000", "8000.0", "3.21", "1.1", "1.0", "0", "0"]
    if with_is_st:
        values.append("1")
    values.append("'2026-12-04 15:30:00'")
    conn.execute(f"INSERT INTO stock_daily VALUES ({','.join(values)})")
    conn.commit()
    conn.close()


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


def test_sync_with_is_st_column(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, with_is_st=True)
    out = _run_backend(tmp_path, source)
    assert out["health"]["backend"] == "duckdb", out["health"]
    assert out["health"]["stock_daily_rows"] == 1, out["health"]
    row = out["daily"]["rows"][0]
    assert row["is_st"] is True, row


def test_sync_without_is_st_column(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, with_is_st=False)
    out = _run_backend(tmp_path, source)
    assert out["health"]["stock_daily_rows"] == 1, out["health"]
    row = out["daily"]["rows"][0]
    assert row["is_st"] is None, row


def test_legacy_target_gets_is_st_column(tmp_path):
    duckdb = __import__("duckdb")
    target = tmp_path / "target.duckdb"
    conn = duckdb.connect(str(target))
    conn.execute(
        "CREATE TABLE stock_daily (code VARCHAR, trade_date DATE, open REAL,"
        " high REAL, low REAL, close REAL, pre_close REAL, volume BIGINT,"
        " amount REAL, pct_chg REAL, turnover REAL, adj_factor REAL,"
        " is_limit_up BOOLEAN, is_limit_down BOOLEAN, as_of TIMESTAMP NOT NULL,"
        " PRIMARY KEY (code, trade_date))"
    )
    conn.close()

    source = tmp_path / "src.db"
    _make_source(source, with_is_st=False)
    out = _run_backend(tmp_path, source)
    assert out["health"]["stock_daily_rows"] == 1, out["health"]
    assert out["daily"]["rows"][0]["is_st"] is None, out["daily"]
