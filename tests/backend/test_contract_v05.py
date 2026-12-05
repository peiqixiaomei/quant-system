"""契约 v0.5 守卫：新路由/字段与实现逐条对照（纯静态）。"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((ROOT / "contracts" / "openapi.yaml").read_text(encoding="utf-8"))


def test_version_and_changelog() -> None:
    # v0.5 随 v0.8.0 发布；v0.9.0 为收盘后批量调度 + RBAC（只往前递增）
    assert SPEC["info"]["version"] == "0.9.0"
    changelog = (ROOT / "contracts" / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "v0.9" in changelog and "v0.8" in changelog and "v0.5" in changelog
    assert "/paper/accounts/{id}/pnl" in changelog
    assert "limit" in changelog and "offset" in changelog
    assert changelog.count("## v0.5") == 1


def test_new_routes_declared() -> None:
    for path in ("/paper/accounts/{id}/pnl", "/market/latest-trade-date"):
        assert path in SPEC["paths"]


def test_pnl_fields_match_implementation() -> None:
    from app.business import account_pnl

    props = set(SPEC["components"]["schemas"]["PaperPnl"]["properties"])
    # 实现由 ledger.pnl() 产出，再补 initial_cash/total_return。
    import inspect

    from paper.ledger import Ledger

    src = inspect.getsource(Ledger.pnl)
    for field in ("market_value", "unrealized_pnl", "realized_pnl", "total_pnl",
                  "total_assets", "missing_closes"):
        assert f'"{field}"' in src, f"Ledger.pnl 未返回 {field}"
    assert callable(account_pnl)
    for field in ("market_value", "unrealized_pnl", "realized_pnl",
                  "total_return", "initial_cash"):
        assert field in props, f"PaperPnl 缺 {field}"


def test_daily_pagination_matches_handler() -> None:
    import inspect

    from app.main import market_daily

    params = {p["name"] for p in SPEC["paths"]["/market/daily"]["get"]["parameters"]}
    assert {"limit", "offset"} <= params
    sig = inspect.signature(market_daily)
    assert "limit" in sig.parameters and "offset" in sig.parameters
    props = set(SPEC["components"]["schemas"]["DailyResponse"]["properties"])
    assert {"count", "total", "limit", "offset", "rows"} <= props


def test_latest_trade_date_fields_match_db() -> None:
    from app import db

    keys = set(db.latest_trade_date().keys())
    props = set(SPEC["components"]["schemas"]["LatestTradeDate"]["properties"])
    assert keys == props


def test_paper_order_fields_match_ledger() -> None:
    import inspect

    from paper.ledger import Ledger

    props = set(SPEC["components"]["schemas"]["PaperOrder"]["properties"])
    assert {"order_date", "fill_date"} <= props
    assert "trade_date" not in props
    src = inspect.getsource(Ledger.submit_order)
    assert "order_date" in src and "fill_date" in src


def test_health_declares_seed_rows() -> None:
    props = set(SPEC["components"]["schemas"]["Health"]["properties"])
    assert "seed_rows" in props
