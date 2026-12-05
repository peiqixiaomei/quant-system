"""契约 v0.5 实跑对照：用 TestClient 调每个路由，把响应 JSON 的键与
`components.schemas` 的 required/properties 逐项比对。

与 `test_contract_v05.py` 的静态声明检查互补：这里证明的是**真实响应**。
规则：
- required 字段必须出现；
- 响应里出现的字段必须在 properties 声明（`additionalProperties: true` 的
  自由对象除外），否则报「契约漏声明」；
- 契约声明的可选字段可以缺席；
- nullable 字段允许 null。

`db` 模块的 TARGET/SOURCE 在 import 时按 env 求值，故用子进程隔离。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((ROOT / "contracts" / "openapi.yaml").read_text(encoding="utf-8"))


def _make_source(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE stock_daily (
          code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
          pre_close REAL, volume INTEGER, amount REAL, pct_chg REAL, turnover REAL,
          adj_factor REAL, is_limit_up INTEGER, is_limit_down INTEGER,
          is_st INTEGER, as_of TEXT NOT NULL,
          PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE limit_up_pool (
          code TEXT, trade_date TEXT, limit_type TEXT, board_count INTEGER,
          first_time TEXT, last_time TEXT, as_of TEXT NOT NULL,
          PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE stock_meta (code TEXT PRIMARY KEY, name TEXT, is_st INTEGER,
          board TEXT, as_of TEXT NOT NULL);
        CREATE TABLE stock_industry (code TEXT PRIMARY KEY, sector_code TEXT NOT NULL,
          sector_name TEXT, as_of TEXT NOT NULL);
        """
    )
    bars = [
        ("600000.SH", "2024-01-02", 10.0, 10.2, 9.9, 10.1, 9.8, 1000, 10000.0, 1.0,
         1.0, 1.0, 0, 0, 0, "2024-01-02 15:30:00"),
        ("600000.SH", "2024-01-03", 10.1, 10.3, 10.0, 10.2, 10.1, 1100, 11000.0, 1.0,
         1.0, 1.0, 0, 0, 0, "2024-01-03 15:30:00"),
        ("600000.SH", "2024-01-04", 10.2, 10.4, 10.1, 10.3, 10.2, 1200, 12000.0, -1.0,
         1.0, 1.0, 0, 0, 0, "2024-01-04 15:30:00"),
        ("000001.SZ", "2024-01-04", 12.0, 12.2, 11.9, 12.1, 12.0, 900, 10800.0, 0.0,
         1.0, 1.0, 0, 0, 0, "2024-01-04 15:30:00"),
    ]
    conn.executemany(
        "INSERT INTO stock_daily VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", bars
    )
    conn.executemany(
        "INSERT INTO limit_up_pool VALUES(?,?,?,?,?,?,?)",
        [("600000.SH", d, "up", 1, "09:35", "09:35", f"{d} 15:30:00")
         for d in ("2024-01-02", "2024-01-03", "2024-01-04")],
    )
    conn.execute(
        "INSERT INTO stock_meta VALUES('600000.SH','浦发银行',0,'main','2024-01-04 15:30:00')"
    )
    conn.execute(
        "INSERT INTO stock_industry VALUES('600000.SH','BK001','银行','2024-01-04 15:30:00')"
    )
    conn.commit()
    conn.close()


