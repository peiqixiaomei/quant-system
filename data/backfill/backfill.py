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
        band = t3common.limit_band_pct(code, is_st, trade_date=d)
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
            "is_st": int(is_st),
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


# ----------------------------------------------------------------- is_st 重采
# 契约 v0.3：已回填的行缺 is_st。重采只补该列，其它字段保持原值，
# 避免复权基准随新除权事件漂移导致历史价格整体变化。
STAMP_COLUMNS = (
    "open", "high", "low", "close", "pre_close", "volume", "amount",
    "pct_chg", "turnover", "adj_factor", "is_limit_up", "is_limit_down", "as_of",
)


def _code_range(con: sqlite3.Connection, code: str) -> tuple[str, str] | None:
    row = con.execute(
        "SELECT MIN(trade_date), MAX(trade_date) FROM stock_daily WHERE code=?",
        (code,)).fetchone()
    return (row[0], row[1]) if row and row[0] else None


def _retry_fetch(fn, attempts: int = 3, backoff: float = 5.0):
    """Baostock 服务端偶发 10002007「接收数据异常」，重试即可。"""
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i < attempts - 1:
                time.sleep(backoff * (i + 1))
    assert last is not None
    raise last


def verify_restamp_consistency(
    code: str, con: sqlite3.Connection, collector: BaostockCollector,
    *, atol: float = 1e-9,
) -> dict:
    """重采一只股票并与库中现值逐列比对（除 is_st 外必须完全一致）。

    用完整 build_rows（前复权 + 复权事件）重算，证明「重采不会改变已有字段」；
    任一处不一致即返回 diffs，调用方应停止覆盖。
    """
    rng = _code_range(con, code)
    if rng is None:
        return {"code": code, "status": "not_in_db", "diffs": []}
    start, end = rng
    raw = _retry_fetch(lambda: collector.history_range(code, start, end, adjustflag="2"))
    events = _retry_fetch(lambda: collector.adjust_events(code, ADJ_EVENT_START, end))
    fresh = build_rows(code, raw, events)
    fresh = fresh.set_index("trade_date") if len(fresh) else fresh
    old = {
        r["trade_date"]: dict(r)
        for r in con.execute(
            f"SELECT trade_date,{','.join(STAMP_COLUMNS)} FROM stock_daily WHERE code=?",
            (code,))
    }
    diffs: list[dict] = []
    for d, old_row in old.items():
        if d not in fresh.index:
            diffs.append({"trade_date": d, "column": "<row>", "old": "present",
                          "new": "missing"})
            continue
        new_row = fresh.loc[d]
        for col in STAMP_COLUMNS:
            if col == "as_of":
                continue
            a, b = old_row[col], new_row[col]
            same = (a is None and (b is None or pd.isna(b))) or (
                a is not None and b is not None and not pd.isna(b)
                and (abs(float(a) - float(b)) <= atol if isinstance(a, (int, float))
                     else a == b))
            if not same:
                diffs.append({"trade_date": d, "column": col, "old": a, "new": b})
    for d in fresh.index:
        if d not in old:
            diffs.append({"trade_date": d, "column": "<row>", "old": "missing",
                          "new": "present"})
    return {"code": code, "status": "ok" if not diffs else "diff",
            "rows_old": len(old), "rows_fresh": int(len(fresh)), "diffs": diffs[:20]}


