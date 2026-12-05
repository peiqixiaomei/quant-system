"""落地校验：各表行数/日期范围、主键重复、11 档涨跌分布合计=样本数。

用法：
  python -m data.migrate.verify --date 2026-12-04
  python -m data.migrate.verify --date 2026-12-04 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from data.migrate import schema as S

# 11 档：左闭右开，两端开区间。与 backend/app.py 的 BUCKETS 同构，但这里显式表达区间。
BUCKETS = [
    ("<=-10", None, -10), ("-10~-7", -10, -7), ("-7~-5", -7, -5),
    ("-5~-3", -5, -3), ("-3~-1", -3, -1), ("-1~1", -1, 1),
    ("1~3", 1, 3), ("3~5", 3, 5), ("5~7", 5, 7), ("7~10", 7, 10),
    (">=10", 10, None),
]

PK = {
    "stock_daily": ("code", "trade_date"),
    "limit_up_pool": ("code", "trade_date"),
    "fund_flow": ("code", "trade_date"),
    "sector_daily": ("sector_code", "trade_date"),
}


def bucket_counts(vals: list[float]) -> dict[str, int]:
    out = {}
    for name, lo, hi in BUCKETS:
        n = 0
        for v in vals:
            if lo is not None and v < lo:
                continue
            if hi is not None and v >= hi:
                continue
            n += 1
        out[name] = n
    return out


def verify(db: str, date: str | None = None) -> dict:
    c = S.connect(db, readonly=True)
    res: dict = {"db": str(db), "tables": {}, "checks": []}

    for t in ("stock_daily", "limit_up_pool", "fund_flow", "sector_daily", "lhb_seat"):
        n = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        lo, hi = c.execute(f"SELECT MIN(trade_date), MAX(trade_date) FROM {t}").fetchone()
        res["tables"][t] = {"rows": n, "min_date": lo, "max_date": hi}
        if t in PK:
            cols = PK[t]
            expr = ",".join(cols)
            dup = c.execute(
                f"SELECT COUNT(*) FROM (SELECT {expr} FROM {t} GROUP BY {expr} HAVING COUNT(*)>1)"
            ).fetchone()[0]
            res["tables"][t]["pk_duplicates"] = dup
            res["checks"].append({
                "name": f"{t}_pk_unique", "ok": dup == 0, "detail": f"dup_keys={dup}",
            })

    if date:
        vals = [r[0] for r in c.execute(
            "SELECT pct_chg FROM stock_daily WHERE trade_date=? AND pct_chg IS NOT NULL",
            (date,)).fetchall()]
        total_rows = c.execute(
            "SELECT COUNT(*) FROM stock_daily WHERE trade_date=?", (date,)).fetchone()[0]
        buckets = bucket_counts(vals)
        s = sum(buckets.values())
        res["breadth"] = {
            "date": date,
            "rows_total": total_rows,
            "sample_non_null_pct": len(vals),
            "buckets": buckets,
            "bucket_sum": s,
            "sum_equals_sample": s == len(vals),
        }
        res["checks"].append({
            "name": "breadth_sum_equals_sample",
            "ok": s == len(vals),
            "detail": f"sum={s} sample={len(vals)}",
        })
    c.close()
    return res


def main(argv=None) -> int:
    # Windows 控制台默认 GBK，强制 UTF-8 以免中文乱码
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(S.DEFAULT_DB))
    ap.add_argument("--date", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    res = verify(args.db, args.date)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if all(x["ok"] for x in res["checks"]) else 1

    print(f"db = {res['db']}")
    print(f"{'table':<16}{'rows':>12}  {'min_date':<12}{'max_date':<12}{'pk_dup':>7}")
    for t, v in res["tables"].items():
        print(f"{t:<16}{v['rows']:>12}  {str(v['min_date']):<12}{str(v['max_date']):<12}"
              f"{v.get('pk_duplicates', '-'):>7}")
    if "breadth" in res:
        b = res["breadth"]
        print(f"\n涨跌分布 {b['date']}：当日行数={b['rows_total']}，"
              f"有效样本(pct_chg 非空)={b['sample_non_null_pct']}")
        for name, n in b["buckets"].items():
            print(f"  {name:<8}{n:>6}")
        print(f"  {'合计':<8}{b['bucket_sum']:>6}  合计=样本数: {b['sum_equals_sample']}")
    print("\nchecks:")
    for x in res["checks"]:
        print(f"  [{'PASS' if x['ok'] else 'FAIL'}] {x['name']}: {x['detail']}")
    return 0 if all(x["ok"] for x in res["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