def _make_alerts(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE alert (
          alert_id TEXT NOT NULL, rule_id TEXT NOT NULL, rule_version TEXT NOT NULL,
          trade_date DATE NOT NULL, symbol TEXT NOT NULL, severity TEXT NOT NULL,
          evidence_key TEXT NOT NULL, reason TEXT NOT NULL, evidence_json TEXT NOT NULL,
          params_json TEXT NOT NULL, disclaimer TEXT NOT NULL DEFAULT '',
          created_at TIMESTAMP NOT NULL, updated_at TIMESTAMP NOT NULL,
          PRIMARY KEY (rule_id, trade_date, symbol, evidence_key)
        );
        """
    )
    conn.execute(
        "INSERT INTO alert VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("al_1", "limit_down_cluster", "0.1.0", "2024-01-04", "MARKET", "high",
         "k1", "跌停家数异常", json.dumps({"count": 12}), json.dumps({"min": 10}),
         "研究参考 · 不可执行 · 未回测", "2024-01-04 15:31:00", "2024-01-04 15:31:00"),
    )
    conn.commit()
    conn.close()


def _make_reports(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE report (
          trade_date DATE NOT NULL, report_type TEXT NOT NULL,
          schema_version TEXT NOT NULL, data_as_of DATE NOT NULL,
          has_data INTEGER NOT NULL, disclaimer TEXT NOT NULL DEFAULT '',
          content_json TEXT NOT NULL, markdown TEXT NOT NULL,
          generated_at TIMESTAMP NOT NULL,
          PRIMARY KEY (trade_date, report_type)
        );
        """
    )
    conn.execute(
        "INSERT INTO report VALUES(?,?,?,?,?,?,?,?,?)",
        ("2024-01-04", "daily_review", "1.0", "2024-01-04", 1,
         "研究参考 · 不可执行 · 未回测", json.dumps({"breadth": {"sample": 2}}),
         "# 收盘复盘", "2024-01-04 16:00:00"),
    )
    conn.commit()
    conn.close()


_CHILD = r"""
import json, os
from fastapi.testclient import TestClient
from app.main import app
from paper.ledger import Ledger
from paper.store import connect

business = os.environ["QUANT_BUSINESS_DB"]
conn = connect(business)
ledger = Ledger(conn)
acc = ledger.create_account("契约账户", 100000.0)
for side, qty, price, sig, fill in (
    ("buy", 100, 10.0, "2024-01-02", "2024-01-03"),
    ("buy", 100, 20.0, "2024-01-04", "2024-01-05"),
    ("sell", 100, 15.0, "2024-01-08", "2024-01-09"),
):
    oid = ledger.submit_order(acc, "600000.SH", side, qty, price, sig)
    ledger.fill_order(oid, price, fill)
conn.close()

calls = []
with TestClient(app) as c:
    def get(path, params=None, route=None):
        r = c.get(path, params=params)
        calls.append({"route": route or f"GET {path}", "status": r.status_code,
                      "body": r.json()})
        return r

    get("/health")
    get("/market/daily", {"code": "600000.SH", "limit": 2})
    get("/market/latest-trade-date")
    get("/market/breadth", {"date": "2024-01-04"})
    get("/signals")
    r = c.post("/signals/yiyang_chuansixian/run", json={"date": "2024-01-04"})
    calls.append({"route": "POST /signals/{id}/run", "status": r.status_code,
                  "body": r.json()})
    get("/alerts")
    get("/reports", {"limit": 5})
    get("/reports/2024-01-04", route="GET /reports/{date}")
    get("/risk/config")
    get("/risk/status")
    r = c.put("/risk/config", json={"enabled": False})
    calls.append({"route": "PUT /risk/config", "status": r.status_code,
                  "body": r.json()})
    r = c.post("/backtest/runs", json={
        "signal_id": "yiyang_chuansixian", "params": {"advanced": False},
        "data_version": "sha256:test", "metrics": {"sharpe": 0.1}})
    calls.append({"route": "POST /backtest/runs", "status": r.status_code,
                  "body": r.json()})
    run_id = r.json()["run_id"]
    get(f"/backtest/runs/{run_id}", route="GET /backtest/runs/{runId}")
    get(f"/paper/accounts/{acc}/orders", route="GET /paper/accounts/{id}/orders")
    get(f"/paper/accounts/{acc}/pnl", {"date": "2024-01-10"},
        route="GET /paper/accounts/{id}/pnl")
    get("/batch/runs", route="GET /batch/runs")
    r = c.post("/batch/run", json={"trade_date": "2024-01-04"})
    calls.append({"route": "POST /batch/run", "status": r.status_code,
                  "body": r.json()})

print(json.dumps(calls, ensure_ascii=False))
"""


