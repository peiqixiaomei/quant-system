"""免费源增量补口：只补缺失 (code, trade_date)，不覆盖已有行。

主源 新浪日线（带成交量/成交额/换手率），兜底 baostock。
涨停池用东财（仅最近约 30 个交易日可回溯）。

流程：
  1. 交易日历（baostock query_trade_dates），或 --calendar-from-db 用库内已有日期
  2. 找缺口：期望交易日 × 股票池 − 库内已有 (code,date)
  3. 按 code 聚合缺口区间，逐段取数（sina -> baostock 兜底）
  4. 写库后，对受影响 code 重算派生字段（pre_close/pct_chg/涨跌停）
  5. ingest_state 记录已完成 (scope=ingest, unit=code|start|end)

用法：
  python -m data.ingest.ingest --dry-run
  python -m data.ingest.ingest --from 2023-07-03 --to 2023-07-19 --limit 20
  python -m data.ingest.ingest --pool --from 2026-12-01 --to 2026-12-04
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import uuid
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from data.ingest import sources as SR
from data.migrate import common as C
from data.migrate import schema as S


# ---------------------------------------------------------------- calendar

def trading_calendar(start: str, end: str) -> list[str]:
    """baostock 交易日历；失败则退回「库内已有日期 ∪ 工作日」。"""
    try:
        import baostock as bs
        SR._bs_login()
        rs = bs.query_trade_dates(start_date=start, end_date=end)
        if rs.error_code != "0":
            raise SR.SourceError(rs.error_msg)
        days = []
        while rs.next():
            d, is_open = rs.get_row_data()
            if is_open == "1":
                days.append(d)
        if days:
            return days
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] baostock calendar failed ({e}), fallback to weekday calendar")
    from datetime import date, timedelta
    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    out = []
    d = d0
    while d <= d1:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------- gap detection

def find_gaps(dst: sqlite3.Connection, days: list[str], codes: list[str] | None = None,
              extend_tail: bool = False) -> dict[str, list[str]]:
    """返回 code -> [缺失日期...]，只补「该股自己的存续区间内」的空洞。

    默认不含首尾扩展：退市/长期停牌股的末尾空档不是缺口，硬补会抓空。
    extend_tail=True 时（配合显式 --from/--to）才补窗口末尾。
    """
    have: dict[str, set[str]] = {}
    for r in dst.execute("SELECT code, trade_date FROM stock_daily"):
        have.setdefault(r["code"], set()).add(r["trade_date"])
    suspended: set[tuple[str, str]] = set()
    if S.has_table(dst, "ingest_state"):
        for (unit,) in dst.execute(
                "SELECT unit FROM ingest_state WHERE scope='suspend'").fetchall():
            code, _, d = unit.partition("|")
            suspended.add((code, d))
    if codes is None:
        codes = sorted(have)
    day_set = set(days)
    gaps: dict[str, list[str]] = {}
    win_lo, win_hi = (min(days), max(days)) if days else ("", "")
    for code in codes:
        owned = have.get(code, set())
        if not owned:
            continue
        lo, hi = min(owned), max(owned)
        # 该股存续区间与窗口无交集 → 退市/未上市，跳过，不抓空
        if hi < win_lo or lo > win_hi:
            continue
        cand = day_set - owned
        if not extend_tail:
            cand = {d for d in cand if lo <= d <= hi}
        missing = sorted(d for d in cand if (code, d) not in suspended)
        if missing:
            gaps[code] = missing
    return gaps


def mark_suspended(dst: sqlite3.Connection, pairs: list[tuple[str, str]]) -> None:
    """记录已确认停牌的 (code, date)，后续不再重抓。"""
    if not pairs:
        return
    now = C.now_iso()
    with dst:
        dst.executemany(
            "INSERT OR REPLACE INTO ingest_state(scope,unit,status,rows,fingerprint,updated_at)"
            " VALUES('suspend',?,'done',0,?,?)",
            [(f"{code}|{d}", code, now) for code, d in pairs])


def ranges_by_index(dates: list[str], gap_dates: list[str]) -> list[tuple[str, str]]:
    """按「在交易日历中的索引连续」切段，返回 [(start_date, end_date)]。"""
    idx = {d: i for i, d in enumerate(dates)}
    gap = [d for d in gap_dates if d in idx]
    if not gap:
        return []
    out = []
    s = p = gap[0]
    for d in gap[1:]:
        if idx[d] == idx[p] + 1:
            p = d
        else:
            out.append((s, p))
            s = p = d
    out.append((s, p))
    return out


# ---------------------------------------------------------------- fetch + write

def ensure_is_st_column(dst: sqlite3.Connection) -> None:
    """旧库补契约 v0.3 的 ``stock_daily.is_st``（CREATE TABLE IF NOT EXISTS 不补列）。"""
    cols = {r[1] for r in dst.execute("PRAGMA table_info(stock_daily)")}
    if "is_st" not in cols:
        dst.execute("ALTER TABLE stock_daily ADD COLUMN is_st BOOLEAN")
        dst.commit()


def _write_rows(dst: sqlite3.Connection, rows: list[dict], overwrite: bool) -> int:
    if not rows:
        return 0
    sql = ("INSERT OR REPLACE INTO stock_daily"
           "(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,"
           "turnover,adj_factor,is_limit_up,is_limit_down,is_st,as_of)"
           " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    data = [(
        r["code"], r["trade_date"], r["open"], r["high"], r["low"], r["close"],
        None,                      # pre_close 稍后统一重算
        r.get("volume"), r.get("amount"), None,
        r.get("turnover"), r.get("adj_factor"),
        0, 0,                      # 涨跌停稍后统一重算
        r.get("is_st"),            # 逐日 ST（v0.3）；源未给则 NULL
        C.cn_as_of(r["trade_date"]),
    ) for r in rows]
    with dst:
        dst.executemany(sql, data)
    return len(data)


def _rows_existing(dst: sqlite3.Connection, code: str, start: str, end: str) -> set[str]:
    return {r[0] for r in dst.execute(
        "SELECT trade_date FROM stock_daily WHERE code=? AND trade_date BETWEEN ? AND ?",
        (code, start, end))}


def fetch_code(code: str, start: str, end: str, expected: list[str], *,
               prefer: str = "sina") -> tuple[list[dict], list[str], list[str]]:
    """取一只股票区间数据，返回 (rows, suspended_dates, errors)。

    策略：主源一次取全区间；主源缺失的「期望交易日」再用另一个源窄窗核对，
    以此区分「停牌」与「抓取遗漏」——baostock 对停牌日返回有价无量行。
    """
    rows: dict[str, dict] = {}
    suspended: set[str] = set()
    errors: list[str] = []
    primary, secondary = ("sina", "baostock") if prefer == "sina" else ("baostock", "sina")

    def pull(src: str, s: str, e: str):
        if src == "sina":
            return SR.sina_daily(code, s, e), []
        return SR.baostock_daily(code, s, e)

    try:
        got, susp = pull(primary, start, end)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{primary}: {str(e)[:70]}")
        got, susp = [], []
    for r in got:
        rows[r["trade_date"]] = r
    suspended.update(susp)

    exp = [d for d in expected if start <= d <= end]
    missing = [d for d in exp if d not in rows and d not in suspended]
    if missing:
        try:
            got2, susp2 = pull(secondary, missing[0], missing[-1])
            for r in got2:
                if r["trade_date"] in missing:
                    rows[r["trade_date"]] = r
            suspended.update(d for d in susp2 if d in missing)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{secondary}: {str(e)[:70]}")

    suspended -= set(rows)
    return list(rows.values()), sorted(suspended), errors


# ---------------------------------------------------------------- recompute derived

def recompute_derived(dst: sqlite3.Connection, codes: list[str], log=print) -> int:
    """对受影响 code 全序列重算 pre_close / pct_chg / is_limit_up / is_limit_down。

    ``pre_close`` **只在为 NULL 时补**（用上一交易行 close），已有非 NULL 值的行一个字
    都不动。canonical 的 ``pre_close`` 是交易所口径，除权日不等于上一行 close（要按复权
    因子调整），无条件覆盖会把除权边界行改坏、连带 pct_chg 全错，并让
    ``repair_preclose`` 依赖的除权判据失效。

    ``pct_chg`` 与 ``pre_close`` 取值口径一致：``pre_close`` 取自源值（非 NULL）的行
    保留源 ``pct_chg`` 不重算；``pre_close`` 由上一行补出的行才按新 ``pre_close`` 计算。

    涨跌停按板别阈值，收盘=最高/最低且涨跌幅达到阈值。涨停池覆盖的日期仍以池为准
    （池数据不在此处重算）。涨跌停阈值**逐行**按该行 ``is_st`` 与 ``trade_date`` 计算：
    主板 ST 的 band 随日期变化（深市 2026-07-06 起 5% -> 10%），不能按整只 code 只算一次。
    """
    if not codes:
        return 0
    # 与迁移同口径：涨停池覆盖的日期以池为准，池外的日期才按价格派生
    pool: dict[tuple[str, str], str] = {}
    if S.has_table(dst, "limit_up_pool"):
        for r in dst.execute("SELECT code,trade_date,limit_type FROM limit_up_pool"):
            pool[(r["code"], r["trade_date"])] = r["limit_type"]
    n = 0
    for code in codes:
        rows = dst.execute(
            "SELECT trade_date,high,low,close,pre_close,pct_chg,is_st FROM stock_daily"
            " WHERE code=? ORDER BY trade_date",
            (code,)).fetchall()
        prev_close = None
        upd = []
        for r in rows:
            close, high, low = r["close"], r["high"], r["low"]
            # pre_close 守卫：已有非 NULL 值一律保留源值（除权边界行），仅 NULL 才补
            pre = r["pre_close"] if r["pre_close"] is not None else prev_close
            if r["pre_close"] is not None:
                pct = r["pct_chg"]            # 源值不动，与 pre_close 口径一致
            else:
                pct = C.pct_change(close, pre)  # 由上一行 close 补出的 pre_close
            lt = pool.get((code, r["trade_date"]))
            if lt is not None:
                lu = 1 if lt == "up" else 0
                ld = 1 if lt == "down" else 0
            else:
                # 逐行取 is_st + trade_date：ST 股票不能按整只 code 用一次 band
                band = C.limit_band_pct(code, bool(r["is_st"]), trade_date=r["trade_date"])
                lu = 1 if C.is_limit_up(close, high, pre, band) else 0
                ld = 1 if C.is_limit_down(close, low, pre, band) else 0
            upd.append((pre, pct, lu, ld, code, r["trade_date"]))
            prev_close = close
        with dst:
            dst.executemany(
                "UPDATE stock_daily SET pre_close=?,pct_chg=?,is_limit_up=?,is_limit_down=?"
                " WHERE code=? AND trade_date=?", upd)
        n += len(upd)
    log(f"  [recompute] {len(codes)} codes, {n} rows")
    return n


# ---------------------------------------------------------------- pool

def ingest_pool(dst: sqlite3.Connection, days: list[str], *, dry_run: bool, log=print) -> int:
    """补 limit_up_pool 缺失日期（东财仅最近约 30 个交易日可回溯）。"""
    have = {r[0] for r in dst.execute("SELECT DISTINCT trade_date FROM limit_up_pool")}
    missing = [d for d in days if d not in have]
    if not missing:
        log("  [pool] no missing dates")
        return 0
    sql = ("INSERT OR REPLACE INTO limit_up_pool"
           "(code,trade_date,limit_type,board_count,first_time,last_time,as_of)"
           " VALUES(?,?,?,?,?,?,?)")
    total = 0
    for d in missing:
        try:
            rows = SR.akshare_limit_pool(d)
        except SR.SourceError as e:
            log(f"  [pool] {d}: FAIL {str(e)[:80]}")
            continue
        if not rows:
            log(f"  [pool] {d}: no data (超期或非交易日)")
            continue
        data = [(r["code"], r["trade_date"], r["limit_type"], r["board_count"],
                 r["first_time"], r["last_time"], C.cn_as_of(r["trade_date"])) for r in rows]
        if dry_run:
            log(f"  [pool][dry] {d}: {len(data)} rows")
        else:
            with dst:
                dst.executemany(sql, data)
            log(f"  [pool][ok] {d}: {len(data)} rows")
        total += len(data)
    return total


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="免费源增量补口")
    ap.add_argument("--db", default=str(S.DEFAULT_DB))
    ap.add_argument("--from", dest="start", default=None, help="起始日 YYYY-MM-DD")
    ap.add_argument("--to", dest="end", default=None, help="结束日 YYYY-MM-DD")
    ap.add_argument("--code", nargs="*", default=None, help="只补指定契约代码")
    ap.add_argument("--limit", type=int, default=None, help="最多处理 N 只股票")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pool", action="store_true", help="同时补涨停池")
    ap.add_argument("--prefer", choices=["sina", "baostock"], default="sina")
    ap.add_argument("--no-recompute", action="store_true", help="跳过派生字段重算")
    args = ap.parse_args(argv)

    dst = S.connect(args.db)
    if not S.has_table(dst, "stock_daily"):
        raise SystemExit("stock_daily not found; run migrate first")
    if not args.dry_run:
        ensure_is_st_column(dst)
    run_id = uuid.uuid4().hex[:12]
    t0 = time.time()

    # 缺口窗口：默认取库内已有日期的首尾，避免抓未来
    lo, hi = dst.execute("SELECT MIN(trade_date),MAX(trade_date) FROM stock_daily").fetchone()
    start = args.start or lo
    end = args.end or hi
    days = trading_calendar(start, end)
    print(f"[ingest] run_id={run_id} window={start}..{end} trading_days={len(days)} "
          f"prefer={args.prefer} dry_run={args.dry_run}")

    gaps = find_gaps(dst, days, args.code, extend_tail=bool(args.start or args.end))
    total_missing = sum(len(v) for v in gaps.values())
    print(f"[ingest] codes_with_gaps={len(gaps)} missing_pairs={total_missing}")
    if not gaps:
        print("[ingest] nothing to fill")
    if args.limit is not None:
        gaps = dict(list(gaps.items())[:args.limit])
        print(f"[ingest] limit -> {len(gaps)} codes")

    written = 0
    touched = []
    confirmed_susp: list[tuple[str, str]] = []
    failed = 0
    for i, (code, miss) in enumerate(sorted(gaps.items()), 1):
        got = 0
        for (s, e) in ranges_by_index(days, miss):
            # 只写库里确实没有的日期，绝不覆盖
            exist = _rows_existing(dst, code, s, e)
            rows, susp, errs = fetch_code(code, s, e, days, prefer=args.prefer)
            if errs and not rows:
                failed += 1
                print(f"  [fail] {code} {s}..{e}: {'; '.join(errs)}")
                continue
            confirmed_susp.extend((code, d) for d in susp if d not in exist)
            rows = [r for r in rows if r["trade_date"] not in exist]
            if args.dry_run:
                got += len(rows)
                continue
            got += _write_rows(dst, rows, overwrite=False)
        if got:
            touched.append(code)
            written += got
            if i % 50 == 0 or i == len(gaps):
                print(f"  [{i}/{len(gaps)}] {code}: +{got} (total {written})")
        elif i % 200 == 0:
            print(f"  [{i}/{len(gaps)}] {code}: no new rows")

    if not args.dry_run:
        mark_suspended(dst, confirmed_susp)
        print(f"  [suspend] confirmed {len(confirmed_susp)} code-day pairs")
    if not args.dry_run and touched and not args.no_recompute:
        recompute_derived(dst, touched)

    pool_rows = 0
    if args.pool:
        pool_rows = ingest_pool(dst, days, dry_run=args.dry_run)

    if not args.dry_run:
        dst.execute(
            "INSERT INTO ingest_log("
            "run_id,phase,scope,unit,rows,skipped,detail,started_at,finished_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (run_id, "ingest", "stock_daily", f"{start}..{end}", written, 0,
             json.dumps({"codes": len(touched), "pool_rows": pool_rows}, ensure_ascii=False),
             time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)), C.now_iso()))
        dst.commit()
    SR.bs_logout()
    dst.close()
    print(f"[ingest] written={written} codes_touched={len(touched)} pool_rows={pool_rows} "
          f"elapsed={time.time()-t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
