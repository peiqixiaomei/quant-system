"""T5 历史行情全量重采（Baostock 前复权 adjustflag=2）。

口径（全部对齐 contracts/ 与 T3）：
- OHLC：Baostock 前复权（adjustflag=2），基准为最新日。
- volume：Baostock 原生单位=股，不再 ×100。
- pre_close：源 preclose；缺失时用同股上一交易日 close（仅在同股序列内回填，不跨缺口）。
- pct_chg：源 pctChg 优先；缺失才 (close/pre_close-1)*100。
- turnover：源 turn（%）。
- adj_factor：query_adjust_factor 的 foreAdjustFactor（最近事件 <= trade_date），
  实测精确等于同日 qfq/raw（6 位小数），因此无需再拉一遍不复权序列。
- is_limit_up/down：板别阈值 + 收盘=最高/最低（与 T3 同口径，复用 data.migrate.common）。
- as_of：trade_date 15:30:00（逐行，与 T3 一致）。
- 停牌（tradestatus=0）：不落 stock_daily（与单日采集口径一致，见报告）。

幂等：按 (code, trade_date) UPSERT；backfill_state 记录已完成股票，--resume 跳过。

用法::

    python -m data.backfill.backfill --start 2020-09-30 --end 2026-12-04 \
        --db data/quant.db --resume
    python -m data.backfill.backfill --limit 300          # 沪深 300 子集
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from data.collectors import schema
from data.collectors.baostock_collector import BaostockCollector
from data.migrate import common as t3common
from data.pipeline.landing import Landing, connect, ensure_schema

log = logging.getLogger("data.backfill")

ROOT = Path(__file__).resolve().parents[2]
OLD_DB = Path(r"D:\codefile\Codex\ai-hub\backend\data\app-market.db")
DEFAULT_DB = ROOT / "data" / "quant.db"
DEFAULT_START = "2020-09-30"
DEFAULT_END = "2026-12-04"
AS_OF_TIME = "15:30:00"
# 复权事件必须从足够早的日期拉：区间首日之前最近一次除权事件决定该日的 foreAdjustFactor。
# 若从 DEFAULT_START 起拉，会漏掉区间前事件，导致首段 adj_factor 为 NULL（实测 600000 漏 2020-07-23）。
ADJ_EVENT_START = "1990-01-01"

AUX_SCHEMA = """
CREATE TABLE IF NOT EXISTS backfill_state (
  code       TEXT PRIMARY KEY,
  status     TEXT NOT NULL,        -- done / failed
  rows       INTEGER NOT NULL DEFAULT 0,
  elapsed    REAL NOT NULL DEFAULT 0,
  error      TEXT,
  updated_at TIMESTAMP NOT NULL
);
"""


# ----------------------------------------------------------------- 股票池
def load_universe(old_db: Path = OLD_DB) -> list[str]:
    """只读旧库取沪深 A 股股票池（0/3/6 开头），返回契约代码 600000.SH。

    旧库有 5327 只 sh/sz，与 Baostock A 股口径一致（不含北交所）。Baostock 不支持 BJ，
    因此这里天然只取沪深。
    """
    con = sqlite3.connect(f"file:{old_db.as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT code, market FROM st_stock_universe WHERE market IN ('sh','sz')"
        ).fetchall()
    finally:
        con.close()
    codes: list[str] = []
    for code, market in rows:
        c = str(code).zfill(6)
        if c[:1] not in ("0", "3", "6"):
            continue  # 排除 B 股(2/9)/债券(1)
        suffix = "SH" if market == "sh" else "SZ"
        codes.append(f"{c}.{suffix}")
    return sorted(set(codes))


def hs300_codes(collector: BaostockCollector | None = None) -> list[str]:
    """沪深 300 成分股（Baostock），返回契约代码。可复用外部 collector（省一次登录）。"""
    own = collector is None
    c = collector or BaostockCollector()
    try:
        rows = c._rows(lambda: c.bs.query_hs300_stocks(), label="hs300")
    finally:
        if own:
            c.close()
    # 列：updateDate, code, code_name
    out = []
    for r in rows:
        code = schema.normalize_code(r[1])
        if code:
            out.append(code)
    return sorted(set(out))


# ----------------------------------------------------------------- 单股转换
def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(x) else x


def build_rows(code: str, raw_rows: list[list[str]],
               events: list[list[str]]) -> pd.DataFrame:
    """把 Baostock 原始行 + 复权事件转成契约列 DataFrame（不含 as_of）。

    raw_rows 字段顺序（_DAILY_FIELDS）：
      date,code,open,high,low,close,preclose,volume,amount,turn,pctChg,tradestatus,isST
    events 列：code, dividOperateDate, foreAdjustFactor, backAdjustFactor, adjustFactor
    """
    # 复权事件按日期升序，供逐日取「最近事件 <= d」的 foreAdjustFactor
    ev = []
    for r in events:
        if len(r) < 3:
            continue
        d = r[1]
        f = _f(r[2])
        if d and f is not None:
            ev.append((d, f))
    ev.sort()

    def fore_factor(d: str) -> float | None:
        cur = None
        for ed, ef in ev:
            if ed <= d:
                cur = ef
            else:
                break
        return cur

    records = []
    prev_close: float | None = None
    for r in raw_rows:
        if len(r) < 13:
            continue
        d = r[0]
        if not d:
            continue
        # 停牌不入库（与单日采集口径一致）
        if r[11] != "1":
            continue
        close = _f(r[5])
        pre = _f(r[6])
        # pre_close 缺失用同股上一交易日 close（仅序列内，不跨缺口）
        if pre is None:
            pre = prev_close
        pct = _f(r[10])
        if pct is None and close is not None and pre is not None and pre > 0:
            pct = round((close / pre - 1.0) * 100.0, 4)
        is_st = len(r) > 12 and r[12] == "1"
        band = t3common.limit_band_pct(code, is_st)
        high = _f(r[3])
        low = _f(r[4])
        records.append({
            "code": code,
            "trade_date": d,
            "open": _f(r[2]), "high": high, "low": low, "close": close,
            "pre_close": pre,
            "volume": _f(r[7]), "amount": _f(r[8]),
            "pct_chg": pct, "turnover": _f(r[9]),
            "adj_factor": fore_factor(d),
            "is_limit_up": int(t3common.is_limit_up(close, high, pre, band)),
            "is_limit_down": int(t3common.is_limit_down(close, low, pre, band)),
            "as_of": f"{d} {AS_OF_TIME}",
        })
        if close is not None:
            prev_close = close
    if not records:
        return schema.empty("stock_daily")
    return pd.DataFrame(records)


# ----------------------------------------------------------------- 断点状态
def ensure_aux(con: sqlite3.Connection) -> None:
    con.executescript(AUX_SCHEMA)
    con.commit()


def load_done(con: sqlite3.Connection) -> set[str]:
    try:
        return {r[0] for r in con.execute(
            "SELECT code FROM backfill_state WHERE status='done'")}
    except sqlite3.OperationalError:
        return set()


def mark(con: sqlite3.Connection, code: str, status: str, rows: int,
         elapsed: float, error: str | None) -> None:
    con.execute(
        "INSERT INTO backfill_state(code,status,rows,elapsed,error,updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET "
        "status=excluded.status, rows=excluded.rows, elapsed=excluded.elapsed, "
        "error=excluded.error, updated_at=excluded.updated_at",
        (code, status, rows, elapsed, error, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
    )
    con.commit()


# ----------------------------------------------------------------- 主流程
@dataclass
class RunStats:
    total: int = 0
    done: int = 0
    skipped: int = 0
    failed: list[dict] = field(default_factory=list)
    rows: int = 0
    started: float = field(default_factory=time.time)
    per_stock: list[dict] = field(default_factory=list)


def run_backfill(
    codes: list[str],
    *,
    start: str = DEFAULT_START,
    end: str = DEFAULT_END,
    db: str | Path = DEFAULT_DB,
    resume: bool = False,
    collector: BaostockCollector | None = None,
    progress_every: int = 25,
    throttle: float = 0.0,
    stock_attempts: int = 3,
    backoff: float = 5.0,
) -> RunStats:
    con = connect(db)
    ensure_schema(con)
    ensure_aux(con)
    lander = Landing(con)
    own_collector = collector is None
    collector = collector or BaostockCollector()
    stats = RunStats(total=len(codes))
    done_set = load_done(con) if resume else set()

    def fetch_one(code: str) -> tuple[list, list]:
        """拉单股（前复权全区间 + 复权事件），空结果视为失败重试（服务端静默超时会返回 0 行）。"""
        last: Exception | None = None
        for attempt in range(stock_attempts):
            try:
                raw = collector.history_range(code, start, end, adjustflag="2")
                if not raw:
                    raise RuntimeError("空结果（疑似服务端超时静默返回）")
                events = collector.adjust_events(code, ADJ_EVENT_START, end)
                return raw, events
            except Exception as exc:  # noqa: BLE001
                last = exc
                if attempt < stock_attempts - 1:
                    time.sleep(backoff * (attempt + 1))
        assert last is not None
        raise last

    try:
        for i, code in enumerate(codes, 1):
            if code in done_set:
                stats.skipped += 1
                continue
            t0 = time.time()
            try:
                raw, events = fetch_one(code)
                df = build_rows(code, raw, events)
                written = lander.write(df, "stock_daily") if len(df) else None
                n = written.rows_written if written else 0
                elapsed = time.time() - t0
                mark(con, code, "done", n, elapsed, None)
                stats.done += 1
                stats.rows += n
                stats.per_stock.append({"code": code, "rows": n, "elapsed": round(elapsed, 3)})
            except Exception as exc:  # noqa: BLE001 - 单股失败不中断全量
                elapsed = time.time() - t0
                msg = f"{type(exc).__name__}: {str(exc)[:200]}"
                mark(con, code, "failed", 0, elapsed, msg)
                stats.failed.append({"code": code, "error": msg})
                log.warning("回填失败 %s: %s", code, msg)
            if throttle > 0:
                time.sleep(throttle)
            if i % progress_every == 0:
                log.info("进度 %d/%d done=%d failed=%d rows=%d %.1fs",
                         i, stats.total, stats.done, len(stats.failed),
                         stats.rows, time.time() - stats.started)
    finally:
        if own_collector:
            collector.close()
        con.close()
    return stats


# ----------------------------------------------------------------- 校验
def db_stats(db: str | Path = DEFAULT_DB) -> dict:
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
        lo, hi = con.execute("SELECT MIN(trade_date), MAX(trade_date) FROM stock_daily").fetchone()
        ncode = con.execute("SELECT COUNT(DISTINCT code) FROM stock_daily").fetchone()[0]
        as_of_null = con.execute(
            "SELECT COUNT(*) FROM stock_daily WHERE as_of IS NULL").fetchone()[0]
        dup = con.execute(
            "SELECT COUNT(*) FROM (SELECT code,trade_date FROM stock_daily "
            "GROUP BY code,trade_date HAVING COUNT(*)>1)").fetchone()[0]
        return {"rows": rows, "codes": ncode, "date_min": lo, "date_max": hi,
                "as_of_missing": as_of_null, "pk_duplicates": dup}
    finally:
        con.close()


def cross_check(db: str | Path = DEFAULT_DB, samples=None, tol: float = 1e-3) -> list[dict]:
    """抽样校验：600000/000001/300750 在 2024-01-02 的 close（对 Baostock 前复权）。

    expected 为 Baostock 前复权参考值；有 expected 时给出 pass（|close-expected|<=tol）。
    """
    samples = samples or [
        ("600000.SH", "2024-01-02", 5.9002),
        ("000001.SZ", "2024-01-02", 7.5661),
        ("300750.SZ", "2024-01-02", 145.9973),
    ]
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    out = []
    try:
        for code, d, expect in samples:
            row = con.execute(
                "SELECT close FROM stock_daily WHERE code=? AND trade_date=?",
                (code, d)).fetchone()
            close = row[0] if row else None
            ok = None
            if close is not None and expect is not None:
                ok = abs(close - expect) <= tol
            out.append({"code": code, "trade_date": d, "close": close,
                        "expected": expect, "pass": ok})
    finally:
        con.close()
    return out


def breadth_check(db: str | Path = DEFAULT_DB, dates=None) -> list[dict]:
    """涨跌分布 11 档合计 = 当日有效样本数（与 data.migrate.verify 同区间定义）。"""
    from data.migrate.verify import BUCKETS
    dates = dates or ["2024-01-02", "2025-06-03", "2026-12-04"]
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    out = []
    try:
        for d in dates:
            vals = [r[0] for r in con.execute(
                "SELECT pct_chg FROM stock_daily WHERE trade_date=? AND pct_chg IS NOT NULL",
                (d,)).fetchall()]
            total = con.execute(
                "SELECT COUNT(*) FROM stock_daily WHERE trade_date=?", (d,)).fetchone()[0]
            buckets = {}
            for name, lo, hi in BUCKETS:
                buckets[name] = sum(
                    1 for v in vals
                    if (lo is None or v >= lo) and (hi is None or v < hi))
            s = sum(buckets.values())
            out.append({"date": d, "rows_total": total, "sample_non_null": len(vals),
                        "bucket_sum": s, "sum_equals_sample": s == len(vals),
                        "buckets": buckets})
    finally:
        con.close()
    return out


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="T5 历史行情全量重采（Baostock 前复权）")
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--resume", action="store_true", help="跳过 backfill_state 已完成的股票")
    ap.add_argument("--limit", type=int, default=None, help="只跑前 N 只（子集验证）")
    ap.add_argument("--hs300", action="store_true", help="只跑沪深 300 成分股")
    ap.add_argument("--codes", nargs="*", default=None, help="显式指定股票代码")
    ap.add_argument("--throttle", type=float, default=0.0, help="股票间休眠秒数（避开服务端限流）")
    ap.add_argument("--stats-only", action="store_true", help="只打印库统计，不采集")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.stats_only:
        print(json.dumps({"stats": db_stats(args.db), "cross_check": cross_check(args.db),
                          "breadth": breadth_check(args.db)}, ensure_ascii=False, indent=2))
        return 0

    collector = BaostockCollector()
    try:
        if args.codes:
            codes = [schema.normalize_code(c) or c for c in args.codes]
        elif args.hs300:
            codes = hs300_codes(collector)
        else:
            codes = load_universe()
        if args.limit:
            codes = codes[: args.limit]

        stats = run_backfill(codes, start=args.start, end=args.end, db=args.db,
                             resume=args.resume, throttle=args.throttle,
                             collector=collector)
    finally:
        collector.close()
    summary = {
        "total": stats.total, "done": stats.done, "skipped": stats.skipped,
        "failed": stats.failed, "rows": stats.rows,
        "elapsed_s": round(time.time() - stats.started, 1),
        "stats": db_stats(args.db),
        "cross_check": cross_check(args.db),
        "breadth": breadth_check(args.db),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not stats.failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
