"""GET /batch/runs 与 POST /batch/run（契约 v0.9）。"""
from __future__ import annotations

import sqlite3

import pytest

from app import batch_api


@pytest.fixture()
def batch_dbs(tmp_path, monkeypatch):
    from tests.jobs.conftest import _make_source

    source = tmp_path / "src.db"
    _make_source(source)
    business = tmp_path / "paper.db"
    alerts = tmp_path / "alerts.sqlite"
    reports = tmp_path / "reports.sqlite"
    monkeypatch.setenv("QUANT_SOURCE_DB", str(source))
    monkeypatch.setenv("QUANT_BUSINESS_DB", str(business))
    monkeypatch.setenv("QUANT_ALERTS_DB", str(alerts))
    monkeypatch.setenv("QUANT_REPORTS_DB", str(reports))
    return {"source": source, "business": business, "alerts": alerts,
            "reports": reports}


def test_batch_runs_empty_when_missing(client, batch_dbs):
    r = client.get("/batch/runs")
    assert r.status_code == 200, r.text
    assert r.json() == {"count": 0, "runs": []}
    assert not batch_dbs["business"].exists()


def test_batch_run_trigger_is_idempotent(client, batch_dbs):
    r = client.post("/batch/run", json={"trade_date": "2024-01-04"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert [s["status"] for s in r.json()["steps"]] == ["success"] * 3

    conn = sqlite3.connect(batch_dbs["business"])
    try:
        rows = conn.execute("SELECT kind, status, attempt FROM batch_run").fetchall()
    finally:
        conn.close()
    assert sorted(rows) == [("alert", "success", 1), ("report", "success", 1),
                            ("signal", "success", 1)]

    r2 = client.get("/batch/runs", params={"trade_date": "2024-01-04"})
    data = r2.json()
    assert data["count"] == 3
    kinds = [x["kind"] for x in data["runs"]]
    assert kinds == ["signal", "alert", "report"]
    item = data["runs"][0]
    assert set(item) == {
        "run_id", "kind", "trade_date", "status", "started_at", "finished_at",
        "error", "attempt", "forced", "skip_count", "detail", "updated_at",
    }

    r3 = client.post("/batch/run", json={"trade_date": "2024-01-04"})
    assert [s["status"] for s in r3.json()["steps"]] == ["skipped"] * 3


def test_batch_run_validates_input(client, batch_dbs):
    assert client.post("/batch/run", json={"trade_date": "bad"}).status_code == 422
    assert client.get("/batch/runs", params={"trade_date": "bad"}).status_code == 422
    assert client.get("/batch/runs", params={"kind": "bogus"}).status_code == 422


def test_batch_run_missing_canonical_is_503(client, batch_dbs, monkeypatch):
    monkeypatch.setenv("QUANT_SOURCE_DB", str(batch_dbs["source"].with_name("nope.db")))
    r = client.post("/batch/run", json={"trade_date": "2024-01-04"})
    assert r.status_code == 503
    assert batch_api is not None
