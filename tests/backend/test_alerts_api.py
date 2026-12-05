"""GET /alerts：契约接口，读 alerts 引擎落库的 alert 表（只读）。"""
from __future__ import annotations

import sqlite3

import pytest

from alerts.base import Alert
from alerts.engine import AlertStore, DayResult
from alerts.rules import get


@pytest.fixture()
def alerts_db(tmp_path, monkeypatch):
    path = tmp_path / "alerts.db"
    monkeypatch.setenv("QUANT_ALERTS_DB", str(path))
    result = DayResult(
        trade_date="2026-12-04",
        alerts=[
            Alert(
                rule_id="abnormal_turnover",
                rule_version="1.0.0",
                trade_date="2026-12-04",
                symbol="600000.SH",
                severity="medium",
                evidence_key="turnover_x8",
                reason="换手率 16.00%，为前 20 日均值 2.00% 的 8.0 倍",
                evidence={"turnover": 16.0, "baseline_turnover": 2.0},
            ),
            Alert(
                rule_id="limit_down_surge",
                rule_version="1.0.0",
                trade_date="2026-12-04",
                symbol="MARKET",
                severity="high",
                evidence_key="down_surge_x2",
                reason="跌停 19 家，为前 20 日均值 3.0 家的 6.3 倍",
                evidence={"limit_down_count": 19},
            ),
        ],
    )
    with AlertStore(path) as store:
        store.save_day(result, [get("abnormal_turnover"), get("limit_down_surge")])
    return path


def test_alerts_returns_rows(client, alerts_db):
    r = client.get("/alerts")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 2
    assert data["source"] == "db"
    assert data["disclaimer"] == "研究参考 · 不可执行 · 未回测"
    assert {a["rule_id"] for a in data["alerts"]} == {"abnormal_turnover", "limit_down_surge"}
    first = data["alerts"][0]
    assert {"alert_id", "trade_date", "symbol", "severity", "reason", "evidence"} <= first.keys()
    assert first["disclaimer"] == data["disclaimer"]


def test_alerts_filter_by_date_and_rule(client, alerts_db):
    r = client.get("/alerts", params={"date": "2026-12-04", "rule_id": "abnormal_turnover"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 1
    assert data["alerts"][0]["symbol"] == "600000.SH"

    r2 = client.get("/alerts", params={"date": "2026-12-03"})
    assert r2.status_code == 200
    assert r2.json()["count"] == 0


def test_alerts_missing_store_returns_empty(tmp_path, monkeypatch, client):
    monkeypatch.setenv("QUANT_ALERTS_DB", str(tmp_path / "nope.db"))
    r = client.get("/alerts")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 0
    assert data["source"] == "missing"
    assert data["alerts"] == []


def test_alerts_rejects_bad_date(client, alerts_db):
    r = client.get("/alerts", params={"date": "2026-13-40"})
    assert r.status_code == 422


def test_alerts_does_not_create_store(tmp_path, monkeypatch, client):
    path = tmp_path / "absent.db"
    monkeypatch.setenv("QUANT_ALERTS_DB", str(path))
    client.get("/alerts")
    assert not path.exists()


def test_alerts_limit(client, alerts_db):
    r = client.get("/alerts", params={"limit": 1})
    assert r.status_code == 200
    assert r.json()["count"] == 1


def test_alerts_sorted_by_date_desc(client, tmp_path, monkeypatch):
    path = tmp_path / "alerts2.db"
    monkeypatch.setenv("QUANT_ALERTS_DB", str(path))
    with AlertStore(path) as store:
        for d in ("2026-12-03", "2026-12-04"):
            store.save_day(
                DayResult(
                    trade_date=d,
                    alerts=[
                        Alert(
                            rule_id="st_designation",
                            rule_version="1.0.0",
                            trade_date=d,
                            symbol="600001.SH",
                            severity="high",
                            evidence_key="st_to",
                            reason="ST 状态切换：戴帽",
                            evidence={},
                        )
                    ],
                ),
                [get("st_designation")],
            )
    rows = client.get("/alerts").json()["alerts"]
    assert [r["trade_date"] for r in rows] == ["2026-12-04", "2026-12-03"]


def test_alerts_table_schema_present(alerts_db):
    conn = sqlite3.connect(alerts_db)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(alert)")}
    finally:
        conn.close()
    assert {"rule_id", "trade_date", "symbol", "evidence_key", "severity", "reason"} <= cols
