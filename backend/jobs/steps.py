"""收盘后三步：信号 → 预警 → 报告（复用现有实现，不重写业务逻辑）。

- 信号：``backend.app.signals_api.run_signal``，与 ``POST /signals/{id}/run`` 同源。
  只计算不落库，因此天然幂等；命中摘要写入 ``batch_run.detail_json``，并通过
  ``StepContext.signal_runs`` 传给报告步复用（同一次批量不重复算两遍信号）。
- 预警：``alerts.runner`` 的 ``run`` 子命令，落 ``alert`` 表（主键去重、upsert）。
  当日已有预警（例如 close-pipeline 15:30 已跑过）时安全跳过，不重复写。
- 报告：``alerts.report_runner.build_and_store``，``report`` 表主键
  ``(trade_date, report_type)``，同日重跑覆盖同一行。
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_REPORT_TYPE = "daily_review"


@dataclass
class StepContext:
    trade_date: str
    canonical_db: Path
    alerts_db: Path
    reports_db: Path
    aux_db: Path | None
    force: bool = False
    # 信号步的计算结果，供报告步复用；为空时报告步自行按注册表现算。
    signal_runs: list[dict[str, Any]] | None = None


def _alert_rows(trade_date: str, alerts_db: Path) -> int:
    """只读统计当日预警行数；库/表不存在返回 0。"""
    import sqlite3

    if not alerts_db.is_file():
        return 0
    conn = sqlite3.connect(f"file:{alerts_db.resolve().as_posix()}?mode=ro", uri=True)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alert'"
        ).fetchone()
        if has is None:
            return 0
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM alert WHERE trade_date=?", (trade_date,)
            ).fetchone()[0]
        )
    finally:
        conn.close()


def step_signal(ctx: StepContext) -> dict[str, Any]:
    from backend.app import signals_api

    summaries: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for item in signals_api.list_signals():
        signal_id = item["id"]
        run = signals_api.run_signal(
            signal_id,
            ctx.trade_date,
            db_path=ctx.canonical_db,
            aux_db=ctx.aux_db,
        )
        summary = {
            "signal_id": signal_id,
            "status": run.get("status"),
            "count": int(run.get("count") or 0),
        }
        summaries.append(summary)
        runs.append({
            "signal_id": signal_id,
            "status": run.get("status"),
            "codes": [hit.get("code") for hit in run.get("results") or []],
            "count": summary["count"],
            "error": None,
        })
    ctx.signal_runs = runs
    return {
        "signals": summaries,
        "total_hits": sum(s["count"] for s in summaries),
    }


def step_alert(ctx: StepContext) -> dict[str, Any]:
    existing = _alert_rows(ctx.trade_date, ctx.alerts_db)
    if existing and not ctx.force:
        return {
            "skipped": True,
            "reason": "alerts already exist for trade_date",
            "existing_rows": existing,
        }

    from alerts import runner as alerts_runner

    argv = [
        "run",
        "--date", ctx.trade_date,
        "--db", str(ctx.canonical_db),
        "--out", str(ctx.alerts_db),
    ]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = alerts_runner.main(argv)
    if code != 0:
        raise RuntimeError(f"alerts.runner exited {code}: {buf.getvalue()[-800:]}")
    return {
        "skipped": False,
        "rows": _alert_rows(ctx.trade_date, ctx.alerts_db),
        "output_tail": buf.getvalue()[-400:],
    }


def step_report(ctx: StepContext) -> dict[str, Any]:
    from alerts.reports import build_and_store

    signal_runs = ctx.signal_runs
    stored = build_and_store(
        ctx.trade_date,
        ctx.canonical_db,
        report_type=DEFAULT_REPORT_TYPE,
        alerts_db=ctx.alerts_db,
        out_db=ctx.reports_db,
        include_signals=signal_runs is None,
        signal_runs=signal_runs,
    )
    return {
        "report_type": stored["report_type"],
        "generated_at": stored["generated_at"],
        "has_data": bool(stored["content"].get("has_data")),
        "signals_reused": signal_runs is not None,
    }


StepFn = Callable[[StepContext], dict[str, Any]]

DEFAULT_STEPS: tuple[tuple[str, StepFn], ...] = (
    ("signal", step_signal),
    ("alert", step_alert),
    ("report", step_report),
)


def resolve_canonical_db(explicit: str | None = None) -> Path:
    raw = explicit or os.environ.get("QUANT_SOURCE_DB")
    return Path(raw) if raw else ROOT / "data" / "quant.db"


def resolve_alerts_db(explicit: str | None = None) -> Path:
    raw = explicit or os.environ.get("QUANT_ALERTS_DB")
    return Path(raw) if raw else ROOT / "data" / "alerts.sqlite"


def resolve_reports_db(explicit: str | None = None) -> Path:
    raw = explicit or os.environ.get("QUANT_REPORTS_DB")
    return Path(raw) if raw else ROOT / "data" / "reports.sqlite"


def resolve_aux_db(explicit: str | None = None) -> Path | None:
    raw = explicit or os.environ.get("QUANT_AUX_DB")
    return Path(raw) if raw else None


__all__ = [
    "DEFAULT_REPORT_TYPE",
    "DEFAULT_STEPS",
    "StepContext",
    "resolve_alerts_db",
    "resolve_aux_db",
    "resolve_canonical_db",
    "resolve_reports_db",
    "step_alert",
    "step_report",
    "step_signal",
]
