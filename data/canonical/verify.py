"""canonical 库校验：行数对源、主键唯一、as_of 覆盖、11 档涨跌分布。

用法::

    python -m data.canonical.verify \
        --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
        --source C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db

校验项：
  1. 每表行数与源库一致；``lhb_seat`` 无主键，允许按 (code, trade_date) 合并后少于源；
  2. 契约主键重复 0；``lhb_seat`` 以 (code, trade_date) 业务键计重复；
  3. ``as_of`` 覆盖率 100%（非空且非空串）；
  4. 抽 3 个交易日跑 11 档涨跌分布，合计 = 当日 pct_chg 非空样本数。
退出码：全项通过 0，否则 1。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from data.migrate.verify import BUCKETS, PK  # noqa: E402 — 须在 sys.path 注入后才能导入

TABLES = ["stock_daily", "limit_up_pool", "fund_flow", "sector_daily", "lhb_seat"]
MASTER_TABLES = ["stock_meta", "stock_industry"]
LHB_KEY = ("code", "trade_date")
DEFAULT_DATES = ["2024-01-02", "2025-06-03", "2026-12-04"]


def _ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _has_table(conn: sqlite3.Connection, schema: str, table: str) -> bool:
    return conn.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _dup_keys(conn: sqlite3.Connection, schema: str, table: str,
              cols: tuple[str, ...]) -> int:
    expr = ", ".join(cols)
    return int(conn.execute(
        f"SELECT COUNT(*) FROM (SELECT {expr} FROM {schema}.{table} "
        f"GROUP BY {expr} HAVING COUNT(*) > 1)"
    ).fetchone()[0])


def bucket_counts(vals: list[float]) -> dict[str, int]:
    out = {}
    for name, lo, hi in BUCKETS:
        out[name] = sum(
            1 for v in vals
            if (lo is None or v >= lo) and (hi is None or v < hi)
        )
    return out


def verify(db: Path, source: Path | None, dates: list[str]) -> dict:
    conn = _ro(db)
    res: dict = {"db": str(db), "source": str(source) if source else None,
                 "tables": {}, "breadth": [], "checks": []}
    try:
        if source is not None:
            conn.execute("ATTACH DATABASE ? AS src",
                         (f"file:{source.resolve().as_posix()}?mode=ro",))
        has_src = source is not None

        for table in TABLES:
            info: dict = {}
            if not _has_table(conn, "main", table):
                info["rows"] = 0
                info["missing"] = True
                res["tables"][table] = info
                res["checks"].append(
                    {"name": f"{table}_exists", "ok": False, "detail": "目标库缺表"})
                continue
            info["rows"] = int(conn.execute(
                f"SELECT COUNT(*) FROM main.{table}").fetchone()[0])
            lo, hi = conn.execute(
                f"SELECT MIN(trade_date), MAX(trade_date) FROM main.{table}"
            ).fetchone()
            info["min_date"], info["max_date"] = lo, hi

            # 1. 行数对源（stock_daily 按设计保留 Baostock 前复权，不比 T3 行数）
            if table == "stock_daily":
                # 来源是 canonical 库自身（Baostock 前复权），只校验非空
                res["checks"].append({
                    "name": "stock_daily_nonempty", "ok": info["rows"] > 0,
                    "detail": f"rows={info['rows']}（Baostock 前复权，独立于 T3）",
                })
                if has_src and _has_table(conn, "src", table):
                    info["source_rows"] = int(conn.execute(
                        f"SELECT COUNT(*) FROM src.{table}").fetchone()[0])
                    info["source_note"] = "stock_daily 用 Baostock，不比行数"
            elif has_src and _has_table(conn, "src", table):
                src_rows = int(conn.execute(
                    f"SELECT COUNT(*) FROM src.{table}").fetchone()[0])
                info["source_rows"] = src_rows
                if table == "lhb_seat":
                    src_keys = int(conn.execute(
                        f"SELECT COUNT(*) FROM (SELECT DISTINCT code, trade_date "
                        f"FROM src.{table})").fetchone()[0])
                    info["source_keys"] = src_keys
                    ok = info["rows"] <= src_rows and info["rows"] >= src_keys
                    detail = f"rows={info['rows']} src_rows={src_rows} src_keys={src_keys}"
                else:
                    ok = info["rows"] == src_rows
                    detail = f"rows={info['rows']} src={src_rows}"
                res["checks"].append(
                    {"name": f"{table}_rows_match_source", "ok": ok, "detail": detail})

            # 2. 主键唯一（lhb_seat 无主键：同股同日多席位合法，改查整行重复）
            if table == "lhb_seat":
                all_cols = [r[1] for r in conn.execute(
                    f"PRAGMA main.table_info({table})")]
                dup = _dup_keys(conn, "main", table, tuple(all_cols))
                info["duplicate_rows"] = dup
                res["checks"].append({
                    "name": f"{table}_row_unique", "ok": dup == 0,
                    "detail": f"dup_rows={dup}",
                })
            else:
                cols = PK[table]
                dup = _dup_keys(conn, "main", table, cols)
                info["pk_duplicates"] = dup
                res["checks"].append({
                    "name": f"{table}_pk_unique", "ok": dup == 0,
                    "detail": f"dup_keys={dup}",
                })

            # 3. as_of 覆盖率
            total = info["rows"]
            covered = int(conn.execute(
                f"SELECT COUNT(*) FROM main.{table} "
                f"WHERE as_of IS NOT NULL AND as_of <> ''").fetchone()[0])
            info["as_of_coverage"] = (covered / total) if total else 1.0
            res["checks"].append({
                "name": f"{table}_as_of_full",
                "ok": covered == total,
                "detail": f"{covered}/{total}",
            })
            res["tables"][table] = info

        # 3b. v0.2 主数据两表：行数>0、主键唯一、as_of 全覆盖、行业外键、is_st 分布
        for table in MASTER_TABLES:
            info: dict = {}
            if not _has_table(conn, "main", table):
                info["rows"] = 0
                info["missing"] = True
                res["tables"][table] = info
                res["checks"].append(
                    {"name": f"{table}_exists", "ok": False, "detail": "目标库缺表"})
                continue
            info["rows"] = int(conn.execute(
                f"SELECT COUNT(*) FROM main.{table}").fetchone()[0])
            info["min_date"], info["max_date"] = None, None
            res["checks"].append({
                "name": f"{table}_nonempty", "ok": info["rows"] > 0,
                "detail": f"rows={info['rows']}",
            })
            dup = _dup_keys(conn, "main", table, ("code",))
            info["pk_duplicates"] = dup
            res["checks"].append({
                "name": f"{table}_pk_unique", "ok": dup == 0,
                "detail": f"dup_keys={dup}",
            })
            total = info["rows"]
            covered = int(conn.execute(
                f"SELECT COUNT(*) FROM main.{table} "
                f"WHERE as_of IS NOT NULL AND as_of <> ''").fetchone()[0])
            info["as_of_coverage"] = (covered / total) if total else 0.0
            res["checks"].append({
                "name": f"{table}_as_of_full", "ok": total > 0 and covered == total,
                "detail": f"{covered}/{total}",
            })
            res["tables"][table] = info

        # stock_meta.is_st 分布（布尔落地：0/1）
        if _has_table(conn, "main", "stock_meta"):
            dist = {str(k): int(v) for k, v in conn.execute(
                "SELECT is_st, COUNT(*) FROM main.stock_meta GROUP BY is_st")}
            res["is_st"] = dist
            bad = int(conn.execute(
                "SELECT COUNT(*) FROM main.stock_meta "
                "WHERE is_st NOT IN (0, 1)").fetchone()[0])
            res["checks"].append({
                "name": "stock_meta_is_st_boolean", "ok": bad == 0,
                "detail": f"dist={dist} non_boolean={bad}",
            })

        # stock_industry.sector_code 外键：必须能在 sector_daily.sector_code 找到
        if (_has_table(conn, "main", "stock_industry")
                and _has_table(conn, "main", "sector_daily")):
            orphans = int(conn.execute(
                "SELECT COUNT(*) FROM main.stock_industry i "
                "WHERE NOT EXISTS (SELECT 1 FROM main.sector_daily s "
                "WHERE s.sector_code = i.sector_code)").fetchone()[0])
            orphan_sectors = [r[0] for r in conn.execute(
                "SELECT DISTINCT i.sector_code FROM main.stock_industry i "
                "WHERE NOT EXISTS (SELECT 1 FROM main.sector_daily s "
                "WHERE s.sector_code = i.sector_code) LIMIT 10")]
            res["industry_orphans"] = orphans
            res["checks"].append({
                "name": "stock_industry_sector_fk", "ok": orphans == 0,
                "detail": f"orphans={orphans} sectors={orphan_sectors}",
            })

        # 4. 11 档涨跌分布
        for d in dates:
            vals = [r[0] for r in conn.execute(
                "SELECT pct_chg FROM main.stock_daily "
                "WHERE trade_date=? AND pct_chg IS NOT NULL", (d,))]
            total = int(conn.execute(
                "SELECT COUNT(*) FROM main.stock_daily WHERE trade_date=?",
                (d,)).fetchone()[0])
            buckets = bucket_counts(vals)
            s = sum(buckets.values())
            res["breadth"].append({
                "date": d, "rows_total": total, "sample_non_null": len(vals),
                "buckets": buckets, "bucket_sum": s,
                "sum_equals_sample": s == len(vals) and len(vals) > 0,
            })
            res["checks"].append({
                "name": f"breadth_{d}", "ok": s == len(vals) and len(vals) > 0,
                "detail": f"sum={s} sample={len(vals)} rows={total}",
            })
    finally:
        conn.close()
    res["ok"] = all(c["ok"] for c in res["checks"])
    return res


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="canonical 库校验")
    ap.add_argument("--db", required=True)
    ap.add_argument("--source", default=None, help="T3 源库（只读）；省略则跳过行数对源")
    ap.add_argument("--dates", default=",".join(DEFAULT_DATES),
                    help="逗号分隔的抽样交易日，默认 3 个")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    dates = [d.strip() for d in args.dates.split(",") if d.strip()]
    res = verify(Path(args.db), Path(args.source) if args.source else None, dates)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    print(f"db     = {res['db']}")
    print(f"source = {res['source']}")
    print(f"{'table':<16}{'rows':>12}{'src':>12}{'dup':>8}{'as_of':>8}"
          f"  {'min_date':<12}{'max_date':<12}")
    for t, v in res["tables"].items():
        dup = v.get("pk_duplicates", v.get("duplicate_rows", "-"))
        print(f"{t:<16}{v['rows']:>12}{v.get('source_rows', '-'):>12}"
              f"{dup:>8}"
              f"{v.get('as_of_coverage', 0) * 100:>7.1f}%"
              f"  {str(v.get('min_date')):<12}{str(v.get('max_date')):<12}")
    if "is_st" in res:
        print(f"\nis_st 分布：{res['is_st']}")
    if "industry_orphans" in res:
        print(f"行业孤儿（sector_code 不在 sector_daily）：{res['industry_orphans']}")
    for b in res["breadth"]:
        print(f"\n涨跌分布 {b['date']}：当日行数={b['rows_total']}，"
              f"有效样本(pct_chg 非空)={b['sample_non_null']}")
        for name, n in b["buckets"].items():
            print(f"  {name:<8}{n:>6}")
        print(f"  {'合计':<8}{b['bucket_sum']:>6}  "
              f"合计=样本数: {b['sum_equals_sample']}")

    failed = [c for c in res["checks"] if not c["ok"]]
    print(f"\n检查项 {len(res['checks'])} 个，失败 {len(failed)} 个")
    for c in failed:
        print(f"  FAIL {c['name']}: {c['detail']}")
    print("RESULT:", "PASS" if res["ok"] else "FAIL")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
