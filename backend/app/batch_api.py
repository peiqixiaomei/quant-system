"""``/batch`` 接口：查询运行记录 + 触发收盘后批量（契约 v0.9）。"""
from __future__ import annotations

from datetime import date as Date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from backend.jobs import run_daily
from backend.jobs import steps as step_mod
from backend.jobs.store import KINDS, read_runs

router = APIRouter(prefix="/batch", tags=["batch"])


class BatchRunRequest(BaseModel):
    trade_date: str = Field(..., description="目标交易日 YYYY-MM-DD")
    force: bool = Field(False, description="强制重跑已成功步骤（留痕 forced=true）")

    @field_validator("trade_date")
    @classmethod
    def _valid_date(cls, value: str) -> str:
        try:
            Date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("trade_date 必须是 YYYY-MM-DD") from exc
        return value


@router.get("/runs")
def list_batch_runs(
    trade_date: str | None = Query(None, description="按交易日过滤 YYYY-MM-DD"),
    kind: str | None = Query(None, description="signal | alert | report"),
    limit: int | None = Query(None, ge=1, le=5000),
):
    if trade_date is not None:
        try:
            Date.fromisoformat(trade_date)
        except ValueError:
            raise HTTPException(422, "trade_date 必须是 YYYY-MM-DD")
    if kind is not None and kind not in KINDS:
        raise HTTPException(422, "kind 必须是 signal / alert / report")
    runs = read_runs(trade_date=trade_date, kind=kind, limit=limit)
    return {"count": len(runs), "runs": runs}


@router.post("/run")
def trigger_batch_run(body: BatchRunRequest):
    canonical = step_mod.resolve_canonical_db()
    if not canonical.is_file():
        raise HTTPException(503, f"canonical database missing: {canonical}")
    ctx = step_mod.StepContext(
        trade_date=body.trade_date,
        canonical_db=canonical,
        alerts_db=step_mod.resolve_alerts_db(),
        reports_db=step_mod.resolve_reports_db(),
        aux_db=step_mod.resolve_aux_db(),
        force=body.force,
    )
    outcomes = run_daily.run_batch(body.trade_date, force=body.force, ctx=ctx)
    return {
        "trade_date": body.trade_date,
        "ok": not any(o.status == "failed" for o in outcomes),
        "steps": [o.as_dict() for o in outcomes],
    }
