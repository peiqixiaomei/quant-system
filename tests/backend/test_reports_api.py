"""GET /reports/{date} 与 GET /reports：契约字段、只读落库、无记录语义。"""
from __future__ import annotations

import json
import sqlite3

import pytest

from alerts.report import BUCKETS as REPORT_BUCKETS


@pytest.fixture()
def reports_db(tmp_path, monkeypatch):
    path = tmp_path / "reports.sqlite"
    monkeypatch.setenv("QUANT_REPORTS_DB", str(path))
    return path


def _content(trade_date: str = "2026-12-04", report_type: str = "daily_review") -> dict:
    if report_type == "daily_review":
        return {
            "report_type": "daily_review",
            "schema_version": "1.0",
            "trade_date": trade_date,
            "data_as_of": trade_date,
            "disclaimer": "研究参考 · 不可执行 · 未回测",
            "has_data": True,
            "no_data_reason": None,
            "universe": {"rows": 3, "pct_chg_non_null": 3, "null_pct_chg": 0},
            "breadth": {
                "spec": "11 档",
                "buckets": [{"name": n, "count": 0} for n, _, _ in REPORT_BUCKETS],
                "total": 3,
                "sample": 3,
                "null_count": 0,
                "sum_matches_sample": True,
                "up_count": 1,
                "down_count": 1,
                "flat_count": 1,
            },
            "limit_ladder": {
                "source": "limit_up_pool",
                "up_total": 1,
                "break_total": 0,
                "tier_spec": "首板/二板/三板+",
                "tiers": [{"tier": "首板", "count": 1}],
                "board_counts": [],
                "unknown_board_count": 0,
                "break_rate": {
                    "spec": "分子/分母",
                    "numerator": 0,
                    "denominator": 1,
                    "value": 0.0,
                },
                "price_check": {
                    "spec": "价格复算",
                    "sealed_up": 1,
                    "touched_up": 1,
                    "sealed_down": 0,
                    "touched_down": 0,
                    "break_rate": 0.0,
                },
            },
            "alerts": {"total": 0, "by_severity": [], "by_rule": [], "errors": {}},
            "signals": {"provided": False, "note": None, "items": []},
            "risk_notes": ["研究参考"],
        }
    return {
        "report_type": "research",
        "schema_version": "1.0",
        "trade_date": trade_date,
        "data_as_of": trade_date,
        "disclaimer": "研究参考 · 不可执行 · 未回测",
        "has_data": True,
        "no_data_reason": None,
        "t_method": {"name": "cluster_by_trade_date", "spec": "t_cluster"},
        "replay_window": {"start": "2024-01-02", "end": trade_date, "trading_days": 2},
        "triggered_rule_count": 0,
        "rules": [],
        "untriggered_rules": [],
        "risk_notes": ["研究参考"],
    }


def _seed(path, rows):
    from alerts.reports import store_report
    from alerts.report import render_markdown

    for trade_date, report_type in rows:
        content = _content(trade_date, report_type)
        store_report(trade_date, report_type, content, render_markdown(content), out_db=path)


def test_get_report_contract_fields(client, reports_db):
    _seed(reports_db, [("2026-12-04", "daily_review"), ("2026-12-04", "research")])
    r = client.get("/reports/2026-12-04")
    assert r.status_code == 200, r.text
    data = r.json()
    assert set(data) == {"trade_date", "count", "source", "store", "disclaimer", "reports"}
    assert data["count"] == 2
    assert data["source"] == "db"
    assert data["disclaimer"] == "研究参考 · 不可执行 · 未回测"
    assert [x["report_type"] for x in data["reports"]] == ["daily_review", "research"]
    item = data["reports"][0]
    assert set(item) == {
        "trade_date", "report_type", "schema_version", "data_as_of", "has_data",
        "disclaimer", "content", "markdown", "generated_at",
    }
    assert item["data_as_of"] == "2026-12-04"
    assert item["content"]["breadth"]["sum_matches_sample"] is True
    assert len(item["content"]["breadth"]["buckets"]) == 11
    assert item["markdown"]


def test_get_report_missing_db_returns_empty_not_error(client, reports_db):
    assert not reports_db.exists()
    r = client.get("/reports/2026-12-04")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 0
    assert data["source"] == "missing"
    assert data["reports"] == []


def test_get_report_unknown_date_returns_empty(client, reports_db):
    _seed(reports_db, [("2026-12-04", "daily_review")])
    r = client.get("/reports/2020-01-02")
    assert r.status_code == 200
    assert r.json()["count"] == 0


def test_get_report_rejects_bad_date(client):
    assert client.get("/reports/not-a-date").status_code == 422


def test_list_reports_contract_fields(client, reports_db):
    _seed(
        reports_db,
        [
            ("2026-12-03", "daily_review"),
            ("2026-12-04", "daily_review"),
            ("2026-12-04", "research"),
        ],
    )
    r = client.get("/reports")
    assert r.status_code == 200, r.text
    data = r.json()
    assert set(data) == {"count", "source", "store", "disclaimer", "reports"}
    assert data["count"] == 3
    assert [x["trade_date"] for x in data["reports"]] == [
        "2026-12-04", "2026-12-04", "2026-12-03"
    ]

    r = client.get("/reports", params={"report_type": "research"})
    assert r.json()["count"] == 1

    r = client.get("/reports", params={"limit": 1})
    assert r.json()["count"] == 1

    assert client.get("/reports", params={"report_type": "bogus"}).status_code == 422


def test_get_report_does_not_recompute(client, reports_db):
    """接口只读落库：改库里的 content 后，响应跟着变（说明没有重算覆盖）。"""
    _seed(reports_db, [("2026-12-04", "daily_review")])
    conn = sqlite3.connect(reports_db)
    try:
        content = _content("2026-12-04")
        content["breadth"]["total"] = 999
        conn.execute(
            "UPDATE report SET content_json=? WHERE trade_date='2026-12-04'",
            (json.dumps(content, ensure_ascii=False, sort_keys=True),),
        )
        conn.commit()
    finally:
        conn.close()
    data = client.get("/reports/2026-12-04").json()
    assert data["reports"][0]["content"]["breadth"]["total"] == 999


def test_report_buckets_match_breadth_api_buckets():
    """报告 11 档必须与 /market/breadth 的档位口径完全一致。"""
    from app.buckets import BUCKETS as API_BUCKETS

    assert [n for n, _, _ in REPORT_BUCKETS] == [n for n, _, _ in API_BUCKETS]
    assert REPORT_BUCKETS == API_BUCKETS
