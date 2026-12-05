"""FastAPI 应用：三接口按 contracts/openapi.yaml。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query

from . import db
from .buckets import BUCKETS, histogram

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    yield


app = FastAPI(title="Quant System API", version="0.1.0", lifespan=lifespan)


@app.get("/health")
def health():
    return db.health()


@app.get("/market/daily")
def market_daily(
    code: str = Query(..., description="股票代码，如 600000.SH"),
    start: str | None = Query(None, description="起始日 YYYY-MM-DD"),
    end: str | None = Query(None, description="结束日 YYYY-MM-DD"),
):
    rows = db.daily(code, start, end)
    if not rows:
        raise HTTPException(404, f"no data for {code}")
    return {"code": code, "count": len(rows), "source": db.SOURCE, "rows": rows}


@app.get("/market/breadth")
def market_breadth(date: str = Query(..., description="交易日 YYYY-MM-DD")):
    vals = db.pct_chgs(date)
    if not vals:
        raise HTTPException(404, f"no data for {date}")
    buckets = histogram(vals)
    return {
        "date": date,
        "sample": len(vals),
        "source": db.SOURCE,
        "buckets": buckets,
        "sum_matches_sample": sum(buckets.values()) == len(vals),
    }
