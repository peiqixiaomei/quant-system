"""行情接口：latest-trade-date 空态/收盘判定、daily 分页向后兼容。

db 模块的 TARGET/SOURCE 在 import 时按 env 求值，用子进程隔离。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _make_source(path: Path, rows: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE stock_daily (code TEXT, trade_date TEXT, open REAL,"
        " high REAL, low REAL, close REAL, pre_close REAL, volume INTEGER,"
        " amount REAL, pct_chg REAL, turnover REAL, adj_factor REAL,"
        " is_limit_up INTEGER, is_limit_down INTEGER, as_of TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO stock_daily VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
    )
    conn.commit()
    conn.close()


def _rows() -> list[tuple]:
    return [
        ("600000.SH", "2024-01-02", 10.0, 10.2, 9.9, 10.1, 9.8,
         1000, 10000.0, 1.0, 1.0, 1.0, 0, 0, "2024-01-02 15:30:00"),
        ("600000.SH", "2024-01-03", 10.1, 10.3, 10.0, 10.2, 10.1,
         1100, 11000.0, 1.0, 1.0, 1.0, 0, 0, "2024-01-03 15:30:00"),
        ("600000.SH", "2024-01-04", 10.2, 10.4, 10.1, 10.3, 10.2,
         1200, 12000.0, 1.0, 1.0, 1.0, 0, 0, "2024-01-04 15:30:00"),
    ]


def _run(tmp_path: Path, source: Path, calls: list[tuple[str, dict]]) -> list[dict]:
    code = (
        "import json\n"
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        f"calls = {calls!r}\n"
        "out = []\n"
        "with TestClient(app) as c:\n"
        "    for path, params in calls:\n"
        "        r = c.get(path, params=params)\n"
        "        out.append({'status': r.status_code, 'body': r.json()})\n"
        "print(json.dumps(out))\n"
    )
    env = dict(os.environ)
    env["QUANT_DB"] = str(tmp_path / "target.duckdb")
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


def test_latest_trade_date_and_closed(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    d = _run(tmp_path, source, [("/market/latest-trade-date", {})])[0]["body"]
    assert d["trade_date"] == "2024-01-04"
    assert d["has_data"] is True
    assert d["is_closed"] is True
    assert d["as_of"].startswith("2024-01-04 15:30")


def test_latest_trade_date_preclose_is_not_closed(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, [
        ("600000.SH", "2024-01-04", 10.2, 10.4, 10.1, 10.3, 10.2,
         1200, 12000.0, 1.0, 1.0, 1.0, 0, 0, "2024-01-04 14:59:59"),
    ])
    d = _run(tmp_path, source, [("/market/latest-trade-date", {})])[0]["body"]
    assert d["trade_date"] == "2024-01-04"
    assert d["has_data"] is True
    assert d["is_closed"] is False


def test_latest_trade_date_empty_db(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, [])
    out = _run(tmp_path, source, [("/market/latest-trade-date", {})])[0]
    assert out["status"] == 200
    d = out["body"]
    assert d["trade_date"] is None
    assert d["has_data"] is False
    assert d["is_closed"] is False
    assert d["as_of"] is None


def test_daily_default_behavior_backward_compatible(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    out = _run(tmp_path, source, [("/market/daily", {"code": "600000.SH"})])[0]
    assert out["status"] == 200
    d = out["body"]
    assert d["count"] == 3
    assert d["total"] == 3
    assert d["limit"] is None
    assert d["offset"] == 0
    assert [x["trade_date"] for x in d["rows"]] == [
        "2024-01-02", "2024-01-03", "2024-01-04"
    ]


def test_daily_pagination_returns_total_and_stable_order(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    d = _run(tmp_path, source, [
        ("/market/daily", {"code": "600000.SH", "limit": 1, "offset": 1})
    ])[0]["body"]
    assert d["count"] == 1
    assert d["total"] == 3
    assert d["limit"] == 1
    assert d["offset"] == 1
    assert d["rows"][0]["trade_date"] == "2024-01-03"


def test_daily_offset_without_limit_uses_default_page(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    d = _run(tmp_path, source, [
        ("/market/daily", {"code": "600000.SH", "offset": 2})
    ])[0]["body"]
    assert d["limit"] == 10000
    assert d["total"] == 3
    assert [x["trade_date"] for x in d["rows"]] == ["2024-01-04"]


def test_daily_unknown_code_still_404(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    out = _run(tmp_path, source, [("/market/daily", {"code": "999999.SH"})])[0]
    assert out["status"] == 404


def test_daily_page_beyond_end_returns_empty_200(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    d = _run(tmp_path, source, [
        ("/market/daily", {"code": "600000.SH", "offset": 99})
    ])[0]["body"]
    assert d["count"] == 0
    assert d["total"] == 3
    assert d["rows"] == []


def test_latest_closes_uses_latest_not_after_date(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source, _rows())
    code = (
        "import json\n"
        "from app import db\n"
        "db.ensure_init()\n"
        "print(json.dumps(db.latest_closes(['600000.SH'], '2024-01-03')))\n"
    )
    env = dict(os.environ)
    env["QUANT_DB"] = str(tmp_path / "target.duckdb")
    env["QUANT_SOURCE_DB"] = str(source)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "backend")])
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert out.returncode == 0, out.stderr
    closes = json.loads(out.stdout.strip().splitlines()[-1])
    assert round(closes["600000.SH"], 2) == 10.2
