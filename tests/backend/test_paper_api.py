"""后端契约接口：/paper/accounts/{id}/orders、/backtest/runs。

用临时业务库（QUANT_BUSINESS_DB），不碰真实库；行情接口回归只校验不破坏。
"""
from __future__ import annotations

import pytest

from paper.ledger import Ledger
from paper.store import connect


@pytest.fixture()
def account_id(business_db) -> str:
    conn = connect(business_db)
    try:
        ledger = Ledger(conn)
        acc = ledger.create_account("接口测试", 50_000.0)
        oid = ledger.submit_order(acc, "600000.SH", "buy", 1000, 10.0, "2024-01-02")
        ledger.fill_order(oid, 10.0, "2024-01-03")
        ledger.submit_order(acc, "600000.SH", "sell", 500, 10.5, "2024-01-04")
        return acc
    finally:
        conn.close()


def test_paper_orders_endpoint(client, account_id):
    r = client.get(f"/paper/accounts/{account_id}/orders")
    assert r.status_code == 200, r.text
    data = r.json()
    assert {"account", "orders", "trades", "positions"} <= data.keys()
    assert data["account"]["account_id"] == account_id
    assert len(data["orders"]) == 2
    assert len(data["trades"]) == 1
    assert data["trades"][0]["status"] == "filled"
    assert data["positions"][0]["code"] == "600000.SH"
    assert data["positions"][0]["qty"] == 1000


def test_paper_orders_unknown_account(client):
    r = client.get("/paper/accounts/nope/orders")
    assert r.status_code == 404


def test_backtest_run_roundtrip(client):
    body = {
        "signal_id": "longtou_shouyin",
        "params": {"min_streak": 3},
        "data_version": "sha256:abc",
        "metrics": {"annualized_return": -0.44, "sharpe": -1.2},
    }
    r = client.post("/backtest/runs", json=body)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["run_id"].startswith("run_")
    assert run["signal_id"] == body["signal_id"]
    assert run["metrics"] == body["metrics"]

    r2 = client.get(f"/backtest/runs/{run['run_id']}")
    assert r2.status_code == 200, r2.text
    assert r2.json()["metrics"] == body["metrics"]
    assert r2.json()["params"] == body["params"]


def test_backtest_run_not_found(client):
    assert client.get("/backtest/runs/run_missing").status_code == 404


def test_backtest_run_requires_metrics(client):
    r = client.post("/backtest/runs", json={"signal_id": "x", "data_version": "d"})
    assert r.status_code == 422


def test_existing_endpoints_still_work(client):
    assert client.get("/health").status_code == 200
    assert client.get("/signals").status_code == 200
