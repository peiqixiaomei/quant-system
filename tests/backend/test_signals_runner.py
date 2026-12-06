"""signals/runner.py：CLI 参数解析、list/json/table 三条输出路径与错误分支。

放在 tests/backend 下是因为本轮并行任务占用了 tests/signals，避免合并冲突；
用例本身只依赖 signals.runner 的公开 CLI 行为。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

import signals.runner as runner
from signals.base import SignalError

SCHEMA = """
CREATE TABLE stock_daily (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  open REAL, high REAL, low REAL, close REAL, pre_close REAL,
  volume BIGINT, amount REAL, pct_chg REAL, turnover REAL, adj_factor REAL,
  is_limit_up BOOLEAN, is_limit_down BOOLEAN, is_st BOOLEAN,
  as_of TIMESTAMP NOT NULL,
  PRIMARY KEY (code, trade_date)
);
CREATE TABLE limit_up_pool (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  limit_type TEXT, board_count INTEGER, first_time TEXT, last_time TEXT,
  as_of TIMESTAMP NOT NULL, PRIMARY KEY (code, trade_date)
);
"""

DATES = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"]


@pytest.fixture()
def market_db(tmp_path):
    """三连板 + 断板收阴，够 longtou_shouyin 命中。"""
    path = tmp_path / "market.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    price = 10.0
    for i, d in enumerate(DATES[:-1]):
        conn.execute(
            "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("600001.SH", d, price, price * 1.1, price, price * 1.1, price,
             1000, None, 10.0, None, None, 1, 0, None, f"{d} 15:30:00"),
        )
        conn.execute(
            "INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
            ("600001.SH", d, "up", i + 1, None, None, f"{d} 15:30:00"),
        )
        price *= 1.1
    last = DATES[-1]
    conn.execute(
        "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("600001.SH", last, price, price * 0.96, price * 0.96, price * 0.96,
         price, 1000, None, -4.0, None, None, 0, 0, None, f"{last} 15:30:00"),
    )
    conn.commit()
    conn.close()
    return path


def test_list_signals_prints_registry(capsys):
    rc = runner.main(["--signal", "list"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    ids = {item["id"] for item in out}
    assert {"longtou_shouyin", "yiyang_chuansixian"} <= ids


def test_missing_date_exits(market_db):
    with pytest.raises(SystemExit) as exc:
        runner.main(["--signal", "longtou_shouyin", "--db", str(market_db)])
    assert "--date" in str(exc.value)


def test_missing_db_exits(market_db, monkeypatch):
    monkeypatch.delenv("QUANT_DB", raising=False)
    with pytest.raises(SystemExit) as exc:
        runner.main(["--signal", "longtou_shouyin", "--date", DATES[-1]])
    assert "--db" in str(exc.value)


def test_db_falls_back_to_env(market_db, monkeypatch, capsys):
    monkeypatch.setenv("QUANT_DB", str(market_db))
    rc = runner.main(["--signal", "longtou_shouyin", "--date", DATES[-1]])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["signal_id"] == "longtou_shouyin"
    assert payload["status"] == "ok"
    assert payload["count"] == 1


def test_unknown_signal_exits(market_db):
    with pytest.raises(SystemExit) as exc:
        runner.main(["--signal", "nope", "--date", DATES[-1], "--db", str(market_db)])
    assert "未知信号" in str(exc.value)


def test_bad_param_syntax_exits(market_db):
    with pytest.raises(SystemExit) as exc:
        runner.main(
            ["--signal", "longtou_shouyin", "--date", DATES[-1],
             "--db", str(market_db), "--param", "bogus"]
        )
    assert "key=value" in str(exc.value)


def test_param_overrides_reach_run(market_db, capsys):
    rc = runner.main(
        ["--signal", "longtou_shouyin", "--date", DATES[-1], "--db", str(market_db),
         "--param", "min_streak=3", "--param", "lookback=10"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["params"]["min_streak"] == 3
    assert payload["params"]["lookback"] == 10


def test_signal_error_returns_2(market_db, monkeypatch, capsys):
    class _Boom:
        def run(self, view, date, params):
            raise SignalError("boom")

    monkeypatch.setattr(runner, "get", lambda signal_id: _Boom())
    rc = runner.main(
        ["--signal", "longtou_shouyin", "--date", DATES[-1], "--db", str(market_db)]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "[signal-error] boom" in captured.err


def test_table_output_requires_result_db(market_db):
    with pytest.raises(SystemExit) as exc:
        runner.main(
            ["--signal", "longtou_shouyin", "--date", DATES[-1],
             "--db", str(market_db), "--out", "table"]
        )
    assert "--result-db" in str(exc.value)


def test_table_output_writes_and_is_idempotent(market_db, tmp_path, capsys):
    result_db = tmp_path / "result.db"
    args = [
        "--signal", "longtou_shouyin", "--date", DATES[-1],
        "--db", str(market_db), "--out", "table", "--result-db", str(result_db),
    ]
    assert runner.main(args) == 0
    first = capsys.readouterr().out
    assert "写入 1 行" in first
    assert "signal=longtou_shouyin" in first

    # 同 (signal, version, trade_date) 重跑整批替换，不重复。
    assert runner.main(args) == 0
    capsys.readouterr()

    conn = sqlite3.connect(result_db)
    try:
        rows = conn.execute(
            "SELECT signal_id, signal_version, trade_date, code, direction, status,"
            " disclaimer, params_json FROM signal_result"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    sid, version, trade_date, code, direction, status, disclaimer, params_json = rows[0]
    assert (sid, code, direction, status) == ("longtou_shouyin", "600001.SH", 1, "ok")
    assert trade_date == DATES[-1]
    assert disclaimer == "研究参考 · 不可执行 · 未回测"
    assert json.loads(params_json)["min_streak"] == 3


def test_parse_params_strips_whitespace():
    assert runner._parse_params([" a = 1 ", "b=2=3"]) == {"a": "1", "b": "2=3"}
