"""后端契约接口：/paper/accounts/{id}/orders、/pnl、/backtest/runs。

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
        sell = ledger.submit_order(acc, "600000.SH", "sell", 500, 10.5, "2024-01-04")
        ledger.fill_order(sell, 10.5, "2024-01-05")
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
    assert len(data["trades"]) == 2
    assert data["trades"][0]["status"] == "filled"
    assert data["trades"][0]["order_date"] == "2024-01-02"
    assert data["trades"][0]["fill_date"] == "2024-01-03"
    assert data["positions"][0]["code"] == "600000.SH"
    assert data["positions"][0]["qty"] == 500


def test_paper_orders_unknown_account(client):
    r = client.get("/paper/accounts/nope/orders")
    assert r.status_code == 404


def test_paper_pnl_uses_real_ledger_and_closes(client, account_id, monkeypatch):
    """真实账本：买 1000@10（费 5.10）→ 卖 500@10.5（费 6.05）→ 剩 500。

    买 1000@10 费用 5.10，持仓成本 10.0051/股；卖 500@10.5 费用 6.05。
    按收盘 11.00 估值：市值 5500，浮盈 (11-10.0051)×500 = 497.45；
    已实现 = 卖出净额 5243.95 - 成本 500×10.0051 = 237.15；
    总资产 50734.60，本金 50000，总收益率 0.014692。
    """
    from app import db

    monkeypatch.setattr(db, "latest_trade_date", lambda: {
        "trade_date": "2024-01-05", "has_data": True, "is_closed": True,
        "as_of": "2024-01-05 15:30:00", "source": "db",
    })
    monkeypatch.setattr(db, "latest_closes", lambda codes, date: {"600000.SH": 11.0})

    r = client.get(f"/paper/accounts/{account_id}/pnl")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["account_id"] == account_id
    assert p["as_of"] == "2024-01-05"
    assert p["market_value"] == pytest.approx(5500.0)
    assert p["unrealized_pnl"] == pytest.approx(497.45, abs=0.01)
    assert p["realized_pnl"] == pytest.approx(237.15, abs=0.01)
    assert p["total_pnl"] == pytest.approx(734.60, abs=0.01)
    assert p["total_assets"] == pytest.approx(50734.60, abs=0.01)
    assert p["initial_cash"] == pytest.approx(50000.0)
    assert p["total_return"] == pytest.approx(0.014692, abs=1e-5)
    assert p["positions"][0]["close"] == 11.0


def test_paper_pnl_replays_as_of_date(client, monkeypatch):
    """跨估值日：1 月买入、2 月卖出，查 1 月时持仓仍在、已实现为 0。"""
    from app import db
    from paper.ledger import Ledger
    from paper.store import connect
    import os

    monkeypatch.setattr(db, "latest_trade_date", lambda: {
        "trade_date": "2024-02-05", "has_data": True, "is_closed": True,
        "as_of": "2024-02-05 15:30:00", "source": "db",
    })
    conn = connect(os.environ["QUANT_BUSINESS_DB"])
    try:
        ledger = Ledger(conn)
        acc = ledger.create_account("跨估值日", 100_000.0)
        buy = ledger.submit_order(acc, "600000.SH", "buy", 1000, 10.0, "2024-01-02")
        ledger.fill_order(buy, 10.0, "2024-01-03")
        sell = ledger.submit_order(acc, "600000.SH", "sell", 1000, 20.0, "2024-02-01")
        ledger.fill_order(sell, 20.0, "2024-02-02")
    finally:
        conn.close()

    monkeypatch.setattr(db, "latest_closes", lambda codes, date: {"600000.SH": 15.0})
    r = client.get(f"/paper/accounts/{acc}/pnl?date=2024-01-05")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["as_of"] == "2024-01-05"
    assert p["cash"] == pytest.approx(89_994.90, abs=0.01)
    assert p["market_value"] == pytest.approx(15_000.00, abs=0.01)
    assert p["realized_pnl"] == 0
    assert p["unrealized_pnl"] == pytest.approx(4_994.90, abs=0.01)
    assert len(p["positions"]) == 1 and p["positions"][0]["qty"] == 1000

    # 不传 date 时取最新交易日（2 月），卖出已计入、持仓清空
    monkeypatch.setattr(db, "latest_closes", lambda codes, date: {})
    r2 = client.get(f"/paper/accounts/{acc}/pnl")
    assert r2.status_code == 200, r2.text
    p2 = r2.json()
    assert p2["as_of"] == "2024-02-05"
    assert p2["market_value"] == 0
    assert p2["positions"] == []
    assert p2["realized_pnl"] > 0


def test_paper_pnl_multi_lot_fifo(client, monkeypatch):
    """多批次：100@10 / 100@20 / 卖 100@15，已实现与浮盈统一 FIFO。"""
    from app import db
    from paper.ledger import Ledger
    from paper.store import connect
    import os

    monkeypatch.setattr(db, "latest_trade_date", lambda: {
        "trade_date": "2024-01-10", "has_data": True, "is_closed": True,
        "as_of": "2024-01-10 15:30:00", "source": "db",
    })
    monkeypatch.setattr(db, "latest_closes", lambda codes, date: {"600000.SH": 15.0})
    conn = connect(os.environ["QUANT_BUSINESS_DB"])
    try:
        ledger = Ledger(conn)
        acc = ledger.create_account("FIFO", 100_000.0)
        for side, qty, price, sig, fill in (
            ("buy", 100, 10.0, "2024-01-02", "2024-01-03"),
            ("buy", 100, 20.0, "2024-01-04", "2024-01-05"),
            ("sell", 100, 15.0, "2024-01-08", "2024-01-09"),
        ):
            oid = ledger.submit_order(acc, "600000.SH", side, qty, price, sig)
            ledger.fill_order(oid, price, fill)
    finally:
        conn.close()

    r = client.get(f"/paper/accounts/{acc}/pnl")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["realized_pnl"] == pytest.approx(488.48, abs=0.01)
    assert p["unrealized_pnl"] == pytest.approx(-505.02, abs=0.01)
    assert p["positions"][0]["cost_basis"] == pytest.approx(2_005.02, abs=0.01)
    diff = p["total_assets"] - p["initial_cash"]
    assert p["realized_pnl"] + p["unrealized_pnl"] == pytest.approx(diff, abs=0.01)


def test_paper_pnl_as_of_latest_fill_matches_ledger(client, monkeypatch):
    """估值日 = 最新成交日时，/pnl 与 ledger.pnl() 当前状态一致。"""
    from app import db
    from paper.ledger import Ledger
    from paper.store import connect
    import os

    monkeypatch.setattr(db, "latest_trade_date", lambda: {
        "trade_date": "2024-01-09", "has_data": True, "is_closed": True,
        "as_of": "2024-01-09 15:30:00", "source": "db",
    })
    closes = {"600000.SH": 15.0}
    monkeypatch.setattr(db, "latest_closes", lambda codes, date: closes)
    conn = connect(os.environ["QUANT_BUSINESS_DB"])
    try:
        ledger = Ledger(conn)
        acc = ledger.create_account("一致性", 100_000.0)
        for side, qty, price, sig, fill in (
            ("buy", 100, 10.0, "2024-01-02", "2024-01-03"),
            ("buy", 100, 20.0, "2024-01-04", "2024-01-05"),
            ("sell", 100, 15.0, "2024-01-08", "2024-01-09"),
        ):
            oid = ledger.submit_order(acc, "600000.SH", side, qty, price, sig)
            ledger.fill_order(oid, price, fill)
        expected = ledger.pnl(acc, "2024-01-09", closes)
    finally:
        conn.close()

    r = client.get(f"/paper/accounts/{acc}/pnl")
    assert r.status_code == 200, r.text
    p = r.json()
    for key in ("cash", "market_value", "total_assets", "realized_pnl",
                "unrealized_pnl", "total_pnl", "initial_cash", "total_return"):
        assert p[key] == pytest.approx(expected[key], abs=0.01), key
    assert p["positions"] == expected["positions"]


def test_paper_pnl_empty_account_returns_zero(client, monkeypatch):
    from app import db
    from paper.ledger import Ledger
    from paper.store import connect

    monkeypatch.setattr(db, "latest_trade_date", lambda: {
        "trade_date": "2024-01-04", "has_data": True, "is_closed": True,
        "as_of": "2024-01-04 15:30:00", "source": "db",
    })
    import os

    conn = connect(os.environ["QUANT_BUSINESS_DB"])
    try:
        acc = Ledger(conn).create_account("空仓", 10000.0)
    finally:
        conn.close()
    r = client.get(f"/paper/accounts/{acc}/pnl")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["market_value"] == 0
    assert p["realized_pnl"] == 0
    assert p["unrealized_pnl"] == 0
    assert p["total_return"] == 0


def test_paper_pnl_unknown_account(client):
    assert client.get("/paper/accounts/nope/pnl").status_code == 404


def test_paper_pnl_rejects_bad_date(client, account_id):
    assert client.get(f"/paper/accounts/{account_id}/pnl?date=2024-13-40").status_code == 422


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
