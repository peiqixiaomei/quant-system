"""原库(app-market.db, 只读) -> 新契约库(data/quant.db) 迁移。

特性：
  - 幂等：stock_daily/limit_up_pool/fund_flow/sector_daily 用 INSERT OR REPLACE（契约主键）；
    lhb_seat 无主键，按分片 DELETE+INSERT。
  - 可断点续跑：ingest_state 记录已完成分片(unit)及其指纹，二次运行跳过未变化分片。
  - --dry-run 只读源、统计将写入行数，不碰目标库。
  - --limit N 限制处理分片数（分片=一批 code / sector_code）。

用法：
  python -m data.migrate.migrate --dry-run --limit 2
  python -m data.migrate.migrate
  python -m data.migrate.migrate --only stock_daily --batch 200
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
import uuid
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from data.migrate import common as C
from data.migrate import constants as K
from data.migrate import schema as S

# ---------------------------------------------------------------- helpers


def open_source(path: str) -> sqlite3.Connection:
    """只读打开源库；任何写操作都会失败。"""
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"source db not found: {p}")
    c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fingerprint(rows) -> str:
    h = hashlib.sha1()
    for r in rows:
        h.update(repr(r).encode("utf-8", "replace"))
    return h.hexdigest()[:16]


def load_done(c: sqlite3.Connection, scope: str) -> dict[str, str]:
    """scope 用表名，避免不同表的分片键（如 dates:...）互相串台。"""
    if not S.has_table(c, "ingest_state"):
        return {}
    return {r["unit"]: r["fingerprint"] for r in c.execute(
        "SELECT unit, fingerprint FROM ingest_state WHERE scope=? AND status='done'", (scope,))}


def mark_done(c: sqlite3.Connection, scope: str, unit: str, rows: int, fp: str) -> None:
    c.execute(
        "INSERT INTO ingest_state(scope,unit,status,rows,fingerprint,updated_at) "
        "VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(scope,unit) DO UPDATE SET status='done',rows=excluded.rows,"
        "fingerprint=excluded.fingerprint,updated_at=excluded.updated_at",
        (scope, unit, "done", rows, fp, C.now_iso()))


def log_run(c: sqlite3.Connection, run_id: str, scope: str, unit: str, rows: int,
            skipped: int, detail: str, t0: float) -> None:
    c.execute(
        "INSERT INTO ingest_log(run_id,phase,scope,unit,rows,skipped,detail,started_at,finished_at)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (run_id, "migrate", scope, unit, rows, skipped, detail,
         time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)), C.now_iso()))


# ---------------------------------------------------------------- universe

def load_universe(src: sqlite3.Connection) -> dict[str, dict]:
    """code(6 位) -> {market, board, is_st, name}。优先 st_stock_universe，退回 st_stock_main。"""
    uni: dict[str, dict] = {}
    for r in src.execute("SELECT code, market, board, is_st FROM st_stock_universe"):
        uni[r["code"]] = {"market": r["market"], "board": r["board"],
                          "is_st": bool(r["is_st"])}
    for r in src.execute("SELECT code, market, is_st FROM st_stock_main"):
        if r["code"] not in uni:
            uni[r["code"]] = {"market": r["market"], "board": None,
                              "is_st": bool(r["is_st"])}
    return uni


def src_code_of(code6: str, uni: dict[str, dict]) -> str:
    """源 6 位代码 -> 契约 '600000.SH'。"""
    m = uni.get(code6, {}).get("market")
    return C.to_contract_code(code6, m)


# ---------------------------------------------------------------- stock_daily

def migrate_stock_daily(src, dst, run_id, *, dry_run, limit, batch, log=print):
    """按 code 分批迁移，批内按 trade_date 顺序派生 pre_close/pct_chg/涨跌停。"""
    uni = load_universe(src)
    # 涨停池 (code|date) -> limit_type，用于覆盖派生 flag
    pool = {}
    for r in src.execute("SELECT code, trade_date, kind FROM st_limit_stock"):
        t = K.LIMIT_TYPE_MAP.get(r["kind"])
        if not t:
            continue
        key = f"{r['code']}|{r['trade_date']}"
        if key not in pool or K.LIMIT_TYPE_PRIORITY[t] < K.LIMIT_TYPE_PRIORITY[pool[key]]:
            pool[key] = t

    codes = [r[0] for r in src.execute("SELECT DISTINCT code FROM st_stock_daily ORDER BY code")]
    done = {} if dry_run else load_done(dst, "stock_daily")
    cols = ("code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,"
            "turnover,adj_factor,is_limit_up,is_limit_down,as_of")
    sql = f"INSERT OR REPLACE INTO stock_daily({cols}) VALUES({','.join(['?']*15)})"

    total_rows = 0
    processed = 0
    for grp in chunks(codes, batch):
        unit = f"codes:{grp[0]}..{grp[-1]}"
        if unit in done:
            log(f"  [skip] {unit} (done, fp={done[unit]})")
            continue
        if limit is not None and processed >= limit:
            log(f"  [limit] stop after {processed} batches")
            break
        t0 = time.time()
        ph = ",".join("?" * len(grp))
        src_rows = src.execute(
            f"SELECT code,trade_date,open,high,low,close,volume,amount,created_at "
            f"FROM st_stock_daily WHERE code IN ({ph}) ORDER BY code, trade_date", grp).fetchall()

        out = []
        last_code = None
        pre = None
        for r in src_rows:
            code6 = r["code"]
            if code6 != last_code:
                last_code, pre = code6, None  # 序列首行 pre_close=NULL
            code = src_code_of(code6, uni)
            is_st = uni.get(code6, {}).get("is_st", False)
            # 已知残余误差：旧库 is_st 来自 st_stock_main（当前快照，非逐日序列；
            # st_stock_daily 无 is_st 列）。对「今天仍是 ST」的股票，其 2026-07-06
            # 之前的行会被按 10% 而非 5% 判定。旧库无法提供逐日 ST，离线无解，
            # 这里只传 trade_date 让 07-06 之后的判定正确。
            band = C.limit_band_pct(code, is_st, trade_date=r["trade_date"])
            close = r["close"]
            # 成交量归一为「股」：非科创板源单位为手
            vol = r["volume"]
            if vol is not None and C.board_of(code) not in K.VOLUME_LOT_BOARDS_EXCLUDED:
                vol = int(round(vol * 100))
            pct = C.pct_change(close, pre)
            key = f"{code6}|{r['trade_date']}"
            if key in pool:
                lt = pool[key]
                lu = lt == "up"
                ld = lt == "down"
            else:
                lu = C.is_limit_up(close, r["high"], pre, band)
                ld = C.is_limit_down(close, r["low"], pre, band)
            out.append((
                code, r["trade_date"], r["open"], r["high"], r["low"], close,
                pre, vol, r["amount"], pct,
                None,                      # turnover: 源无流通股本
                None,                      # adj_factor: 源无因子
                1 if lu else 0, 1 if ld else 0,
                C.cn_as_of(r["trade_date"]),
            ))
            pre = close

        fp = fingerprint(out)
        if dry_run:
            log(f"  [dry] {unit}: {len(out)} rows, fp={fp}")
        else:
            with dst:
                dst.executemany(sql, out)
                mark_done(dst, "stock_daily", unit, len(out), fp)
                log_run(dst, run_id, "stock_daily", unit, len(out), 0,
                        f"codes={len(grp)}", t0)
            log(f"  [ok] {unit}: {len(out)} rows, fp={fp}")
        total_rows += len(out)
        processed += 1
    return total_rows


# ---------------------------------------------------------------- limit_up_pool

def migrate_limit_up_pool(src, dst, run_id, *, dry_run, limit, batch, log=print):
    """源 st_limit_stock(zt/dt/zb) -> limit_up_pool，主键 (code,trade_date) 需去重。"""
    uni = load_universe(src)
    dates = [r[0] for r in src.execute(
        "SELECT DISTINCT trade_date FROM st_limit_stock ORDER BY trade_date")]
    done = {} if dry_run else load_done(dst, "limit_up_pool")
    sql = ("INSERT OR REPLACE INTO limit_up_pool"
           "(code,trade_date,limit_type,board_count,first_time,last_time,as_of)"
           " VALUES(?,?,?,?,?,?,?)")
    total, processed = 0, 0
    for grp in chunks(dates, max(1, batch * 4)):
        unit = f"dates:{grp[0]}..{grp[-1]}"
        if unit in done:
            log(f"  [skip] {unit} (done)")
            continue
        if limit is not None and processed >= limit:
            log(f"  [limit] stop after {processed} batches")
            break
        t0 = time.time()
        ph = ",".join("?" * len(grp))
        rows = src.execute(
            f"SELECT trade_date,code,kind,streak,first_seal_time,last_seal_time "
            f"FROM st_limit_stock WHERE trade_date IN ({ph})", grp).fetchall()
        # 同 (code,date) 多 kind 时按优先级取一条（up > down > break）
        best: dict[str, sqlite3.Row] = {}
        for r in rows:
            lt = K.LIMIT_TYPE_MAP.get(r["kind"])
            if not lt:
                continue
            key = f"{r['code']}|{r['trade_date']}"
            cur = best.get(key)
            if cur is None or K.LIMIT_TYPE_PRIORITY[lt] < K.LIMIT_TYPE_PRIORITY[
                    K.LIMIT_TYPE_MAP[cur["kind"]]]:
                best[key] = r
        out = []
        for r in best.values():
            out.append((
                src_code_of(r["code"], uni), r["trade_date"],
                K.LIMIT_TYPE_MAP[r["kind"]],
                r["streak"], r["first_seal_time"], r["last_seal_time"],
                C.cn_as_of(r["trade_date"]),
            ))
        out.sort(key=lambda x: (x[1], x[0]))
        fp = fingerprint(out)
        if dry_run:
            log(f"  [dry] {unit}: {len(out)} rows, fp={fp}")
        else:
            with dst:
                dst.executemany(sql, out)
                mark_done(dst, "limit_up_pool", unit, len(out), fp)
                log_run(dst, run_id, "limit_up_pool", unit, len(out), 0,
                        f"dates={len(grp)},src={len(rows)},dedup={len(rows)-len(out)}", t0)
            log(f"  [ok] {unit}: {len(out)} rows (src {len(rows)} -> dedup {len(out)})")
        total += len(out)
        processed += 1
    return total


# ---------------------------------------------------------------- fund_flow

def migrate_fund_flow(src, dst, run_id, *, dry_run, limit, batch, log=print):
    """st_stock_fund_flow -> fund_flow。

    字段映射：
      main_net        -> main_net_inflow   (主力净流入，元)
      super_net_em    -> super_large       (仅 2026-11-06 起东财口径有值，此前 NULL)
      big_net_em      -> large
      medium/small    -> 源库无对应列 → NULL（不补 0）
    """
    uni = load_universe(src)
    codes = [r[0] for r in src.execute(
        "SELECT DISTINCT code FROM st_stock_fund_flow ORDER BY code")]
    done = {} if dry_run else load_done(dst, "fund_flow")
    sql = ("INSERT OR REPLACE INTO fund_flow"
           "(code,trade_date,main_net_inflow,super_large,large,medium,small,as_of)"
           " VALUES(?,?,?,?,?,?,?,?)")
    total, processed = 0, 0
    for grp in chunks(codes, batch):
        unit = f"codes:{grp[0]}..{grp[-1]}"
        if unit in done:
            log(f"  [skip] {unit} (done)")
            continue
        if limit is not None and processed >= limit:
            log(f"  [limit] stop after {processed} batches")
            break
        t0 = time.time()
        ph = ",".join("?" * len(grp))
        rows = src.execute(
            f"SELECT code,trade_date,main_net,super_net_em,big_net_em "
            f"FROM st_stock_fund_flow WHERE code IN ({ph})", grp).fetchall()
        out = [(
            src_code_of(r["code"], uni), r["trade_date"],
            r["main_net"], r["super_net_em"], r["big_net_em"],
            None, None, C.cn_as_of(r["trade_date"]),
        ) for r in rows]
        fp = fingerprint(out)
        if dry_run:
            log(f"  [dry] {unit}: {len(out)} rows, fp={fp}")
        else:
            with dst:
                dst.executemany(sql, out)
                mark_done(dst, "fund_flow", unit, len(out), fp)
                log_run(dst, run_id, "fund_flow", unit, len(out), 0,
                        f"codes={len(grp)}", t0)
            log(f"  [ok] {unit}: {len(out)} rows")
        total += len(out)
        processed += 1
    return total


# ---------------------------------------------------------------- sector_daily

def migrate_sector_daily(src, dst, run_id, *, dry_run, limit, batch, log=print):
    """st_sector_daily -> sector_daily。

    映射：node -> sector_code，name -> sector_name，change_pct -> pct_chg，
          main_net -> amount（源库该字段 98% 为空，为空则 NULL）；
          rank / up_count / down_count 源库无 → NULL。
    """
    nodes = [r[0] for r in src.execute(
        "SELECT DISTINCT node FROM st_sector_daily ORDER BY node")]
    done = {} if dry_run else load_done(dst, "sector_daily")
    sql = ("INSERT OR REPLACE INTO sector_daily"
           "(sector_code,sector_name,trade_date,pct_chg,amount,rank,up_count,down_count,as_of)"
           " VALUES(?,?,?,?,?,?,?,?,?)")
    total, processed = 0, 0
    for grp in chunks(nodes, batch):
        unit = f"nodes:{grp[0]}..{grp[-1]}"
        if unit in done:
            log(f"  [skip] {unit} (done)")
            continue
        if limit is not None and processed >= limit:
            log(f"  [limit] stop after {processed} batches")
            break
        t0 = time.time()
        ph = ",".join("?" * len(grp))
        rows = src.execute(
            f"SELECT node,trade_date,name,change_pct,main_net "
            f"FROM st_sector_daily WHERE node IN ({ph})", grp).fetchall()
        out = [(
            r["node"], r["name"], r["trade_date"], r["change_pct"], r["main_net"],
            None, None, None, C.cn_as_of(r["trade_date"]),
        ) for r in rows]
        fp = fingerprint(out)
        if dry_run:
            log(f"  [dry] {unit}: {len(out)} rows, fp={fp}")
        else:
            with dst:
                dst.executemany(sql, out)
                mark_done(dst, "sector_daily", unit, len(out), fp)
                log_run(dst, run_id, "sector_daily", unit, len(out), 0,
                        f"nodes={len(grp)}", t0)
            log(f"  [ok] {unit}: {len(out)} rows")
        total += len(out)
        processed += 1
    return total


# ---------------------------------------------------------------- lhb_seat

def migrate_lhb_seat(src, dst, run_id, *, dry_run, limit, batch, log=print):
    """st_lhb_seat -> lhb_seat。

    契约无主键（只有 code/date 索引）→ 按日期分片 DELETE+INSERT 保证幂等。
    同一营业部同日同侧可能因多个上榜理由重复出现且金额不同，全部保留；
    仅去掉契约可见列完全相同的重复行。
    """
    uni = load_universe(src)
    dates = [r[0] for r in src.execute(
        "SELECT DISTINCT trade_date FROM st_lhb_seat ORDER BY trade_date")]
    done = {} if dry_run else load_done(dst, "lhb_seat")
    sql = ("INSERT INTO lhb_seat"
           "(code,trade_date,seat_name,side,buy_amount,sell_amount,as_of)"
           " VALUES(?,?,?,?,?,?,?)")
    total, processed = 0, 0
    for grp in chunks(dates, max(1, batch * 4)):
        unit = f"dates:{grp[0]}..{grp[-1]}"
        if unit in done:
            log(f"  [skip] {unit} (done)")
            continue
        if limit is not None and processed >= limit:
            log(f"  [limit] stop after {processed} batches")
            break
        t0 = time.time()
        ph = ",".join("?" * len(grp))
        rows = src.execute(
            f"SELECT trade_date,code,side,dept_name,buy,sell "
            f"FROM st_lhb_seat WHERE trade_date IN ({ph})", grp).fetchall()
        seen = set()
        out = []
        skipped = 0
        for r in rows:
            # 龙虎榜混有可转债/B 股，不属于 A 股日频范围，跳过并计数
            if C.classify_source_code(r["code"]) != "a_share":
                skipped += 1
                continue
            rec = (src_code_of(r["code"], uni), r["trade_date"], r["dept_name"],
                   r["side"], r["buy"], r["sell"], C.cn_as_of(r["trade_date"]))
            if rec in seen:
                continue
            seen.add(rec)
            out.append(rec)
        out.sort(key=lambda x: (x[1], x[0], x[3] or "", x[2] or ""))
        fp = fingerprint(out)
        if dry_run:
            log(f"  [dry] {unit}: {len(out)} rows, fp={fp}")
        else:
            with dst:
                dst.executemany("DELETE FROM lhb_seat WHERE trade_date=?", [(d,) for d in grp])
                dst.executemany(sql, out)
                mark_done(dst, "lhb_seat", unit, len(out), fp)
                log_run(dst, run_id, "lhb_seat", unit, len(out), 0,
                        f"dates={len(grp)},src={len(rows)},skipped_non_a={skipped},"
                        f"dedup={len(rows)-skipped-len(out)}", t0)
            log(f"  [ok] {unit}: {len(out)} rows (src {len(rows)}, non-A {skipped}, "
                f"dup {len(rows)-skipped-len(out)})")
        total += len(out)
        processed += 1
    return total


MIGRATORS = {
    "stock_daily": migrate_stock_daily,
    "limit_up_pool": migrate_limit_up_pool,
    "fund_flow": migrate_fund_flow,
    "sector_daily": migrate_sector_daily,
    "lhb_seat": migrate_lhb_seat,
}


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ai-hub 原库 -> 新契约库 迁移")
    ap.add_argument("--source", default=K.DEFAULT_SOURCE, help="原库路径（只读）")
    ap.add_argument("--db", default=str(S.DEFAULT_DB), help="目标库路径")
    ap.add_argument("--only", nargs="*", choices=list(MIGRATORS),
                    help="只迁移指定表（默认全部）")
    ap.add_argument("--batch", type=int, default=200, help="每批 code/node 数")
    ap.add_argument("--limit", type=int, default=None,
                    help="每张表最多处理 N 个分片（调试/断点验证用）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写入")
    ap.add_argument("--reset", action="store_true",
                    help="清空 ingest_state 后重跑（不动目标数据）")
    ap.add_argument("--fresh", action="store_true",
                    help="先清空 5 张契约行情表再迁移（用于清除 T4 种子等非迁移数据）")
    args = ap.parse_args(argv)

    t_all = time.time()
    src = open_source(args.source)
    run_id = uuid.uuid4().hex[:12]
    print(f"[migrate] run_id={run_id} source={args.source} -> {args.db} "
          f"dry_run={args.dry_run} limit={args.limit}")

    dst = None
    if not args.dry_run:
        dst = S.connect(args.db)
        S.ensure_schema(dst)
        if args.reset:
            dst.execute(
                "DELETE FROM ingest_state WHERE scope IN (%s)"
                % ",".join("?" * len(K.TABLES)),
                K.TABLES,
            )
            dst.commit()
            print("[migrate] ingest_state reset")
        if args.fresh:
            for t in K.TABLES:
                dst.execute(f"DELETE FROM {t}")
            dst.execute(
                "DELETE FROM ingest_state WHERE scope IN (%s)"
                % ",".join("?" * len(K.TABLES)),
                K.TABLES,
            )
            dst.commit()
            print("[migrate] cleared 5 market tables + ingest_state")

    tables = args.only or list(MIGRATORS)
    summary = {}
    for name in tables:
        print(f"\n== {name} ==")
        t0 = time.time()
        n = MIGRATORS[name](src, dst, run_id, dry_run=args.dry_run,
                            limit=args.limit, batch=args.batch)
        summary[name] = n
        print(f"-- {name}: {n} rows in {time.time()-t0:.1f}s")

    if dst is not None:
        dst.commit()
        dst.close()
    src.close()

    print("\n[migrate] summary:", json.dumps(summary, ensure_ascii=False))
    print(f"[migrate] total {time.time()-t_all:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