def restamp_st(
    codes: list[str],
    *,
    db: str | Path = DEFAULT_DB,
    collector: BaostockCollector | None = None,
    verify_codes: list[str] | None = None,
    progress_every: int = 25,
) -> dict:
    """只补 ``stock_daily.is_st``：重采轻量 ST 序列，逐行 UPDATE，不动其它列。

    先对 ``verify_codes``（默认 codes 的前 3 只）做全字段一致性校验；有差异立即中止。
    """
    con = connect(db)
    ensure_schema(con)
    own_collector = collector is None
    collector = collector or BaostockCollector()
    verify_codes = list(codes[:3] if verify_codes is None else verify_codes)
    out = {"verified": [], "updated_rows": 0, "st_rows": 0, "per_stock": [],
           "failed": [], "aborted": False}
    try:
        for code in verify_codes:
            v = verify_restamp_consistency(code, con, collector)
            out["verified"].append(v)
            if v["status"] == "diff":
                out["aborted"] = True
                log.error("重采不一致，停止覆盖: %s %s", code, v["diffs"][:3])
                return out
        for i, code in enumerate(codes, 1):
            rng = _code_range(con, code)
            if rng is None:
                out["failed"].append({"code": code, "error": "库中无日线"})
                continue
            start, end = rng
            try:
                flags = _retry_fetch(lambda: collector.st_flags(code, start, end))
            except Exception as exc:  # noqa: BLE001 - 单股失败不中断
                out["failed"].append({"code": code, "error": f"{type(exc).__name__}: {exc}"})
                continue
            # 只更新库中已存在且当日有交易的 (code, trade_date)；停牌行不入库
            have = {r[0] for r in con.execute(
                "SELECT trade_date FROM stock_daily WHERE code=?", (code,))}
            upd = [(int(r[2] == "1") if len(r) > 2 and r[2] != "" else None,
                    code, r[0])
                   for r in flags
                   if r[0] in have and len(r) > 1 and r[1] == "1"]
            with con:
                con.executemany(
                    "UPDATE stock_daily SET is_st=? WHERE code=? AND trade_date=?", upd)
            st_n = sum(1 for v, _, _ in upd if v == 1)
            out["updated_rows"] += len(upd)
            out["st_rows"] += st_n
            out["per_stock"].append({"code": code, "rows": len(upd), "st_rows": st_n})
            if i % progress_every == 0:
                log.info("restamp %d/%d rows=%d st=%d", i, len(codes),
                         out["updated_rows"], out["st_rows"])
    finally:
        if own_collector:
            collector.close()
        con.close()
    return out


def restamp_progress(db: str | Path = DEFAULT_DB) -> dict:
    """is_st 覆盖率：按股票与按日期统计已重采比例。"""
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(stock_daily)")}
        if "is_st" not in cols:
            return {"is_st_column": False}
        total, filled = con.execute(
            "SELECT COUNT(*), COUNT(is_st) FROM stock_daily").fetchone()
        full_codes = con.execute(
            "SELECT COUNT(*) FROM (SELECT code FROM stock_daily GROUP BY code "
            "HAVING COUNT(is_st) = COUNT(*))").fetchone()[0]
        all_codes = con.execute(
            "SELECT COUNT(DISTINCT code) FROM stock_daily").fetchone()[0]
        full_dates = con.execute(
            "SELECT COUNT(*) FROM (SELECT trade_date FROM stock_daily GROUP BY trade_date "
            "HAVING COUNT(is_st) = COUNT(*))").fetchone()[0]
        all_dates = con.execute(
            "SELECT COUNT(DISTINCT trade_date) FROM stock_daily").fetchone()[0]
        st_rows = con.execute("SELECT COUNT(*) FROM stock_daily WHERE is_st = 1").fetchone()[0]
        return {"is_st_column": True, "rows": total, "rows_filled": filled,
                "fill_pct": round(filled * 100.0 / total, 2) if total else 0.0,
                "codes_full": full_codes, "codes": all_codes,
                "dates_full": full_dates, "dates": all_dates,
                "st_rows": st_rows}
    finally:
        con.close()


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
    ap.add_argument("--restamp-st", action="store_true",
                    help="只补 stock_daily.is_st：重采 ST 标记，不改其它列（契约 v0.3）")
    ap.add_argument("--restamp-codes", nargs="*", default=None,
                    help="--restamp-st 的股票；省略时用 backfill_state status='done'")
    ap.add_argument("--restamp-verify", nargs="*", default=None,
                    help="先做全字段一致性校验的股票（默认前 3 只）")
    ap.add_argument("--stamp-progress", action="store_true", help="打印 is_st 覆盖率")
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

    if args.stamp_progress:
        print(json.dumps(restamp_progress(args.db), ensure_ascii=False, indent=2))
        return 0

    if args.restamp_st:
        if args.restamp_codes:
            codes = [schema.normalize_code(c) or c for c in args.restamp_codes]
        else:
            con = connect(args.db)
            ensure_aux(con)
            codes = sorted(load_done(con))
            con.close()
        verify = ([schema.normalize_code(c) or c for c in args.restamp_verify]
                  if args.restamp_verify else None)
        # 全区间重采在弱网下易触发服务端超时，放宽 socket 超时
        rc = BaostockCollector(socket_timeout=60.0)
        try:
            res = restamp_st(codes, db=args.db, verify_codes=verify, collector=rc)
        finally:
            rc.close()
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return 1 if (res["aborted"] or res["failed"]) else 0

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
