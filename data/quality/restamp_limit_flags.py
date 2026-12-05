"""按当前 band 模型重算 ``is_limit_up`` / ``is_limit_down``（默认 dry-run，不写库）。

背景
----
沪深主板 ST 的涨跌幅限制自 ``ST_BAND_WIDEN_DATE = 2026-07-06`` 起由 5% 放宽到 10%
（依据见 ``data/limits.py``，沪深同断点）。``data/backfill/backfill.py`` 与巡检
``limit.py`` 的价格判定都已按交易日取值，但 2026-07-06 之前写入的存量行仍按 5% 标过——表现为巡检
``flag_mismatch_rows`` 与 ``band_model_stale_rows`` 非零。回填收尾若不先重算这两列，
巡检会把这些存量错标当成「重算失败」。本工具负责这次重算。

口径
----
**纯价格派生**，与 ``data/backfill/backfill.py:279`` 写库时同一条口径：

    band = limit_band_pct(code, is_st, trade_date)      # data.limits 生产函数，原样调用
    is_limit_up   = is_limit_up(close, high, pre_close, band)    # 含 eps=0.011
    is_limit_down = is_limit_down(close, low, pre_close, band)

- **逐行**取该行 ``is_st`` 与 ``trade_date``（#21 修的正是「按整只 code 只算一次」）。
- 不用 ``limit_up_pool`` 覆盖：池是**触板口径**（摸到涨停即入池），与「收盘仍封在
  涨跌停价」不是同一语义。池覆盖只存在于增量 ingest 的 ``recompute_derived``，与回填
  写库口径不自洽；用它重算会把大量触板未封板的行也标成涨停。实测（canonical 只读，
  2026-12-06 快照，随回填漂移）：纯价格约 615 行变化，加池覆盖约 4.5 万行 / 3,500 码，
  二者在本库互斥。
- 只改 ``is_limit_up`` / ``is_limit_down`` 两列。**不碰** pre_close / pct_chg /
  adj_factor / OHLC / 其它任何列。只对值会变的行发 UPDATE（不动的行不写）。

可判定行
--------
与巡检 ``_BASE`` 同口径：``pre_close > 0``、``high/low`` 非空、非停牌
（``volume`` 非空且 > 0）。停牌行 ``is_limit_up/down`` 理论上应恒 0，但本工具不改
不可判定行，避免把 NULL 价格误判成「撤标」。

用法::

    python -m data.quality.restamp_limit_flags --db <path>            # dry-run
    python -m data.quality.restamp_limit_flags --db <path> --apply    # 写库
    python -m data.quality.restamp_limit_flags --db <path> --codes 000010.SZ ...
    python -m data.quality.restamp_limit_flags --db <path> --samples 20 --json

安全约束：默认只读打开；``--apply`` 才以读写模式重开。不 import baostock、零网络。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from data.limits import is_limit_down, is_limit_up, limit_band_pct

SCAN_COLUMNS = ("code", "trade_date", "high", "low", "close", "pre_close",
                "is_st", "is_limit_up", "is_limit_down")
BASE_WHERE = ("pre_close > 0 AND volume IS NOT NULL AND TRIM(CAST(volume AS TEXT)) <> '' "
              "AND volume > 0 AND high IS NOT NULL AND low IS NOT NULL")


def _flag(v) -> int:
    """库内 BOOLEAN/NULL -> 0/1。NULL 视为未标（0）。"""
    return 1 if v else 0


def compute_row(code: str, trade_date: str, high, low, close, pre_close, is_st
                ) -> tuple[int, int]:
    """单行新 (is_limit_up, is_limit_down)。纯函数，判据原样转发 data.limits。"""
    band = limit_band_pct(code, bool(is_st), trade_date=trade_date)
    up = 1 if is_limit_up(close, high, pre_close, band) else 0
    dn = 1 if is_limit_down(close, low, pre_close, band) else 0
    return up, dn


def scan(con: sqlite3.Connection, codes: list[str] | None = None) -> dict:
    """扫描并比对，返回统计 + 变化行明细。只读，不写库。"""
    sql = f"SELECT {', '.join(SCAN_COLUMNS)} FROM stock_daily WHERE {BASE_WHERE}"
    args: tuple = ()
    if codes:
        ph = ",".join("?" * len(codes))
        sql += f" AND code IN ({ph})"
        args = tuple(codes)
    sql += " ORDER BY code, trade_date"

    scanned = 0
    changed: list[dict] = []
    for r in con.execute(sql, args):
        scanned += 1
        new_up, new_dn = compute_row(r["code"], r["trade_date"], r["high"], r["low"],
                                     r["close"], r["pre_close"], r["is_st"])
        old_up, old_dn = _flag(r["is_limit_up"]), _flag(r["is_limit_down"])
        if new_up == old_up and new_dn == old_dn:
            continue
        changed.append({
            "code": r["code"], "trade_date": r["trade_date"],
            "pre_close": r["pre_close"], "high": r["high"], "low": r["low"],
            "close": r["close"], "is_st": _flag(r["is_st"]),
            "old_up": old_up, "new_up": new_up,
            "old_dn": old_dn, "new_dn": new_dn,
        })

    return {"scanned": scanned, "changed": changed, "stats": _summarize(changed)}


def _summarize(changed: list[dict]) -> dict:
    """按断点/方向/补撤聚合。断点取 data.limits.ST_BAND_WIDEN_DATE。"""
    from data.limits import ST_BAND_WIDEN_DATE

    def split(pred):
        return (sum(1 for c in changed if c["trade_date"] < ST_BAND_WIDEN_DATE and pred(c)),
                sum(1 for c in changed if c["trade_date"] >= ST_BAND_WIDEN_DATE and pred(c)))

    up_rows = [c for c in changed if c["old_up"] != c["new_up"]]
    dn_rows = [c for c in changed if c["old_dn"] != c["new_dn"]]
    up_add = [c for c in up_rows if c["new_up"] and not c["old_up"]]
    up_rem = [c for c in up_rows if c["old_up"] and not c["new_up"]]
    dn_add = [c for c in dn_rows if c["new_dn"] and not c["old_dn"]]
    dn_rem = [c for c in dn_rows if c["old_dn"] and not c["new_dn"]]
    before, after = split(lambda c: True)
    return {
        "changed_rows": len(changed),
        "changed_codes": len({c["code"] for c in changed}),
        "before_break_date_rows": before,
        "after_break_date_rows": after,
        "break_date": ST_BAND_WIDEN_DATE,
        "up_changed_rows": len(up_rows),
        "up_added_rows": len(up_add),
        "up_removed_rows": len(up_rem),
        "down_changed_rows": len(dn_rows),
        "down_added_rows": len(dn_add),
        "down_removed_rows": len(dn_rem),
    }


def apply_fix(con: sqlite3.Connection, changed: list[dict]) -> int:
    """只对值会变的行发参数化 UPDATE，只写 is_limit_up / is_limit_down 两列。"""
    n = 0
    with con:
        for c in changed:
            con.execute(
                "UPDATE stock_daily SET is_limit_up=?, is_limit_down=?"
                " WHERE code=? AND trade_date=?",
                (c["new_up"], c["new_dn"], c["code"], c["trade_date"]),
            )
            n += 1
    return n


def _fmt(v) -> str:
    return "-" if v is None else str(v)


def _print_report(path: Path, result: dict, samples: int) -> None:
    st = result["stats"]
    print(f"[dry-run] {path}")
    print(f"可判定行 {result['scanned']}，会变 {st['changed_rows']} 行 / "
          f"{st['changed_codes']} 码")
    print(f"  断点前（< {st['break_date']}） {st['before_break_date_rows']} 行；"
          f"断点起（>= {st['break_date']}） {st['after_break_date_rows']} 行")
    print(f"  is_limit_up   变 {st['up_changed_rows']} 行"
          f"（补 {st['up_added_rows']} / 撤 {st['up_removed_rows']}）")
    print(f"  is_limit_down 变 {st['down_changed_rows']} 行"
          f"（补 {st['down_added_rows']} / 撤 {st['down_removed_rows']}）")
    shown = result["changed"][:samples]
    if shown:
        print(f"前 {len(shown)} 行明细：")
        print(f"  {'code':11s} {'trade_date':10s} {'pre_close':>10s} {'high':>8s} "
              f"{'low':>8s} {'close':>8s} {'up':>6s} {'dn':>6s}")
        for c in shown:
            up = f"{c['old_up']}->{c['new_up']}"
            dn = f"{c['old_dn']}->{c['new_dn']}"
            print(f"  {c['code']:11s} {c['trade_date']:10s} "
                  f"{_fmt(c['pre_close']):>10s} {_fmt(c['high']):>8s} "
                  f"{_fmt(c['low']):>8s} {_fmt(c['close']):>8s} {up:>6s} {dn:>6s}")
    elif not result["changed"]:
        print("无可变行：is_limit_up/down 已与当前 band 模型一致。")


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="按当前 band 模型重算 is_limit_up/down")
    ap.add_argument("--db", required=True, help="canonical 库路径")
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run）")
    ap.add_argument("--codes", nargs="*", default=None, help="只处理指定契约代码")
    ap.add_argument("--samples", type=int, default=10, help="明细行数上限")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    path = Path(args.db)
    if not path.exists():
        print(f"数据库不存在: {path}", file=sys.stderr)
        return 2

    ro = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row
    try:
        result = scan(ro, args.codes)
    finally:
        ro.close()

    written = 0
    if args.apply and result["changed"]:
        rw = sqlite3.connect(str(path))
        try:
            written = apply_fix(rw, result["changed"])
        finally:
            rw.close()

    if args.json:
        payload = {
            "db": str(path), "apply": args.apply, "written": written,
            "scanned": result["scanned"], "stats": result["stats"],
            "changed": result["changed"][: args.samples],
            "changed_total": len(result["changed"]),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0

    _print_report(path, result, args.samples)
    if not args.apply:
        print("dry-run：未写库。加 --apply 才写。")
    elif written:
        print(f"已写入 {written} 行（仅 is_limit_up / is_limit_down）。")
    else:
        print("无可变行，未写库。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
