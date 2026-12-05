"""修复「除权日 adj_factor 晚标一天」的存量行（默认 dry-run，不写库）。

根因（已定案，不再论证）：除权日当天 OHLC 已是除权后的新基准、交易所 pre_close 也
已按除权调整，但 adj_factor 还停在除权前的旧值；次日 adj 恰好是新值。表现为
``pre_close == prev_close × adj_t / adj_next``，巡检记为
``pre_close_adj_boundary_off_by_one``。

修法：整行重定基到次日基准 —— ``k = adj_next / adj_t``，
``open/high/low/close/pre_close`` 全部 × k，``adj_factor`` 设为 ``adj_next``，
``pct_chg`` 保持不变（源端 pct 已按交易所除权口径给出）。

判据是通用比率式，不硬编码任何股票代码（全部满足）：
  1. ``adj_t == prev_adj``（当日因子没切）；
  2. ``adj_next != adj_t``（次日因子确实变了）；
  3. ``pre_close != prev_close`` 且 ``pre_close ≈ prev_close × adj_t / adj_next``
     （容差 ``max(1e-4, |expected|*1e-4)``）。
未命中但 ``pre_close`` 与 ``prev_close`` 偏离超 ``max(0.011, |prev_close|*1e-4)`` 的
除权边界行，只打 warning，保留源值。

用法::

    python -m data.quality.repair_preclose --db C:/.../quant.db            # dry-run
    python -m data.quality.repair_preclose --db C:/.../quant.db --apply    # 写库

安全约束：
- 只读打开做扫描；``--apply`` 才以读写模式重开并写库；
- 不 import baostock、零网络请求；
- 只改命中行的价格列与 adj_factor，不动其它列；
- 同股缺口（如 002087.SZ 2024-06-13 缺行）只报告、不补：旧库是另一种复权基准，
  contracts G2 禁止混用。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

PRICE_TOL = Decimal("0.011")
REL_TOL = Decimal("1e-4")
RATIO_TOL = Decimal("1e-4")
PRICE_QUANT = Decimal("0.00000001")
ADJ_QUANT = Decimal("0.000001")
PRICE_COLUMNS = ("open", "high", "low", "close", "pre_close")
SCAN_SQL = """
WITH lagged AS (
    SELECT code, trade_date, open, high, low, close, pre_close, pct_chg, adj_factor, volume,
           LAG(close)      OVER w AS prev_close,
           LAG(adj_factor) OVER w AS prev_adj,
           LAG(trade_date) OVER w AS prev_date,
           LEAD(adj_factor) OVER w AS next_adj,
           LEAD(trade_date) OVER w AS next_date
    FROM stock_daily
    WINDOW w AS (PARTITION BY code ORDER BY trade_date)
)
SELECT * FROM lagged
WHERE prev_date IS NOT NULL
  AND volume IS NOT NULL AND TRIM(CAST(volume AS TEXT)) <> '' AND volume > 0
