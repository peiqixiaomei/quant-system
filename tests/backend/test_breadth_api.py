"""GET /market/breadth：真实涨跌家数（up/down/flat/null）与 11 档并存。

用子进程隔离 db 模块级全局（TARGET/SOURCE 在 import 时按 env 求值）。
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

# (code, pct_chg)：覆盖 >0 / <0 / =0 / NULL 四类，含 0~1 与 -1~0 的边界样本。
_ROWS = [
    ("600000.SH", "3.21"),
    ("600001.SH", "0.50"),
    ("600002.SH", "-0.50"),
    ("600003.SH", "-7.20"),
    ("600004.SH", "0"),
    ("600005.SH", "NULL"),
]


def _make_source(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE stock_daily ({_COLUMNS}, as_of TEXT NOT NULL)")
    for code, pct in _ROWS:
        conn.execute(
            "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, "2026-12-04", 8.0, 8.1, 7.9, 8.05, 7.8,
             1000, 8000.0, None if pct == "NULL" else float(pct),
             1.1, 1.0, 0, 0, "2026-12-04 15:30:00"),
        )
    conn.commit()
    conn.close()


def _run_backend(tmp_path: Path, source: Path, date: str) -> dict:
    target = tmp_path / "target.duckdb"
    code = (
        "import json\n"
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app) as c:\n"
        f"    r = c.get('/market/breadth', params={{'date': '{date}'}})\n"
        "print(json.dumps({'status': r.status_code, 'body': r.json()}))\n"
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


def test_breadth_counts(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source)
    out = _run_backend(tmp_path, source, "2026-12-04")
    assert out["status"] == 200, out
    b = out["body"]
    assert b["sample"] == 5, b  # NULL 不计入样本
    assert b["up_count"] == 2, b      # 3.21, 0.50
    assert b["down_count"] == 2, b    # -0.50, -7.20
    assert b["flat_count"] == 1, b    # 0
    assert b["null_count"] == 1, b
    assert b["up_count"] + b["down_count"] + b["flat_count"] == b["sample"]
    assert (
        b["up_count"] + b["down_count"] + b["flat_count"] + b["null_count"] == 6
    )
    # 11 档语义不变：0~1 与 -1~0 仍落在「-1~1」档。
    assert b["buckets"]["-1~1"] == 3, b["buckets"]
    assert sum(b["buckets"].values()) == b["sample"]
    assert b["sum_matches_sample"] is True


def test_breadth_no_data_404(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source)
    out = _run_backend(tmp_path, source, "2026-12-05")
    assert out["status"] == 404, out
