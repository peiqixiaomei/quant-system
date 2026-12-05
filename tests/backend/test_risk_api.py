"""GET/PUT /risk/config、GET /risk/status：契约 v0.7。"""
from __future__ import annotations

import json

import pytest

from paper.ledger import Ledger
from paper.store import connect


@pytest.fixture()
def risk_config_file(tmp_path, monkeypatch):
    path = tmp_path / "risk_config.json"
    monkeypatch.setenv("QUANT_RISK_CONFIG", str(path))
    return path


def test_get_config_defaults(client, risk_config_file):
    r = client.get("/risk/config")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["enabled"] is False
    assert data["mode"] == "shadow"
    assert data["max_single_position"] == pytest.approx(0.20)
    assert data["max_gross_exposure"] == pytest.approx(1.00)
    assert data["max_drawdown_halt"] == pytest.approx(0.15)
    assert data["stop_loss"] == pytest.approx(0.10)
    assert data["source"] == str(risk_config_file)
    assert data["source_exists"] is False


def test_put_config_enables_and_writes_file(client, risk_config_file):
    r = client.put("/risk/config", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is True
    assert r.json()["mode"] == "enforce"
    assert risk_config_file.is_file()
    written = json.loads(risk_config_file.read_text(encoding="utf-8"))
    assert written["enabled"] is True

    r2 = client.get("/risk/config")
    assert r2.json()["enabled"] is True
    assert r2.json()["source_exists"] is True


def test_put_config_partial_update_keeps_other_fields(client, risk_config_file):
    client.put("/risk/config", json={"max_single_position": 0.3})
    data = client.get("/risk/config").json()
    assert data["max_single_position"] == pytest.approx(0.3)
    assert data["max_gross_exposure"] == pytest.approx(1.00)


@pytest.mark.parametrize("payload", [
    {"max_single_position": -0.1},
    {"max_gross_exposure": 11},
    {"enabled": "yes"},
    {"unknown_field": 1.0},
])
def test_put_config_rejects_invalid(client, risk_config_file, payload):
    r = client.put("/risk/config", json=payload)
    assert r.status_code == 422, r.text
    assert not risk_config_file.is_file()


def test_status_without_account_lists_rules(client, risk_config_file):
    r = client.get("/risk/status")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["mode"] == "shadow"
    assert {rule["id"] for rule in data["rules"]} == {
        "max_single_position", "max_gross_exposure",
        "max_drawdown_halt", "stop_loss",
    }
    assert "account" not in data


def test_status_with_account(client, risk_config_file, business_db):
    conn = connect(business_db)
    try:
        ledger = Ledger(conn)
        acc = ledger.create_account("风控状态", 50_000.0)
        oid = ledger.submit_order(acc, "600000.SH", "buy", 1000, 10.0, "2024-01-02")
        ledger.fill_order(oid, 10.0, "2024-01-03", fees=0.0)
    finally:
        conn.close()

    r = client.get(f"/risk/status?account_id={acc}")
    assert r.status_code == 200, r.text
    account = r.json()["account"]
    assert account["account_id"] == acc
    assert account["equity"] == pytest.approx(50_000.0)
    assert account["gross_exposure"] == pytest.approx(10_000.0)
    assert account["decisions"]
    assert {"allowed", "rule_id", "reason", "severity", "checks"} <= set(
        account["decisions"][0]
    )


def test_status_unknown_account_404(client, risk_config_file, business_db):
    r = client.get("/risk/status?account_id=nope")
    assert r.status_code == 404