ORDER BY code, trade_date
"""


def _dec(v) -> Decimal | None:
    if v is None:
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def _q(v: Decimal, quant: Decimal) -> Decimal:
    return v.quantize(quant, rounding=ROUND_HALF_UP)


def classify(row) -> tuple[str, Decimal | None, str]:
    """判定单行：返回 (kind, k, note)。

    kind ∈ {"rebase", "warn", "ok"}。纯函数，只依赖传入行。
    """
    pre, prev_close = _dec(row["pre_close"]), _dec(row["prev_close"])
    adj_t, prev_adj = _dec(row["adj_factor"]), _dec(row["prev_adj"])
    adj_next = _dec(row["next_adj"])
    if pre is None or prev_close is None or prev_close <= 0:
        return "ok", None, ""
    if adj_t is None or adj_next is None or adj_t <= 0 or adj_next <= 0:
        return "ok", None, ""
    if adj_next == adj_t:
        return "ok", None, ""
    expected = prev_close * adj_t / adj_next
    tol = max(PRICE_TOL, abs(prev_close) * REL_TOL)
    off_prev = abs(pre - prev_close) > tol
    ratio_tol = max(RATIO_TOL, abs(expected) * RATIO_TOL)
    hit = (off_prev and prev_adj is not None and _dec(prev_adj) == adj_t
           and abs(pre - expected) <= ratio_tol)
    if hit:
        return "rebase", adj_next / adj_t, "adj_t 未切、pre_close 已按新基准"
    if off_prev and prev_adj is not None and _dec(prev_adj) == adj_t:
        return "warn", None, "除权边界 pre_close 偏离，保留源值"
    return "ok", None, ""


def scan(con: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """扫描全库，返回 (命中重定基行, 告警行)。只读。"""
    hits: list[dict] = []
    warns: list[dict] = []
    for row in con.execute(SCAN_SQL):
        kind, k, note = classify(row)
        if kind == "ok":
            continue
        item = {c: row[c] for c in row.keys()}
        if kind == "warn":
            warns.append({**item, "note": note})
            continue
        assert k is not None
        new = {c: (float(_q(_dec(row[c]) * k, PRICE_QUANT))
                   if row[c] is not None else None) for c in PRICE_COLUMNS}
        new["adj_factor"] = float(_q(_dec(row["adj_factor"]) * k, ADJ_QUANT))
        hits.append({**item, "k": str(k), "new": new, "note": note})
    return hits, warns


GAP_PCT_TOL = Decimal("1.0")


def find_gaps(con: sqlite3.Connection, hits: list[dict] | None = None) -> list[dict]:
    """报告同股缺口：相邻行跨 >=2 个自然日，且 pct_chg 与 pre_close 自洽、
    但与 prev_close 矛盾（说明中间缺了交易日）。

    判据：``|(close/prev_close-1)*100 - pct_chg| > 1pp`` 且
    ``|(close/pre_close-1)*100 - pct_chg| <= 1pp``。
    ``hits`` 中的行按重定基后的新值参与判断，避免把同一根因的副产物报成缺口。

    只报告、不补（旧库另一种复权基准，contracts G2 禁止混用）。
    """
    patched = {(h["code"], h["trade_date"]): h["new"] for h in (hits or [])}
    out = []
    for row in con.execute(SCAN_SQL):
        item = {c: row[c] for c in row.keys()}
        prev = patched.get((row["code"], row["prev_date"]))
        if prev is not None:
            # 上一行若也要重定基，LAG 取到的是旧基准，这里用新值判断衔接。
            item["prev_close"] = prev["close"]
        item.update(patched.get((row["code"], row["trade_date"]), {}))
        close, pre = _dec(item["close"]), _dec(item["pre_close"])
        prev_close, pct = _dec(item["prev_close"]), _dec(item["pct_chg"])
        if None in (close, pre, prev_close, pct) or pre <= 0 or prev_close <= 0:
            continue
        try:
            from datetime import date
            gap = (date.fromisoformat(str(row["trade_date"])[:10])
                   - date.fromisoformat(str(row["prev_date"])[:10])).days
        except (TypeError, ValueError):
            continue
        if gap < 2:
            continue
        chain = abs((close / prev_close - 1) * 100 - pct)
        own = abs((close / pre - 1) * 100 - pct)
        if chain > GAP_PCT_TOL and own <= GAP_PCT_TOL:
            out.append({**{c: item[c] for c in ("code", "trade_date", "prev_date",
                                                "prev_close", "pre_close", "close",
                                                "pct_chg")}})
    return out


def apply_fix(con: sqlite3.Connection, hits: list[dict]) -> int:
    """写库：只更新命中行的价格列与 adj_factor。"""
    n = 0
    with con:
        for h in hits:
            new = h["new"]
            con.execute(
                "UPDATE stock_daily SET open=?, high=?, low=?, close=?, pre_close=?, "
                "adj_factor=? WHERE code=? AND trade_date=?",
                (new["open"], new["high"], new["low"], new["close"], new["pre_close"],
                 new["adj_factor"], h["code"], h["trade_date"]),
            )
            n += 1
    return n


def _fmt(v) -> str:
    return "-" if v is None else str(v)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="修复除权日 adj_factor 晚标一天的存量行")
    ap.add_argument("--db", required=True, help="canonical 库路径")
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    path = Path(args.db)
    if not path.exists():
        print(f"数据库不存在: {path}", file=sys.stderr)
        return 2

    ro = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row
    try:
        hits, warns = scan(ro)
        gaps = find_gaps(ro, hits)
    finally:
        ro.close()

    if args.json:
        print(json.dumps({"hits": hits, "warns": warns, "gaps": gaps},
                         ensure_ascii=False, indent=2, default=str))
    else:
        print(f"{'[apply]' if args.apply else '[dry-run]'} {path}")
        print(f"重定基命中 {len(hits)} 行：")
        for h in hits:
            print(f"  {h['code']} {h['trade_date']}  adj {_fmt(h['adj_factor'])} -> "
                  f"{_fmt(h['new']['adj_factor'])}  k={h['k']}")
            for c in PRICE_COLUMNS:
                print(f"      {c:9s} {_fmt(h[c]):>14s} -> {_fmt(h['new'][c]):>14s}")
            print(f"      pct_chg   {_fmt(h['pct_chg']):>14s} (保持不变)")
        if warns:
            print(f"告警 {len(warns)} 行（保留源值）：")
            for w in warns:
                print(f"  {w['code']} {w['trade_date']} pre_close={_fmt(w['pre_close'])} "
                      f"prev_close={_fmt(w['prev_close'])} — {w['note']}")
        print(f"缺口 {len(gaps)} 行（只报告、不补）：")
        for g in gaps:
            print(f"  {g['code']} {g['trade_date']} 上一交易日 {g['prev_date']} "
                  f"close={_fmt(g['prev_close'])} pre_close={_fmt(g['pre_close'])}")

    if not args.apply:
        print("dry-run：未写库。加 --apply 才写。")
        return 0
    if not hits:
        print("无命中，未写库。")
        return 0
    rw = sqlite3.connect(str(path))
    try:
        n = apply_fix(rw, hits)
    finally:
        rw.close()
    print(f"已写入 {n} 行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
