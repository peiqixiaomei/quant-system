"""预警接口适配层：读 `alerts` 引擎落库的 alert 表（只读）。

- 只读打开：GET 不建库、不写库；库/表不存在时返回空结果并标 ``source=missing``。
- 取数口径与 `alerts.engine.AlertStore.query` 一致（同一 schema、同一排序）。
- 契约 `contracts/openapi.yaml` v0.3 只定义了 `GET /alerts` 的占位，
  响应结构待升契约，见 `alerts/README.md`「待升契约」。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
# 默认用 .sqlite 后缀：仓库 .gitignore 已忽略 *.sqlite，避免误提交预警库。
DEFAULT_DB = ROOT / "data" / "alerts.sqlite"
DISCLAIMER = "研究参考 · 不可执行 · 未回测"


def store_path() -> Path:
    raw = os.environ.get("QUANT_ALERTS_DB")
    return Path(raw) if raw else DEFAULT_DB


def _connect_ro(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alert'"
    ).fetchone()
    if has is None:
        conn.close()
        return None
    return conn


def list_alerts(
    date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    rule_id: str | None = None,
    symbol: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    path = store_path()
    conn = _connect_ro(path)
    if conn is None:
        return {
            "count": 0,
            "source": "missing",
            "store": str(path),
            "disclaimer": DISCLAIMER,
            "alerts": [],
        }
    try:
        sql = (
            "SELECT alert_id, rule_id, rule_version, trade_date, symbol, severity,"
            " evidence_key, reason, evidence_json, params_json, disclaimer"
            " FROM alert WHERE 1=1"
        )
        args: list[Any] = []
        if date:
            sql += " AND trade_date = ?"
            args.append(date)
        if start:
            sql += " AND trade_date >= ?"
            args.append(start)
        if end:
            sql += " AND trade_date <= ?"
            args.append(end)
        if rule_id:
            sql += " AND rule_id = ?"
            args.append(rule_id)
        if symbol:
            sql += " AND symbol = ?"
            args.append(symbol)
        sql += " ORDER BY trade_date DESC, rule_id, symbol"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        cur = conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        rows = []
        for raw in cur.fetchall():
            item = dict(zip(cols, raw))
            item["evidence"] = json.loads(item.pop("evidence_json"))
            item["params"] = json.loads(item.pop("params_json"))
            item["disclaimer"] = DISCLAIMER
            rows.append(item)
        return {
            "count": len(rows),
            "source": "db",
            "store": str(path),
            "disclaimer": DISCLAIMER,
            "alerts": rows,
        }
    finally:
        conn.close()
