"""收盘后批量调度入口（外部 CLI 优先，进程内 APScheduler 可选）。

用法::

    python -m backend.jobs.run_daily --trade-date 2026-12-04
    python -m backend.jobs.run_daily --trade-date 2026-12-04 --dry-run
    python -m backend.jobs.run_daily --trade-date 2026-12-04 --force
    python -m backend.jobs.run_daily --in-process          # APScheduler（默认关）

串行执行 signal → alert → report；前一步失败时后续步骤不跑。
退出码：0 全部成功或安全跳过；1 任一步失败；2 参数/配置错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date as Date
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.jobs import steps as step_mod  # noqa: E402
from backend.jobs.store import BatchStore, SUCCESS  # noqa: E402


@dataclass
class StepOutcome:
    kind: str
    status: str  # success | skipped | failed
    attempt: int
    detail: dict[str, Any] | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "status": self.status,
            "attempt": self.attempt,
            "detail": self.detail,
            "error": self.error,
        }


def _read_existing_ro(business_db: Path, trade_date: str) -> dict[str, dict[str, Any]]:
    """只读读取 batch_run 状态；库不存在时不创建、不写盘。"""
    if not business_db.is_file():
        return {}
    conn = sqlite3.connect(f"file:{business_db.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='batch_run'"
        ).fetchone()
        if has is None:
            return {}
        rows = conn.execute(
            "SELECT run_id, kind, trade_date, status, attempt, forced, skip_count,"
            " error FROM batch_run WHERE trade_date=?",
            (trade_date,),
        ).fetchall()
        return {str(r["kind"]): dict(r) for r in rows}
    finally:
        conn.close()


def _business_db_path(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    from paper.store import default_path

    return default_path()


def plan(
    trade_date: str,
    existing: dict[str, dict[str, Any]],
    force: bool,
) -> list[dict[str, Any]]:
    """干跑判定：只输出将执行/跳过的步骤与原因。"""
    out = []
    for kind, _fn in step_mod.DEFAULT_STEPS:
        record = existing.get(kind)
        if record and record.get("status") == SUCCESS and not force:
            action, reason = "skip", "already success"
        elif record and record.get("status") == "failed":
            action, reason = "run", f"retry failed (attempt {record.get('attempt')})"
        else:
            action, reason = "run", "no successful run"
        if action == "run" and kind == "alert" and not force:
            reason += "; existing alerts will be detected at runtime"
        out.append(
            {
                "kind": kind,
                "action": action,
                "reason": reason,
                "previous_status": record.get("status") if record else None,
                "previous_attempt": record.get("attempt") if record else 0,
            }
        )
    return out


def run_batch(
    trade_date: str,
    *,
    force: bool = False,
    steps: Sequence[tuple[str, Any]] | None = None,
    ctx: step_mod.StepContext | None = None,
    store: BatchStore | None = None,
) -> list[StepOutcome]:
    """串行执行；返回逐步结果。失败即停止，后续步骤不执行。"""
    ctx = ctx or step_mod.StepContext(
        trade_date=trade_date,
        canonical_db=step_mod.resolve_canonical_db(),
        alerts_db=step_mod.resolve_alerts_db(),
        reports_db=step_mod.resolve_reports_db(),
        aux_db=step_mod.resolve_aux_db(),
        force=force,
    )
    steps = tuple(steps or step_mod.DEFAULT_STEPS)
    own_store = store is None
    store = store or BatchStore()
    outcomes: list[StepOutcome] = []
    try:
        for kind, fn in steps:
            claim = store.claim(trade_date, kind, force=force)
            if not claim.should_run:
                outcomes.append(
                    StepOutcome(
                        kind=kind,
                        status="skipped",
                        attempt=claim.attempt,
                        detail={"reason": claim.reason,
                                "skip_count": claim.record.get("skip_count")},
                    )
                )
                continue
            try:
                detail = fn(ctx)
            except Exception as exc:  # noqa: BLE001 - 记录后停止后续步骤
                error = f"{type(exc).__name__}: {exc}"
                record = store.mark_failed(claim.run_id, error)
                outcomes.append(
                    StepOutcome(
                        kind=kind,
                        status="failed",
                        attempt=int(record["attempt"]),
                        error=record["error"],
                    )
                )
                break
            record = store.mark_success(claim.run_id, detail)
            outcomes.append(
                StepOutcome(
                    kind=kind,
                    status="success",
                    attempt=int(record["attempt"]),
                    detail=detail,
                )
            )
    finally:
        if own_store:
            store.close()
    return outcomes


def _valid_date(value: str) -> str:
    try:
        return Date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("trade-date 必须是 YYYY-MM-DD") from exc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="收盘后批量调度：signal -> alert -> report（串行、幂等）"
    )
    p.add_argument("--trade-date", type=_valid_date, default=None,
                   help="目标交易日 YYYY-MM-DD；--in-process 时可选")
    p.add_argument("--dry-run", action="store_true", help="只打印计划，不落数")
    p.add_argument("--force", action="store_true", help="强制重跑已成功步骤并留痕")
    p.add_argument("--in-process", action="store_true",
                   help="使用 APScheduler 进程内调度（默认关闭）")
    p.add_argument("--at", default=None, help="进程内调度时间 HH:MM（默认 15:30）")
    p.add_argument("--canonical-db", default=None)
    p.add_argument("--business-db", default=None)
    p.add_argument("--alerts-db", default=None)
    p.add_argument("--reports-db", default=None)
    p.add_argument("--aux-db", default=None)
    return p


def _run_once(args: argparse.Namespace) -> int:
    canonical = step_mod.resolve_canonical_db(args.canonical_db)
    business = _business_db_path(args.business_db)
    alerts_db = step_mod.resolve_alerts_db(args.alerts_db)
    reports_db = step_mod.resolve_reports_db(args.reports_db)
    aux_db = step_mod.resolve_aux_db(args.aux_db)

    if not canonical.is_file():
        print(f"canonical database missing: {canonical}", file=sys.stderr)
        return 2

    if args.dry_run:
        existing = _read_existing_ro(business, args.trade_date)
        payload = {
            "trade_date": args.trade_date,
            "dry_run": True,
            "force": bool(args.force),
            "canonical_db": str(canonical),
            "business_db": str(business),
            "alerts_db": str(alerts_db),
            "reports_db": str(reports_db),
            "steps": plan(args.trade_date, existing, args.force),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    ctx = step_mod.StepContext(
        trade_date=args.trade_date,
        canonical_db=canonical,
        alerts_db=alerts_db,
        reports_db=reports_db,
        aux_db=aux_db,
        force=bool(args.force),
    )
    outcomes = run_batch(args.trade_date, force=bool(args.force), ctx=ctx)
    failed = [o for o in outcomes if o.status == "failed"]
    payload = {
        "trade_date": args.trade_date,
        "force": bool(args.force),
        "ok": not failed,
        "steps": [o.as_dict() for o in outcomes],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if failed else 0


def _run_in_process(args: argparse.Namespace) -> int:
    at = args.at or os.environ.get("QUANT_CLOSE_TIME") or "15:30"
    try:
        hour_s, minute_s = at.split(":", 1)
        hour, minute = int(hour_s), int(minute_s)
    except ValueError:
        print(f"invalid --at {at!r} (expected HH:MM)", file=sys.stderr)
        return 2

    if args.dry_run:
        print(json.dumps(
            {
                "in_process": True,
                "dry_run": True,
                "cron": f"{hour:02d}:{minute:02d} mon-fri",
                "trade_date": args.trade_date,
            },
            ensure_ascii=False,
            indent=2,
        ))
        return 0

    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
        from apscheduler.triggers.cron import CronTrigger
    except ImportError:
        print(
            "--in-process 需要可选依赖 apscheduler；"
            "请 pip install 'apscheduler>=3.10,<4'，或改用默认外部 CLI",
            file=sys.stderr,
        )
        return 2

    scheduler = BlockingScheduler(timezone="Asia/Shanghai")

    def job() -> None:
        trade_date = args.trade_date or _latest_trade_date(
            step_mod.resolve_canonical_db(args.canonical_db)
        )
        if not trade_date:
            print("in-process: no trade_date available", file=sys.stderr)
            return
        sub = argparse.Namespace(**vars(args))
        sub.trade_date = trade_date
        code = _run_once(sub)
        if code != 0:
            print(f"in-process batch failed: {trade_date} exit={code}", file=sys.stderr)

    scheduler.add_job(job, CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute))
    print(
        f"in-process scheduler started: weekdays {hour:02d}:{minute:02d} Asia/Shanghai",
        file=sys.stderr,
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass
    return 0


def _latest_trade_date(canonical: Path) -> str | None:
    if not canonical.is_file():
        return None
    conn = sqlite3.connect(f"file:{canonical.resolve().as_posix()}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT MAX(trade_date) FROM stock_daily").fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row or row[0] is None:
        return None
    return str(row[0])[:10]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.in_process:
        return _run_in_process(args)
    if not args.trade_date:
        print("--trade-date 必填（或使用 --in-process）", file=sys.stderr)
        return 2
    return _run_once(args)


if __name__ == "__main__":
    raise SystemExit(main())
