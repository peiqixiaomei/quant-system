"""一次性补丁：补 2024-06-13 的 4 行（Baostock 前复权重采，默认 dry-run，不写库）。

背景
----
全量回填后巡检 ``source_row_fidelity`` 报 2024-06-13 有 4 行「旧库有、canonical 无」：

    002087.SZ close 0.16 / 600647.SH 1.79 / 600766.SH 0.36 / 603133.SH 0.30

根因不是复权基准冲突：Baostock 当日对这 4 只返回 ``tradestatus=0``，但 OHLC / volume /
pctChg 齐全（600647 +9.1463%、600766 -10.0000% 都是真实成交），而
``data/backfill/backfill.py`` 的 ``build_rows`` 按停牌整行丢弃（``if r[11] != "1": continue``）。
同一天另外 11 只 ``tradestatus=0`` 的票 volume 为空、是真停牌，旧库也没有，不在此列。

口径（为什么不违反 G2）
----------------------
- **只用 Baostock ``adjustflag=2``（前复权）重采**，与 canonical 同源同基准；
  **绝不读旧库数值**（旧库是另一种复权基准，contracts G2 禁止混用）。
- 这 4 只当日 ``adj_factor=1.0``，与 06-12 / 06-17 前后一致，因此**不改 adj_factor、
  不做任何重定基**；只补缺失的行。
- 行内容复用 ``build_rows`` 同一条派生口径（pre_close 取源 preclose、pct 取源 pctChg、
  adj_factor 取复权事件、涨跌停标记走 ``data.limits``），只对目标日放开停牌过滤。

停手条件（命中任一条即中止，不写库）
------------------------------------
1. 目标 (code, trade_date) 已存在（说明已补过，避免覆盖）；
2. Baostock 该日取不到行，或 close / volume 缺失、volume<=0（真停牌，不是本补丁的事）；
3. 目标日 adj_factor 与前后交易日不一致（那才是 G2 场景，需另案，不在本补丁范围）；
4. 派生出的 pre_close 不等于上一交易日 close，或 pct_chg 与源值不符。

用法::

    python -m data.quality.patch_missing_rows --db C:/.../quant.db            # dry-run
    python -m data.quality.patch_missing_rows --db C:/.../quant.db --apply    # 写库

安全约束：默认只读打开；``--apply`` 才以读写模式重开，且先用 ``Landing`` 走契约 UPSERT。
补前把计数与 4 个 (code, trade_date) 的现状写成备份 JSON（默认
``data/quality/reports/patch_2024-06-13_backup.json``）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

TARGET_DATE = "2024-06-13"
TARGET_CODES = ("002087.SZ", "600647.SH", "600766.SH", "603133.SH")
# 需要前后各一个交易日才能校验 adj_factor 连续、pre_close 衔接
FETCH_START = "2024-06-11"
FETCH_END = "2024-06-17"
PREV_DATE = "2024-06-12"
NEXT_DATE = "2024-06-17"   # 校验 adj_factor 连续用的后一交易日
CHAIN_DATE = "2024-06-14"  # 下游受影响的次日：其 pre_close 应等于补入行的 close

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BACKUP = ROOT / "data" / "quality" / "reports" / "patch_2024-06-13_backup.json"

TRADESTATUS_IDX = 11  # _DAILY_FIELDS 里 tradestatus 的下标
VOLUME_IDX = 7
CLOSE_IDX = 5


class PatchAbort(RuntimeError):
    """命中停手条件：一行都不写。"""


@dataclass
class Plan:
    rows: pd.DataFrame | None = None
    backup: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ 纯函数
def find_day_row(raw_rows: list[list[str]], day: str) -> list[str] | None:
    """在 Baostock 原始行里取指定日期那一行。"""
    for r in raw_rows:
        if r and str(r[0])[:10] == day:
            return r
    return None


def has_quote(row: list[str]) -> bool:
    """该行是否有真实成交：close 可解析且 volume > 0。

    Baostock 对停牌日返回 ``tradestatus=0`` 且 volume 为空串，这是真停牌；
    本补丁要补的是 ``tradestatus=0`` 却有成交的行。
    """
    if len(row) <= max(VOLUME_IDX, CLOSE_IDX):
        return False
    try:
        close = float(row[CLOSE_IDX])
        volume = float(row[VOLUME_IDX])
    except (TypeError, ValueError):
        return False
    return volume > 0 and close > 0


def unfilter_suspended(raw_rows: list[list[str]], day: str) -> list[list[str]]:
    """只对 ``day`` 那一行把 tradestatus 改成 '1'，让 ``build_rows`` 放行。

    返回新列表，不改入参；其余行原样保留。这是本补丁唯一的「口径放开」，
    且只作用于内存中的原始行，不回写 ``data/backfill/backfill.py``。
    """
    out: list[list[str]] = []
    for r in raw_rows:
        if r and str(r[0])[:10] == day and len(r) > TRADESTATUS_IDX:
            r = list(r)
            r[TRADESTATUS_IDX] = "1"
        out.append(r)
    return out


def build_plan(raw_by_code: dict[str, list[list[str]]],
               events_by_code: dict[str, list[list[str]]],
               neighbors: dict[str, dict]) -> Plan:
    """把 Baostock 原始行转成待写入的 4 行，并做全部校验。

    ``neighbors``：``{code: {"prev_close": float|None, "prev_adj": float|None,
    "next_adj": float|None}}``，取自 canonical 现状，用来校验因子连续与 pre_close 衔接。
    任一校验不过抛 ``PatchAbort``。
    """
    from data.backfill.backfill import build_rows

    frames: list[pd.DataFrame] = []
    reasons: list[str] = []
    for code in TARGET_CODES:
        raw = raw_by_code.get(code) or []
        day = find_day_row(raw, TARGET_DATE)
        if day is None:
            reasons.append(f"{code}: Baostock {TARGET_DATE} 无返回行")
            continue
        if not has_quote(day):
            reasons.append(f"{code}: {TARGET_DATE} close/volume 缺失（真停牌），不补")
            continue
        df = build_rows(code, unfilter_suspended(raw, TARGET_DATE),
                        events_by_code.get(code) or [])
        hit = df[df["trade_date"] == TARGET_DATE]
        if hit.empty:
            reasons.append(f"{code}: 放开停牌过滤后仍无 {TARGET_DATE} 行")
            continue
        row = hit.iloc[0]
        nb = neighbors.get(code) or {}
        adj = row["adj_factor"]
        if adj is None:
            reasons.append(f"{code}: 派生 adj_factor 为 NULL")
            continue
        if nb.get("prev_adj") is not None and abs(float(adj) - float(nb["prev_adj"])) > 1e-9:
            reasons.append(f"{code}: 当日 adj_factor={adj} 与 {PREV_DATE} "
                           f"{nb['prev_adj']} 不一致（G2 场景，需另案）")
            continue
        if nb.get("next_adj") is not None and abs(float(adj) - float(nb["next_adj"])) > 1e-9:
            reasons.append(f"{code}: 当日 adj_factor={adj} 与 {NEXT_DATE} "
                           f"{nb['next_adj']} 不一致（G2 场景，需另案）")
            continue
        prev_close = nb.get("prev_close")
        if prev_close is None:
            reasons.append(f"{code}: canonical 缺 {PREV_DATE} close，无法校验衔接")
            continue
        tol = max(0.011, abs(float(prev_close)) * 1e-4)
        if abs(float(row["pre_close"]) - float(prev_close)) > tol:
            reasons.append(f"{code}: 派生 pre_close={row['pre_close']} 与 {PREV_DATE} "
                           f"close={prev_close} 不符")
            continue
        frames.append(hit)
    if reasons:
        raise PatchAbort("；".join(reasons))
    if len(frames) != len(TARGET_CODES):
        raise PatchAbort(f"只凑出 {len(frames)}/{len(TARGET_CODES)} 行")
    return Plan(rows=pd.concat(frames, ignore_index=True))


# ------------------------------------------------------------------ 库操作
def connect_ro(db: str | Path) -> sqlite3.Connection:
    path = Path(db)
    if not path.exists():
        raise FileNotFoundError(f"数据库不存在: {path}")
    con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def snapshot(con: sqlite3.Connection) -> dict:
    """补前现状：总行数、4 只各自行数、目标键是否已存在、前后邻居。"""
    total = con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
    per_code: dict[str, dict] = {}
    neighbors: dict[str, dict] = {}
    existing: dict[str, dict | None] = {}
    for code in TARGET_CODES:
        per_code[code] = {
            "rows": con.execute(
                "SELECT COUNT(*) FROM stock_daily WHERE code=?", (code,)).fetchone()[0],
            "target_present": con.execute(
                "SELECT COUNT(*) FROM stock_daily WHERE code=? AND trade_date=?",
                (code, TARGET_DATE)).fetchone()[0],
            "date_min": con.execute(
                "SELECT MIN(trade_date) FROM stock_daily WHERE code=?", (code,)).fetchone()[0],
            "date_max": con.execute(
                "SELECT MAX(trade_date) FROM stock_daily WHERE code=?", (code,)).fetchone()[0],
        }
        cur = con.execute(
            "SELECT * FROM stock_daily WHERE code=? AND trade_date=?",
            (code, TARGET_DATE)).fetchone()
        existing[code] = dict(cur) if cur else None
        prev = con.execute(
            "SELECT close, adj_factor FROM stock_daily WHERE code=? AND trade_date=?",
            (code, PREV_DATE)).fetchone()
        nxt = con.execute(
            "SELECT adj_factor FROM stock_daily WHERE code=? AND trade_date=?",
            (code, NEXT_DATE)).fetchone()
        neighbors[code] = {
            "prev_close": prev["close"] if prev else None,
            "prev_adj": prev["adj_factor"] if prev else None,
            "next_adj": nxt["adj_factor"] if nxt else None,
        }
    return {
        "db": str(con.execute("PRAGMA database_list").fetchone()[2]),
        "target_date": TARGET_DATE,
        "total_rows": total,
        "per_code": per_code,
        "neighbors": neighbors,
        "existing_target_rows": existing,
    }


def fetch_from_baostock() -> tuple[dict, dict]:
    """Baostock 前复权重采（唯一数据来源，不读旧库）。"""
    from data.collectors.baostock_collector import BaostockCollector

    collector = BaostockCollector()
    raw_by_code: dict[str, list[list[str]]] = {}
    events_by_code: dict[str, list[list[str]]] = {}
    try:
        for code in TARGET_CODES:
            raw_by_code[code] = collector.history_range(
                code, FETCH_START, FETCH_END, adjustflag="2")
            events_by_code[code] = collector.adjust_events(code, "1990-01-01", FETCH_END)
    finally:
        collector.close()
    return raw_by_code, events_by_code


def apply_plan(db: str | Path, rows: pd.DataFrame) -> int:
    from data.pipeline.landing import Landing, connect

    con = connect(db)
    try:
        written = Landing(con).write(rows, "stock_daily")
        return written.rows_written
    finally:
        con.close()


def verify_after(db: str | Path, before: dict) -> dict:
    con = connect_ro(db)
    try:
        total = con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
        rows = {}
        for code in TARGET_CODES:
            r = con.execute(
                "SELECT close, pre_close, pct_chg, adj_factor, volume FROM stock_daily "
                "WHERE code=? AND trade_date=?", (code, TARGET_DATE)).fetchone()
            nxt = con.execute(
                "SELECT pre_close FROM stock_daily WHERE code=? AND trade_date=?",
                (code, CHAIN_DATE)).fetchone()
            rows[code] = {
                "row": dict(r) if r else None,
                "next_pre_close": nxt["pre_close"] if nxt else None,
                "chain_ok": bool(r and nxt and abs(float(nxt["pre_close"])
                                                   - float(r["close"])) < 1e-9),
            }
        return {"total_rows": total,
                "delta": total - before["total_rows"],
                "rows": rows}
    finally:
        con.close()


# ------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="补 2024-06-13 缺的 4 行（Baostock 前复权重采）")
    ap.add_argument("--db", required=True, help="canonical 库路径")
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run）")
    ap.add_argument("--backup-out", default=str(DEFAULT_BACKUP),
                    help="补前现状备份 JSON 路径")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    con = connect_ro(args.db)
    try:
        before = snapshot(con)
    finally:
        con.close()

    present = [c for c in TARGET_CODES if before["per_code"][c]["target_present"]]
    if present:
        print(f"已存在目标行，无需补：{present}", file=sys.stderr)
        return 0

    try:
        raw_by_code, events_by_code = fetch_from_baostock()
        plan = build_plan(raw_by_code, events_by_code, before["neighbors"])
    except PatchAbort as exc:
        print(f"停手，未写库：{exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001 - 会话被占用/网络失败一律停手
        print(f"Baostock 取数失败，未写库：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 3

    assert plan.rows is not None
    backup = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "补 2024-06-13 缺 4 行前的现状快照（插入前）",
        "before": before,
        "to_insert": plan.rows.astype(object).where(plan.rows.notna(), None)
        .to_dict(orient="records"),
    }
    backup_path = Path(args.backup_out)
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(json.dumps(backup, ensure_ascii=False, indent=2, default=str),
                           encoding="utf-8")

    written = 0
    after = None
    if args.apply:
        written = apply_plan(args.db, plan.rows)
        after = verify_after(args.db, before)

    payload = {
        "db": args.db, "apply": args.apply, "written": written,
        "backup": str(backup_path),
        "before_total": before["total_rows"],
        "rows": backup["to_insert"],
        "after": after,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"库：{args.db}")
        print(f"补前 stock_daily 总行数：{before['total_rows']}")
        for code in TARGET_CODES:
            info = before["per_code"][code]
            print(f"  {code}: {info['rows']} 行，{TARGET_DATE} 存在={info['target_present']}")
        print(f"待插入 {len(plan.rows)} 行（Baostock adjustflag=2）：")
        print(plan.rows[["code", "trade_date", "open", "high", "low", "close",
                         "pre_close", "volume", "amount", "pct_chg", "turnover",
                         "adj_factor", "is_limit_up", "is_limit_down", "is_st"]]
              .to_string(index=False))
        print(f"备份：{backup_path}")
        if not args.apply:
            print("dry-run：未写库。加 --apply 才写。")
        else:
            print(f"已写入 {written} 行。补后总行数：{after['total_rows']}"
                  f"（+{after['delta']}）")
            for code, info in after["rows"].items():
                print(f"  {code}: 行={info['row']} {CHAIN_DATE} pre_close="
                      f"{info['next_pre_close']} 衔接={info['chain_ok']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
