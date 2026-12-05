"""量化系统后端 —— 最小可运行竖切 (T4)。
契约: contracts/openapi.yaml ; schema: contracts/db-schema.sql。
本切证明 data->api 主链路：建表 + 种子 + /health /market/daily /market/breadth。
"""
import os
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "contracts" / "db-schema.sql"
DB_PATH = os.environ.get("QUANT_DB", str(ROOT / "data" / "quant.db"))

app = FastAPI(title="Quant System API", version="0.1.0")


def conn():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    c = conn()
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    n = c.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
    if n == 0:
        # code, trade_date, open, high, low, close, pre_close, volume, amount, pct_chg, turnover, adj_factor, is_limit_up, is_limit_down, as_of
        rows = [
            ("600000.SH", "2026-12-04", 8.00, 8.10, 7.90, 8.05, 7.80, 1000000, 40000000, 3.21, 1.1, 1.0, 0, 0, "2026-12-04 15:30:00"),
            ("600001.SH", "2026-12-04", 10.0, 10.0, 10.0, 10.0, 9.09, 2000000, 20000000, 10.01, 2.0, 1.0, 1, 0, "2026-12-04 15:30:00"),
            ("000001.SZ", "2026-12-04", 12.5, 12.6, 11.6, 11.7, 12.50, 3000000, 35000000, -6.40, 1.5, 1.0, 0, 0, "2026-12-04 15:30:00"),
            ("000002.SZ", "2026-12-04", 20.0, 20.1, 18.0, 18.0, 20.00, 1500000, 27000000, -10.00, 3.0, 1.0, 0, 1, "2026-12-04 15:30:00"),
            ("300001.SZ", "2026-12-04", 30.0, 30.5, 29.0, 29.2, 29.50, 800000, 23000000, -1.02, 0.9, 1.0, 0, 0, "2026-12-04 15:30:00"),
            ("300002.SZ", "2026-12-04", 15.0, 15.6, 15.0, 15.6, 15.00, 900000, 14000000, 4.00, 1.2, 1.0, 0, 0, "2026-12-04 15:30:00"),
            ("002001.SZ", "2026-12-04", 25.0, 25.2, 24.0, 24.1, 24.50, 700000, 17000000, -1.63, 0.8, 1.0, 0, 0, "2026-12-04 15:30:00"),
            ("688001.SH", "2026-12-04", 60.0, 62.0, 59.0, 61.5, 59.00, 600000, 36000000, 4.24, 2.2, 1.0, 0, 0, "2026-12-04 15:30:00"),
        ]
        c.executemany(
            "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover,adj_factor,is_limit_up,is_limit_down,as_of)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    c.commit()
    c.close()


@app.on_event("startup")
def _startup():
    init_db()


@app.get("/health")
def health():
    c = conn()
    n = c.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
    c.close()
    return {"status": "ok", "db": DB_PATH, "stock_daily_rows": n}


@app.get("/market/daily")
def market_daily(code: str = Query(...), start: str | None = None, end: str | None = None):
    c = conn()
    sql = "SELECT code,trade_date,open,high,low,close,pre_close,pct_chg,volume,amount FROM stock_daily WHERE code=?"
    args = [code]
    if start:
        sql += " AND trade_date>=?"; args.append(start)
    if end:
        sql += " AND trade_date<=?"; args.append(end)
    sql += " ORDER BY trade_date"
    rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    c.close()
    if not rows:
        raise HTTPException(404, f"no data for {code}")
    return {"code": code, "count": len(rows), "rows": rows}


# 11 档涨跌分布；合计必须 = 样本数
BUCKETS = [("<=-10", None, -10), ("-10~-7", -10, -7), ("-7~-5", -7, -5), ("-5~-3", -5, -3),
           ("-3~-1", -3, -1), ("-1~1", -1, 1), ("1~3", 1, 3), ("3~5", 3, 5),
           ("5~7", 5, 7), ("7~10", 7, 10), (">=10", 10, None)]


@app.get("/market/breadth")
def market_breadth(date: str = Query(...)):
    c = conn()
    vals = [r[0] for r in c.execute("SELECT pct_chg FROM stock_daily WHERE trade_date=? AND pct_chg IS NOT NULL", (date,)).fetchall()]
    c.close()
    if not vals:
        raise HTTPException(404, f"no data for {date}")
    out = {}
    for name, lo, hi in BUCKETS:
        cnt = 0
        for v in vals:
            ok = True
            if lo is not None: ok = ok and (v >= lo)
            if hi is not None: ok = ok and (v < hi)
            if ok: cnt += 1
        out[name] = cnt
    return {"date": date, "sample": len(vals), "buckets": out, "sum_matches_sample": sum(out.values()) == len(vals)}
