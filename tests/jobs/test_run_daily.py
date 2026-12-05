"""run_daily：串行、幂等、失败重试、退出码与 --dry-run。"""
from __future__ import annotations

import json

import pytest

from backend.jobs import run_daily
from backend.jobs import steps as step_mod
from backend.jobs.store import BatchStore

from .conftest import batch_rows, table_count


def _ctx(env_dirs, force: bool = False) -> step_mod.StepContext:
    return step_mod.StepContext(
        trade_date=env_dirs["trade_date"],
        canonical_db=env_dirs["source"],
        alerts_db=env_dirs["alerts"],
        reports_db=env_dirs["reports"],
        aux_db=None,
        force=force,
    )


def test_idempotent_same_date_twice_single_success_and_rows_unchanged(env_dirs):
    date = env_dirs["trade_date"]
    first = run_daily.run_batch(date, ctx=_ctx(env_dirs))
    assert [o.status for o in first] == ["success", "success", "success"], first
    alerts_1 = table_count(env_dirs["alerts"], "alert", "trade_date=?", (date,))
    reports_1 = table_count(env_dirs["reports"], "report", "trade_date=?", (date,))
    assert alerts_1 > 0
    assert reports_1 == 1

    second = run_daily.run_batch(date, ctx=_ctx(env_dirs))
    assert [o.status for o in second] == ["skipped", "skipped", "skipped"], second

    rows = batch_rows(env_dirs["business"], date)
    assert set(rows) == {"signal", "alert", "report"}
    assert {r["status"] for r in rows.values()} == {"success"}
    assert len(rows) == 3
    assert {r["attempt"] for r in rows.values()} == {1}
    assert table_count(env_dirs["alerts"], "alert", "trade_date=?", (date,)) == alerts_1
    assert table_count(env_dirs["reports"], "report", "trade_date=?", (date,)) == reports_1


def test_existing_alerts_are_skipped_without_duplicate_rows(env_dirs):
    date = env_dirs["trade_date"]
    ctx = _ctx(env_dirs)
    step_mod.step_alert(ctx)
    before = table_count(env_dirs["alerts"], "alert", "trade_date=?", (date,))
    detail = step_mod.step_alert(ctx)
    assert detail["skipped"] is True
    assert table_count(env_dirs["alerts"], "alert", "trade_date=?", (date,)) == before


def test_report_reuses_batch_signal_runs(env_dirs, monkeypatch):
    """报告步复用同一次批量算出的信号，不重复计算。"""
    from alerts import reports

    calls: list[bool] = []
    real = reports.load_signal_runs

    def spy(*args, **kwargs):
        calls.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(reports, "load_signal_runs", spy)
    outcomes = run_daily.run_batch(env_dirs["trade_date"], ctx=_ctx(env_dirs))
    assert [o.status for o in outcomes] == ["success", "success", "success"]
    assert calls == []
    assert outcomes[2].detail["signals_reused"] is True


def test_failed_step_records_attempt_and_retry_only_reruns_failed(env_dirs):
    date = env_dirs["trade_date"]

    def boom(_ctx):
        raise RuntimeError("alerts db unwritable")

    broken = (("signal", step_mod.step_signal), ("alert", boom))
    first = run_daily.run_batch(date, ctx=_ctx(env_dirs), steps=broken)
    assert [o.status for o in first] == ["success", "failed"], first
    rows = batch_rows(env_dirs["business"], date)
    assert rows["signal"]["status"] == "success"
    assert rows["signal"]["attempt"] == 1
    assert rows["alert"]["status"] == "failed"
    assert rows["alert"]["attempt"] == 1
    assert rows["alert"]["error"] and "alerts db unwritable" in rows["alert"]["error"]
    assert "report" not in rows

    second = run_daily.run_batch(date, ctx=_ctx(env_dirs))
    assert [o.status for o in second] == ["skipped", "success", "success"], second
    rows = batch_rows(env_dirs["business"], date)
    assert rows["signal"]["attempt"] == 1
    assert rows["alert"]["attempt"] == 2
    assert rows["alert"]["status"] == "success"
    assert rows["alert"]["error"] is None


def test_force_reruns_and_marks_forced(env_dirs):
    date = env_dirs["trade_date"]
    run_daily.run_batch(date, ctx=_ctx(env_dirs))
    forced = run_daily.run_batch(date, ctx=_ctx(env_dirs, force=True), force=True)
    assert [o.status for o in forced] == ["success", "success", "success"]
    rows = batch_rows(env_dirs["business"], date)
    assert {r["attempt"] for r in rows.values()} == {2}
    assert all(r["forced"] for r in rows.values())
    assert table_count(env_dirs["reports"], "report", "trade_date=?", (date,)) == 1


def test_dry_run_does_not_write(env_dirs, capsys):
    date = env_dirs["trade_date"]
    code = run_daily.main(["--trade-date", date, "--dry-run"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert [s["kind"] for s in payload["steps"]] == ["signal", "alert", "report"]
    assert all(s["action"] == "run" for s in payload["steps"])
    assert not env_dirs["business"].exists()
    assert not env_dirs["alerts"].exists()
    assert not env_dirs["reports"].exists()


def test_cli_exit_codes(env_dirs):
    date = env_dirs["trade_date"]
    assert run_daily.main(["--trade-date", date]) == 0
    assert run_daily.main(["--trade-date", date]) == 0  # all skipped is success
    assert run_daily.main([]) == 2
    with pytest.raises(SystemExit) as exc:
        run_daily.main(["--trade-date", "not-a-date"])
    assert exc.value.code == 2


def test_cli_failure_exit_code(env_dirs, monkeypatch):
    date = env_dirs["trade_date"]

    def boom(_ctx):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(
        run_daily.step_mod, "DEFAULT_STEPS",
        (("signal", step_mod.step_signal), ("alert", boom)),
    )
    assert run_daily.main(["--trade-date", date]) == 1
    assert BatchStore().get(date, "alert")["status"] == "failed"
