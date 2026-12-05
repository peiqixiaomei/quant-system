"""CLI 端到端：临时 SQLite（契约表）-> runner -> JSON 指标 + 可复现指纹。"""
import json
import sqlite3
from pathlib import Path

import pytest

from engine.runner import main
from tests.engine.conftest import make_bar

ROOT = Path(__file__).resolve().parents[2]


def _build_db(path: Path, n_days: int = 60) -> list[str]:
    schema = (ROOT / "contracts" / "db-schema.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(str(path))
    conn.executescript(schema)
    dates = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n_days)]
    dates = sorted(set(dates))
    rows = []
    for i, d in enumerate(dates):
        for k, code in enumerate(("600000.SH", "000001.SZ", "000002.SZ")):
            base = 10.0 + k
            rows.append(make_bar(code, d, base + i * 0.02, base + i * 0.02,
                                 base + (i - 1) * 0.02))
    conn.executemany(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,volume,"
        "amount,pct_chg,turnover,adj_factor,is_limit_up,is_limit_down,as_of)"
        " VALUES(:code,:trade_date,:open,:high,:low,:close,:pre_close,:volume,"
        ":amount,:pct_chg,:turnover,:adj_factor,:is_limit_up,:is_limit_down,:as_of)",
        rows,
    )
    conn.commit()
    conn.close()
    return dates


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "quant.db"
    dates = _build_db(p)
    return p, dates


def test_runner_prints_json_and_is_reproducible(db, capsys):
    p, dates = db
    args = ["--signal", "demo_rotation", "--start", dates[0], "--end", dates[-1],
            "--db", str(p), "--lookback", "3", "--rebalance-every", "5"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out.strip())
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out.strip())

    assert first["fingerprint"] == second["fingerprint"]
    assert first["metrics"] == second["metrics"]
    assert first["metrics"]["n_periods"] == len(dates)


def test_runner_writes_out_file(db, tmp_path, capsys):
    p, dates = db
    out = tmp_path / "result.json"
    args = ["--signal", "demo_rotation", "--start", dates[0], "--end", dates[-1],
            "--db", str(p), "--out", str(out), "--lookback", "3",
            "--rebalance-every", "5"]
    assert main(args) == 0
    capsys.readouterr()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "single"
    assert "fingerprint" in payload


def test_runner_missing_db_returns_2(tmp_path, capsys):
    args = ["--signal", "demo_rotation", "--start", "2024-01-01",
            "--end", "2024-02-01", "--db", str(tmp_path / "nope.db")]
    assert main(args) == 2


def test_runner_walkforward(db, capsys):
    p, dates = db
    args = ["--signal", "demo_rotation", "--start", dates[0], "--end", dates[-1],
            "--db", str(p), "--walkforward", "--train", "30", "--test", "10",
            "--step", "10", "--lookbacks", "2,3", "--rebalance-every", "5"]
    assert main(args) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["mode"] == "walkforward"
    assert len(payload["windows"]) >= 2
    assert payload["oos_metrics"]["n_periods"] == len(payload["windows"]) * 10
