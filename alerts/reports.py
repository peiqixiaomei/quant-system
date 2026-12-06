"""报告落库与构建入口（CLI 与后端共用同一实现）。

- 表 ``report``：主键 ``(trade_date, report_type)``，同日重跑 upsert 覆盖同一条记录；
  ``content_json`` 为确定性内容（不含时间戳），``generated_at`` 独立成列，
  不进入内容，保证同输入同输出可逐字节对比。
- 取数：canonical 库只读打开，``Dataset`` 以 ``end=trade_date`` 载入（物理上不含未来行）；
  ``limit_up_pool`` 只读当日行；预警优先读 ``alert`` 表当日结果，缺失时用 ``run_day`` 现算；
  信号读 ``signal_result``，缺失时按注册表现跑（均为只读、确定性）。
- 回放统计直接调用 ``alerts/replay.py``（PR #14 的按日聚类口径），本模块不重算 t。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from alerts.base import DISCLAIMER
from alerts.context import Dataset
from alerts.engine import DayResult
from alerts.report import REPORT_TYPES, build_report, canonical_json, render_markdown
from alerts.replay import replay

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = Path(__file__).resolve().parent / "reports_schema.sql"
DEFAULT_DB = ROOT / "data" / "reports.sqlite"
DEFAULT_ALERTS_DB = ROOT / "data" / "alerts.sqlite"


def reports_path() -> Path:
    raw = os.environ.get("QUANT_REPORTS_DB")
    return Path(raw) if raw else DEFAULT_DB


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ 取数
def _read_only(path: str | Path) -> sqlite3.Connection | None:
    p = Path(path)
    if not p.is_file():
        return None
    return sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def load_pool_rows(db_path: str | Path, trade_date: str) -> list[dict[str, Any]]:
    conn = _read_only(db_path)
    if conn is None:
        return []
    try:
        if not _has_table(conn, "limit_up_pool"):
            return []
        cur = conn.execute(
            "SELECT code, limit_type, board_count, first_time, last_time"
            " FROM limit_up_pool WHERE trade_date=? ORDER BY code",
            (trade_date,),
        )
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def load_market_pool_size(db_path: str | Path) -> int | None:
    """库内股票池大小（``stock_meta`` 代码按换代码映射去重）；缺失/为空返回 None。

    只读计数，与 ``engine.report.market_pool_codes`` 共用同一实现，保证 engine
    与 alerts 两侧的全量判据分母口径一致。
    """
    from engine.report import market_pool_codes

    return market_pool_codes(db_path)


def load_market_pool_covered(db_path: str | Path) -> int | None:
    """库内已有日线的代码数（``stock_daily`` 全表，只读，按换代码映射去重）。

    覆盖判据的分子，与 ``load_market_pool_size``（分母）同口径：回答「这个库回填
    完了没有」，不按 ``trade_date`` 截断。库/表缺失时返回 None，调用方回退到
    ``Dataset`` 的 as-of 计数。

    与分母一样按 ``canonical_symbol`` 折叠换代码（300114.SZ -> 302132.SZ）；若这里
    仍用 ``COUNT(DISTINCT code)``，分子会比映射后的分母多 1，覆盖率被 cap 成 100%。
    """
    from data.security_map import canonical_symbol

    conn = _read_only(db_path)
    if conn is None:
        return None
    try:
        if not _has_table(conn, "stock_daily"):
            return None
        codes = [str(row[0]) for row in conn.execute("SELECT DISTINCT code FROM stock_daily")]
        return len({canonical_symbol(code) for code in codes}) or None
    finally:
        conn.close()


def load_alert_day(alerts_db: str | Path, trade_date: str) -> DayResult | None:
    """读预警库当日结果；库/表缺失或当日无行时返回 None（调用方改走 run_day）。"""
    conn = _read_only(alerts_db)
    if conn is None:
        return None
    try:
        if not _has_table(conn, "alert"):
            return None
        cur = conn.execute(
            "SELECT rule_id, rule_version, trade_date, symbol, severity, evidence_key,"
            " reason, evidence_json FROM alert WHERE trade_date=?"
            " ORDER BY rule_id, symbol, evidence_key",
            (trade_date,),
        )
        rows = cur.fetchall()
        if not rows:
            return None
        from alerts.base import Alert

        alerts = [
            Alert(
                rule_id=r[0],
                rule_version=r[1],
                trade_date=str(r[2])[:10],
                symbol=r[3],
                severity=r[4],
                evidence_key=r[5],
                reason=r[6],
                evidence=json.loads(r[7]) if r[7] else {},
            )
            for r in rows
        ]
        return DayResult(trade_date=trade_date, alerts=alerts)
    finally:
        conn.close()


def load_signal_runs(
    db_path: str | Path, trade_date: str, compute: bool = True
) -> list[dict[str, Any]] | None:
    """当日信号结果：先读 signal_result；缺失时（compute=True）按注册表现跑。

    返回 None 表示既没有落库结果、也不允许现算，报告标注「未提供」。
    """
    conn = _read_only(db_path)
    if conn is not None:
        try:
            if _has_table(conn, "signal_result"):
                cur = conn.execute(
                    "SELECT signal_id, status, code FROM signal_result WHERE trade_date=?"
                    " ORDER BY signal_id, code",
                    (trade_date,),
                )
                rows = cur.fetchall()
                if rows:
                    by_sig: dict[str, dict[str, Any]] = {}
                    for sid, status, code in rows:
                        item = by_sig.setdefault(
                            sid, {"signal_id": sid, "status": status, "codes": []}
                        )
                        item["codes"].append(code)
                    out = []
                    for sid in sorted(by_sig):
                        item = by_sig[sid]
                        item["count"] = len(item["codes"])
                        out.append(item)
                    return out
        finally:
            conn.close()
    if not compute:
        return None
    return _compute_signals(db_path, trade_date)


def _compute_signals(db_path: str | Path, trade_date: str) -> list[dict[str, Any]]:
    from signals.registry import all_signals, get
    from signals.view import open_view

    out: list[dict[str, Any]] = []
    for sid in sorted(all_signals()):
        try:
            view = open_view(db_path, trade_date)
            try:
                run = get(sid).run(view, trade_date, {})
            finally:
                view.conn.close()
            out.append(
                {
                    "signal_id": sid,
                    "status": run.status,
                    "codes": [r.code for r in run.results],
                    "count": len(run.results),
                    "error": None,
                }
            )
        except Exception as exc:  # noqa: BLE001 - 单信号失败不影响报告
            out.append(
                {
                    "signal_id": sid,
                    "status": "error",
                    "codes": [],
                    "count": 0,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return out


def replay_window(
    dataset: Dataset, trade_date: str, replay_start: str | None
) -> tuple[str, dict[str, Any]]:
    """回放窗口：默认取 dataset 内 trade_date 及之前的全部交易日（确定性，写入报告）。

    ``Dataset`` 已按 ``end=trade_date`` 载入，物理上不含未来行；窗口显式写进报告，
    便于读者对照 ``alerts/replay.py`` 复算。
    """
    prior = [d for d in dataset.calendar if d <= trade_date]
    start = replay_start or (prior[0] if prior else trade_date)
    days = [d for d in dataset.calendar if start <= d <= trade_date]
    return start, {
        "start": days[0] if days else start,
        # 当日无数据时窗口末端落到库内最后一个交易日，避免声称覆盖到 trade_date。
        "end": days[-1] if days else trade_date,
        "trading_days": len(days),
    }


# ------------------------------------------------------------------ 构建
def build_and_store(
    trade_date: str,
    db_path: str | Path,
    report_type: str = "daily_review",
    alerts_db: str | Path | None = None,
    out_db: str | Path | None = None,
    replay_start: str | None = None,
    include_signals: bool = True,
    include_replay: bool = True,
) -> dict[str, Any]:
    """构建一份报告并落库（幂等）。返回落库行（含 content/markdown/generated_at）。"""
    if report_type not in REPORT_TYPES:
        raise ValueError(f"未知报告类型 {report_type!r}，可选 {REPORT_TYPES}")
    dataset = Dataset.from_sqlite(db_path, end=trade_date)
    alerts_path = Path(alerts_db) if alerts_db else Path(
        os.environ.get("QUANT_ALERTS_DB") or DEFAULT_ALERTS_DB
    )
    day = load_alert_day(alerts_path, trade_date)
    signals = load_signal_runs(db_path, trade_date) if include_signals else None
    market_pool_size = load_market_pool_size(db_path)
    market_pool_covered = load_market_pool_covered(db_path)

    if report_type == "daily_review":
        content = build_report(
            report_type,
            dataset,
            trade_date,
            day_result=day,
            signal_runs=signals,
            pool_rows=load_pool_rows(db_path, trade_date),
            market_pool_size=market_pool_size,
            market_pool_covered=market_pool_covered,
        )
    else:
        table = None
        window = None
        # 当日无行情时没有可归因的触发，跳过回放（避免整窗重算）。
        has_day_data = trade_date in set(dataset.calendar)
        if include_replay and has_day_data:
            start, window = replay_window(dataset, trade_date, replay_start)
            _, table = replay(dataset, start, trade_date)
        content = build_report(
            report_type,
            dataset,
            trade_date,
            day_result=day,
            replay_table=table,
            replay_window=window,
            market_pool_size=market_pool_size,
            market_pool_covered=market_pool_covered,
        )
    markdown = render_markdown(content)
    return store_report(
        trade_date, report_type, content, markdown, out_db=out_db or reports_path()
    )


# ------------------------------------------------------------------ 落库
def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else reports_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def store_report(
    trade_date: str,
    report_type: str,
    content: dict[str, Any],
    markdown: str,
    out_db: str | Path | None = None,
) -> dict[str, Any]:
    """同 (trade_date, report_type) upsert，同日重跑只留一行。"""
    content_json = canonical_json(content)
    generated_at = _now()
    conn = connect(out_db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO report (trade_date, report_type, schema_version, data_as_of,"
                " has_data, disclaimer, content_json, markdown, generated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(trade_date, report_type) DO UPDATE SET"
                " schema_version=excluded.schema_version, data_as_of=excluded.data_as_of,"
                " has_data=excluded.has_data, disclaimer=excluded.disclaimer,"
                " content_json=excluded.content_json, markdown=excluded.markdown,"
                " generated_at=excluded.generated_at",
                (
                    trade_date,
                    report_type,
                    str(content.get("schema_version", "")),
                    str(content.get("data_as_of", trade_date)),
                    1 if content.get("has_data") else 0,
                    str(content.get("disclaimer", DISCLAIMER)),
                    content_json,
                    markdown,
                    generated_at,
                ),
            )
    finally:
        conn.close()
    return {
        "trade_date": trade_date,
        "report_type": report_type,
        "generated_at": generated_at,
        "content": content,
        "markdown": markdown,
    }


def _row_to_report(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "trade_date": row[0],
        "report_type": row[1],
        "schema_version": row[2],
        "data_as_of": row[3],
        "has_data": bool(row[4]),
        "disclaimer": row[5],
        "content": json.loads(row[6]),
        "markdown": row[7],
        "generated_at": row[8],
    }


_COLS = (
    "trade_date, report_type, schema_version, data_as_of, has_data, disclaimer,"
    " content_json, markdown, generated_at"
)


def get_report(trade_date: str, out_db: str | Path | None = None) -> dict[str, Any] | None:
    conn = connect(out_db)
    try:
        rows = conn.execute(
            f"SELECT {_COLS} FROM report WHERE trade_date=? ORDER BY report_type",
            (trade_date,),
        ).fetchall()
        if not rows:
            return None
        items = [_row_to_report(r) for r in rows]
        return {
            "trade_date": trade_date,
            "count": len(items),
            "disclaimer": DISCLAIMER,
            "reports": items,
        }
    finally:
        conn.close()


def list_reports(
    report_type: str | None = None,
    limit: int | None = None,
    out_db: str | Path | None = None,
) -> dict[str, Any]:
    conn = connect(out_db)
    try:
        sql = (
            f"SELECT {_COLS} FROM report"
            + (" WHERE report_type=?" if report_type else "")
            + " ORDER BY trade_date DESC, report_type"
        )
        args: list[Any] = [report_type] if report_type else []
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        items = [_row_to_report(r) for r in conn.execute(sql, args).fetchall()]
        return {
            "count": len(items),
            "disclaimer": DISCLAIMER,
            "reports": items,
        }
    finally:
        conn.close()


__all__ = [
    "DEFAULT_DB",
    "build_and_store",
    "connect",
    "get_report",
    "list_reports",
    "load_alert_day",
    "load_market_pool_covered",
    "load_market_pool_size",
    "load_pool_rows",
    "load_signal_runs",
    "reports_path",
    "store_report",
]

if __name__ == "__main__":  # pragma: no cover - 便捷入口
    sys.exit("请使用 python -m alerts.report_runner")
