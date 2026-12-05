"""报告接口适配层：读 `alerts.reports` 落库的 report 表（只读，不重算）。

- 只读打开：GET 不建库、不写库；库/表不存在时返回空结果并标 ``source=missing``。
- 报告内容由 ``alerts.report_runner`` 在收盘后生成并落库；请求时只读取，
  不重新计算，保证接口响应与落库内容逐字节一致。
- 契约见 ``contracts/openapi.yaml`` v0.6 的 ``Report`` / ``ReportList`` / ``ReportBundle``。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "data" / "reports.sqlite"
DISCLAIMER = "研究参考 · 不可执行 · 未回测"

_COLS = (
    "trade_date, report_type, schema_version, data_as_of, has_data, disclaimer,"
    " content_json, markdown, generated_at"
)


def store_path() -> Path:
    raw = os.environ.get("QUANT_REPORTS_DB")
    return Path(raw) if raw else DEFAULT_DB


def _connect_ro(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='report'"
    ).fetchone()
    if has is None:
        conn.close()
        return None
    return conn


def _row(raw: tuple) -> dict[str, Any]:
    return {
        "trade_date": raw[0],
        "report_type": raw[1],
        "schema_version": raw[2],
        "data_as_of": raw[3],
        "has_data": bool(raw[4]),
        "disclaimer": DISCLAIMER,
        "content": json.loads(raw[6]),
        "markdown": raw[7],
        "generated_at": raw[8],
    }


def get_report(trade_date: str) -> dict[str, Any]:
    path = store_path()
    conn = _connect_ro(path)
    if conn is None:
        return {
            "trade_date": trade_date,
            "count": 0,
            "source": "missing",
            "store": str(path),
            "disclaimer": DISCLAIMER,
            "reports": [],
        }
    try:
        rows = conn.execute(
            f"SELECT {_COLS} FROM report WHERE trade_date=? ORDER BY report_type",
            (trade_date,),
        ).fetchall()
        return {
            "trade_date": trade_date,
            "count": len(rows),
            "source": "db",
            "store": str(path),
            "disclaimer": DISCLAIMER,
            "reports": [_row(r) for r in rows],
        }
    finally:
        conn.close()


def list_reports(
    report_type: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    path = store_path()
    conn = _connect_ro(path)
    if conn is None:
        return {
            "count": 0,
            "source": "missing",
            "store": str(path),
            "disclaimer": DISCLAIMER,
            "reports": [],
        }
    try:
        sql = f"SELECT {_COLS} FROM report"
        args: list[Any] = []
        if report_type:
            sql += " WHERE report_type=?"
            args.append(report_type)
        sql += " ORDER BY trade_date DESC, report_type"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        rows = conn.execute(sql, args).fetchall()
        return {
            "count": len(rows),
            "source": "db",
            "store": str(path),
            "disclaimer": DISCLAIMER,
            "reports": [_row(r) for r in rows],
        }
    finally:
        conn.close()