def _run(tmp_path: Path) -> list[dict]:
    source = tmp_path / "src.db"
    _make_source(source)
    alerts = tmp_path / "alerts.sqlite"
    _make_alerts(alerts)
    reports = tmp_path / "reports.sqlite"
    _make_reports(reports)
    env = dict(os.environ)
    env["QUANT_DB"] = str(tmp_path / "target.duckdb")
    env["QUANT_SOURCE_DB"] = str(source)
    env["QUANT_BUSINESS_DB"] = str(tmp_path / "business.db")
    env["QUANT_ALERTS_DB"] = str(alerts)
    env["QUANT_REPORTS_DB"] = str(reports)
    env["QUANT_RISK_CONFIG"] = str(tmp_path / "risk_config.json")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    out = subprocess.run(
        [sys.executable, "-c", _CHILD],
        cwd=str(ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert out.returncode == 0, f"STDOUT:\n{out.stdout}\nSTDERR:\n{out.stderr}"
    return json.loads(out.stdout.strip().splitlines()[-1])


def _resolve(node: dict) -> dict:
    seen = 0
    while "$ref" in node:
        ref = node["$ref"].split("/")[-1]
        node = SPEC["components"]["schemas"][ref]
        seen += 1
        assert seen < 10, "schema $ref 循环"
    return node


def _diff(value, schema: dict, path: str, errors: list[str]) -> None:
    schema = _resolve(schema)
    if value is None:
        if not schema.get("nullable", False):
            errors.append(f"{path}: null 但契约未标 nullable")
        return
    typ = schema.get("type")
    if typ == "array":
        if not isinstance(value, list):
            errors.append(f"{path}: 期望 array，实际 {type(value).__name__}")
            return
        items = schema.get("items", {})
        for i, item in enumerate(value):
            _diff(item, items, f"{path}[{i}]", errors)
        return
    if typ == "object" or "properties" in schema:
        if not isinstance(value, dict):
            errors.append(f"{path}: 期望 object，实际 {type(value).__name__}")
            return
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: 缺 required 字段 {key}")
        extra = schema.get("additionalProperties", False)
        for key, item in value.items():
            if key not in props:
                if extra is True:
                    continue
                if isinstance(extra, dict):
                    _diff(item, extra, f"{path}.{key}", errors)
                else:
                    errors.append(f"{path}: 未声明字段 {key}")
                continue
            _diff(item, props[key], f"{path}.{key}", errors)


_ROUTE_SCHEMAS = {
    "GET /health": "Health",
    "GET /market/daily": "DailyResponse",
    "GET /market/latest-trade-date": "LatestTradeDate",
    "GET /market/breadth": "Breadth",
    "GET /signals": "Signal",
    "POST /signals/{id}/run": "SignalRunResponse",
    "GET /alerts": "AlertList",
    "GET /reports": "ReportList",
    "GET /reports/{date}": "ReportBundle",
    "GET /risk/config": "RiskConfigResponse",
    "PUT /risk/config": "RiskConfigResponse",
    "GET /risk/status": "RiskStatus",
    "POST /backtest/runs": "BacktestRun",
    "GET /backtest/runs/{runId}": "BacktestRun",
    "GET /paper/accounts/{id}/orders": "PaperAccountDetail",
    "GET /paper/accounts/{id}/pnl": "PaperPnl",
    "GET /batch/runs": "BatchRunList",
    "POST /batch/run": "BatchRunResult",
}


def test_every_route_matches_contract(tmp_path) -> None:
    calls = _run(tmp_path)
    assert {c["route"] for c in calls} == set(_ROUTE_SCHEMAS)
    spec_routes = {
        f"{method.upper()} {path}" for path, ops in SPEC["paths"].items()
        for method in ops if method in ("get", "post", "put")
    }
    assert spec_routes == set(_ROUTE_SCHEMAS), (
        f"契约有但未覆盖: {sorted(spec_routes - set(_ROUTE_SCHEMAS))}；"
        f"覆盖了但契约没有: {sorted(set(_ROUTE_SCHEMAS) - spec_routes)}"
    )
    failures: list[str] = []
    for call in calls:
        route = call["route"]
        assert call["status"] == 200, f"{route} -> {call['status']}: {call['body']}"
        schema = SPEC["components"]["schemas"][_ROUTE_SCHEMAS[route]]
        errors: list[str] = []
        if route == "GET /signals":
            if not isinstance(call["body"], list) or not call["body"]:
                failures.append(f"{route}: 期望非空数组")
                continue
            for i, item in enumerate(call["body"]):
                _diff(item, schema, f"{route}[{i}]", errors)
        else:
            _diff(call["body"], schema, route, errors)
        if errors:
            failures.append(f"{route} ({_ROUTE_SCHEMAS[route]}):\n  " + "\n  ".join(errors))
    assert not failures, "契约/实现不一致：\n" + "\n".join(failures)
