"""alerts/report_runner.py：CLI 参数解析、build/show/list 三个子命令与错误分支。"""
from __future__ import annotations

import json

import pytest

import alerts.report_runner as runner


@pytest.fixture()
def fake_store(monkeypatch):
    calls: dict[str, dict] = {}

    def _build_and_store(date, db, **kwargs):
        calls["build"] = {"date": date, "db": db, **kwargs}
        return {"markdown": f"# report {date}", "trade_date": date}

    def _get_report(date, out_db=None):
        calls["show"] = {"date": date, "out_db": out_db}
        return {
            "trade_date": date,
            "count": 2,
            "reports": [{"markdown": "first"}, {"markdown": "second"}],
        }

    def _list_reports(report_type=None, limit=None, out_db=None):
        calls["list"] = {"type": report_type, "limit": limit, "out_db": out_db}
        return {"count": 1, "reports": [{"trade_date": "2026-12-04"}]}

    monkeypatch.setattr(runner, "build_and_store", _build_and_store)
    monkeypatch.setattr(runner, "get_report", _get_report)
    monkeypatch.setattr(runner, "list_reports", _list_reports)
    return calls


def test_build_markdown_is_default(fake_store, capsys, monkeypatch):
    monkeypatch.delenv("QUANT_DB", raising=False)
    rc = runner.main(["build", "--date", "2026-12-04", "--db", "market.db"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "# report 2026-12-04"
    assert fake_store["build"] == {
        "date": "2026-12-04",
        "db": "market.db",
        "report_type": "daily_review",
        "alerts_db": None,
        "out_db": None,
        "replay_start": None,
        "include_signals": True,
        "include_replay": True,
    }


def test_build_json_honours_all_flags(fake_store, capsys):
    rc = runner.main(
        [
            "build",
            "--date", "2026-12-04",
            "--type", "research",
            "--db", "market.db",
            "--alerts-db", "alerts.sqlite",
            "--out", "reports.sqlite",
            "--replay-start", "2026-01-01",
            "--no-signals",
            "--no-replay",
            "--format", "json",
            "--indent", "4",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["trade_date"] == "2026-12-04"
    assert fake_store["build"]["report_type"] == "research"
    assert fake_store["build"]["include_signals"] is False
    assert fake_store["build"]["include_replay"] is False
    assert fake_store["build"]["replay_start"] == "2026-01-01"
    assert fake_store["build"]["alerts_db"] == "alerts.sqlite"
    assert fake_store["build"]["out_db"] == "reports.sqlite"
    assert "\n    " in out  # indent=4 生效


def test_build_requires_db_argument(fake_store, monkeypatch):
    monkeypatch.delenv("QUANT_DB", raising=False)
    with pytest.raises(SystemExit) as exc:
        runner.main(["build", "--date", "2026-12-04"])
    assert "--db" in str(exc.value)


def test_build_db_from_env(fake_store, monkeypatch):
    monkeypatch.setenv("QUANT_DB", "env-market.db")
    assert runner.main(["build", "--date", "2026-12-04"]) == 0
    assert fake_store["build"]["db"] == "env-market.db"


def test_build_rejects_unknown_type():
    with pytest.raises(SystemExit) as exc:
        runner.main(["build", "--date", "2026-12-04", "--db", "x.db", "--type", "nope"])
    assert exc.value.code == 2


def test_show_markdown_prints_each_report(fake_store, capsys):
    rc = runner.main(["show", "--date", "2026-12-04", "--out", "reports.sqlite"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.splitlines() == ["first", "second"]
    assert fake_store["show"] == {"date": "2026-12-04", "out_db": "reports.sqlite"}


def test_show_json_dumps_bundle(fake_store, capsys):
    rc = runner.main(["show", "--date", "2026-12-04", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["count"] == 2
    assert [r["markdown"] for r in payload["reports"]] == ["first", "second"]


def test_show_missing_report_returns_2(fake_store, capsys, monkeypatch):
    monkeypatch.setattr(runner, "get_report", lambda date, out_db=None: None)
    rc = runner.main(["show", "--date", "2026-12-05"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert "2026-12-05 无已落库报告" in captured.err


def test_list_forwards_filters(fake_store, capsys):
    rc = runner.main(
        ["list", "--limit", "5", "--type", "research", "--out", "reports.sqlite"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["count"] == 1
    assert fake_store["list"] == {
        "type": "research",
        "limit": 5,
        "out_db": "reports.sqlite",
    }


def test_parser_requires_subcommand():
    with pytest.raises(SystemExit) as exc:
        runner.main([])
    assert exc.value.code == 2


def test_stream_without_reconfigure_is_tolerated(fake_store, monkeypatch, capsys):
    """控制台不支持 reconfigure 时静默跳过，不影响命令执行。"""

    class _Stream:
        def write(self, _text):
            return None

        def flush(self):
            return None

    monkeypatch.setattr(runner.sys, "stdout", _Stream())
    monkeypatch.setattr(runner.sys, "stderr", _Stream())
    assert runner.main(["list"]) == 0
