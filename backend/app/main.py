"""FastAPI 应用：三接口 + /signals，按 contracts/openapi.yaml。"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from datetime import date as Date

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from . import alerts_api
from . import batch_api
from . import business
from . import db
from . import reports_api
from .auth import require_auth
from .buckets import BUCKETS, histogram
from . import risk_api
from . import signals_api

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    try:
        yield
    finally:
        db.close_all()


app = FastAPI(
    title="Quant System API",
    version="0.9.0",
    lifespan=lifespan,
    dependencies=[Depends(require_auth)],
)
app.include_router(risk_api.router)
app.include_router(batch_api.router)


@app.get("/health")
def health():
    return db.health()


@app.get("/market/daily")
def market_daily(
    code: str = Query(..., description="股票代码，如 600000.SH"),
    start: str | None = Query(None, description="起始日 YYYY-MM-DD"),
    end: str | None = Query(None, description="结束日 YYYY-MM-DD"),
    limit: int | None = Query(None, ge=1, le=10000, description="最多返回行数"),
    offset: int = Query(0, ge=0, description="跳过前 N 行"),
):
    if limit is None and offset:
        limit = 10000
    rows, total = db.daily_page(code, start, end, limit=limit, offset=offset)
    if total == 0:
        raise HTTPException(404, f"no data for {code}")
    return {
        "code": code, "count": len(rows), "total": total,
        "limit": limit, "offset": offset,
        "source": db.SOURCE, "rows": rows,
    }


@app.get("/market/latest-trade-date")
def market_latest_trade_date():
    return db.latest_trade_date()


@app.get("/market/breadth")
def market_breadth(date: str = Query(..., description="交易日 YYYY-MM-DD")):
    all_vals = db.pct_chg_values(date)
    vals = [v for v in all_vals if v is not None]
    if not vals:
        raise HTTPException(404, f"no data for {date}")
    buckets = histogram(vals)
    up_count = sum(1 for v in vals if v > 0)
    down_count = sum(1 for v in vals if v < 0)
    flat_count = sum(1 for v in vals if v == 0)
    null_count = len(all_vals) - len(vals)
    return {
        "date": date,
        "sample": len(vals),
        "source": db.SOURCE,
        "buckets": buckets,
        "sum_matches_sample": sum(buckets.values()) == len(vals),
        # 真实涨跌家数（口径：>0 / <0 / =0），与 11 档分档互不影响。
        # 自洽：up_count + down_count + flat_count == sample；
        # 再加 null_count（pct_chg IS NULL）== 当日全部行数。
        "up_count": up_count,
        "down_count": down_count,
        "flat_count": flat_count,
        "null_count": null_count,
    }


# ---------------------------------------------------------------- /signals
class SignalRunRequest(BaseModel):
    """POST /signals/{id}/run 请求体：date 必填，params 可选覆盖信号默认参数。"""

    date: str = Field(..., description="as-of 交易日 YYYY-MM-DD")
    params: dict = Field(default_factory=dict, description="信号参数覆盖")

    @field_validator("date")
    @classmethod
    def _valid_date(cls, v: str) -> str:
        try:
            Date.fromisoformat(v)
        except ValueError as exc:
            raise ValueError("date 必须是 YYYY-MM-DD") from exc
        return v


def _signal_db() -> str:
    """信号计算用的 canonical SQLite 库（只读）。"""
    path = os.environ.get("QUANT_SOURCE_DB") or str(db.SOURCE_SQLITE)
    if not os.path.exists(path):
        raise HTTPException(503, f"signal source db not found: {path}")
    return path


def _aux_db() -> str | None:
    """可选补充库（ST/行业），与 signals.runner --aux-db 同义。"""
    path = os.environ.get("QUANT_AUX_DB")
    return path if path and os.path.exists(path) else None


@app.get("/signals")
def signals_list():
    # 契约：列表；前端 T8 按 Signal[] 消费，故返回裸数组。
    return signals_api.list_signals()


@app.post("/signals/{id}/run")
def signals_run(id: str, body: SignalRunRequest):
    try:
        data = signals_api.run_signal(
            id,
            body.date,
            overrides=body.params,
            db_path=_signal_db(),
            aux_db=_aux_db(),
        )
    except signals_api.UnknownSignal:
        raise HTTPException(404, f"unknown signal: {id}")
    except signals_api.SignalError as exc:
        raise HTTPException(422, f"signal error: {exc}")
    return data


# ---------------------------------------------------------------- /alerts
@app.get("/alerts")
def alerts_list(
    date: str | None = Query(None, description="交易日 YYYY-MM-DD（收盘后批量评估日）"),
    start: str | None = Query(None, description="起始日 YYYY-MM-DD"),
    end: str | None = Query(None, description="结束日 YYYY-MM-DD"),
    rule_id: str | None = Query(None, description="规则 id 过滤"),
    symbol: str | None = Query(None, description="股票代码过滤"),
    limit: int | None = Query(None, ge=1, le=5000, description="最多返回条数"),
):
    # 契约 v0.3：收盘后批量预警结果，可按日期过滤；响应 schema 待升契约。
    for name, value in (("date", date), ("start", start), ("end", end)):
        if value is not None:
            try:
                Date.fromisoformat(value)
            except ValueError:
                raise HTTPException(422, f"{name} 必须是 YYYY-MM-DD")
    return alerts_api.list_alerts(
        date=date, start=start, end=end, rule_id=rule_id, symbol=symbol, limit=limit
    )


# ---------------------------------------------------------------- /reports
@app.get("/reports")
def reports_list(
    report_type: str | None = Query(None, description="daily_review | research"),
    limit: int | None = Query(None, ge=1, le=5000, description="最多返回条数"),
):
    # 契约 v0.6：读 alerts.reports 落库结果，不在请求时重算。
    if report_type is not None and report_type not in ("daily_review", "research"):
        raise HTTPException(422, "report_type 必须是 daily_review 或 research")
    return reports_api.list_reports(report_type=report_type, limit=limit)


@app.get("/reports/{date}")
def reports_get(date: str):
    # 契约 v0.6：某交易日已落库的报告（按 report_type 排序）；无记录时 count=0。
    try:
        Date.fromisoformat(date)
    except ValueError:
        raise HTTPException(422, "date 必须是 YYYY-MM-DD")
    return reports_api.get_report(date)


# ---------------------------------------------------------------- /backtest
class BacktestRunRequest(BaseModel):
    """POST /backtest/runs 请求体：只接受已算好的 metrics 落库，不真跑回测。"""

    signal_id: str = Field(..., description="信号 id")
    params: dict = Field(default_factory=dict, description="信号参数快照")
    data_version: str = Field(..., description="数据版本指纹（DataStore.version 的 sha256 等）")
    metrics: dict = Field(..., description="engine.report run.json 的 metrics 字段")


def _business_db() -> str | None:
    """业务库路径；None 表示用 paper.store 默认路径（QUANT_BUSINESS_DB/data/paper.db）。"""
    return os.environ.get("QUANT_BUSINESS_DB") or None


@app.post("/backtest/runs")
def backtest_create(body: BacktestRunRequest):
    return business.create_backtest_run(
        body.signal_id, body.params, body.data_version, body.metrics,
        db_path=_business_db(),
    )


@app.get("/backtest/runs/{runId}")
def backtest_get(runId: str):
    try:
        return business.get_backtest_run(runId, db_path=_business_db())
    except business.RunNotFound:
        raise HTTPException(404, f"unknown run: {runId}")


# ---------------------------------------------------------------- /paper
@app.get("/paper/accounts/{id}/orders")
def paper_account_orders(id: str):
    try:
        return business.account_orders(id, db_path=_business_db())
    except business.UnknownAccount:
        raise HTTPException(404, f"unknown account: {id}")


@app.get("/paper/accounts/{id}/pnl")
def paper_account_pnl(
    id: str,
    date: str | None = Query(None, description="估值日 YYYY-MM-DD，缺省取最新交易日"),
):
    if date is not None:
        try:
            Date.fromisoformat(date)
        except ValueError:
            raise HTTPException(422, "date 必须是 YYYY-MM-DD")
    latest = db.latest_trade_date()
    as_of = date or latest["trade_date"]
    if as_of is None:
        raise HTTPException(503, "行情库无数据，无法估值")
    try:
        codes = business.account_codes(id, db_path=_business_db())
    except business.UnknownAccount:
        raise HTTPException(404, f"unknown account: {id}")
    closes = db.latest_closes(codes, as_of)
    try:
        return business.account_pnl(id, as_of, closes, db_path=_business_db())
    except business.UnknownAccount:
        raise HTTPException(404, f"unknown account: {id}")
