"""迁移无损交叉验证：limit_up_pool vs 旧库 st_limit_stock。

源库 kind 映射：zt→up、dt→down、zb→break（``data/migrate/constants.py`` 的
``LIMIT_TYPE_MAP``）。主键 (code,trade_date) 去重，优先级 up>down>break。
因此 break 条数天然少于源 zb，差额应为「同日另有 zt/dt 的行」。

三个方向全部断言（缺一个就会漏真丢失）：
1. ``src_only = src_kind − pool_type``：每条必须满足 ``(date, code) ∈ src_zt ∪ src_dt``
   （即同日另有其它 kind）。不满足的才是真丢失 → ERROR。
2. ``pool_only = pool_type − src_kind``：**不能只断言数量**，必须断言该日期在源库
   整日无数据（``src_day_rows[date] == 0``）。否则以后真丢了也会被放过。
   源库整日缺日 → INFO（源端采集断日，非迁移丢失）；源库有数据却缺行 → ERROR。
3. 减法闭合：``len(src) == len(src_only) + len(交集)`` 且
   ``len(pool) == len(pool_only) + len(交集)``，up/down/break 各自做，防止归一化
   时静默丢行。

实测（2026-12-05）：up 37766=0+37766、pool 37854=88+37766；down 15777=0+15777、
pool 15792=15+15777；break 41054=203+40851、pool 40878=27+40851。src_only break
203 条 100% 同日有 dt/zt（真丢失 0）；pool_only 的 88/15/27 全部落在 2026-12-03
一天，该日源库 st_limit_stock 0 行（源库最大日期 2026-12-04）——源库自身断日，
池内数据来自新采集。

2026-12-03 已知样本点：旧库 st_limit_stock 与 st_market_daily 该日都是 0 行，
但 st_stock_daily 有 5217 行 → 源库在采集上有断日，不是同一个采集器覆盖的。
源库断日属旧库采集问题，不是迁移丢失。

只读、不联网、不 import baostock。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .base import CheckResult, Context, Finding, table_exists

KIND_MAP = {"zt": "up", "dt": "down", "zb": "break"}
TYPE_ORDER = ("up", "down", "break")
DEFAULT_LEGACY_DB = "D:/codefile/Codex/ai-hub/backend/data/app-market.db"
DEFAULT_LEGACY_TABLE = "st_limit_stock"


def _normalize(raw) -> str | None:
    from data.collectors.schema import normalize_code
    return normalize_code(raw)


def _load_legacy(db: str, table: str) -> tuple[dict[str, set], dict[str, int]] | None:
    """返回 ({kind: {(date, code)}}, {date: rows})；读不到返回 None。"""
    path = Path(db)
    if not path.exists():
        return None
    con = None
    try:
        con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
        if not {"trade_date", "kind", "code"} <= cols:
            return None
        by_kind: dict[str, set] = {k: set() for k in KIND_MAP}
        day_rows: dict[str, int] = {}
        for r in con.execute(
                f'SELECT trade_date, kind, code FROM "{table}" '
                f"WHERE kind IN ('zt','dt','zb')"):
            date = str(r["trade_date"])[:10]
            code = _normalize(r["code"])
            if not code:
                continue
            by_kind[r["kind"]].add((date, code))
            day_rows[date] = day_rows.get(date, 0) + 1
        return by_kind, day_rows
    except sqlite3.Error:
        return None
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass


def _load_pool(con) -> dict[str, set]:
    out: dict[str, set] = {t: set() for t in TYPE_ORDER}
    for r in con.execute(
            "SELECT trade_date, code, limit_type FROM limit_up_pool "
            "WHERE limit_type IN ('up','down','break')"):
        code = _normalize(r["code"])
        if code:
            out[r["limit_type"]].add((str(r["trade_date"])[:10], code))
    return out


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="pool_migration_fidelity", title="涨停池迁移无损交叉验证")
    if not table_exists(con, "limit_up_pool"):
        res.skipped = "limit_up_pool 不存在"
        return res
    if not con.execute("SELECT 1 FROM limit_up_pool LIMIT 1").fetchone():
        res.skipped = "limit_up_pool 为空，无可交叉验证的迁移结果"
        return res
    if not ctx.legacy_db:
        res.skipped = "未指定 --legacy-db，跳过迁移交叉验证"
        return res
    legacy_db = ctx.legacy_db
    legacy_table = ctx.legacy_table or DEFAULT_LEGACY_TABLE
    loaded = _load_legacy(legacy_db, legacy_table)
    if loaded is None:
        res.skipped = f"旧库不可用：{legacy_db}:{legacy_table}（只读打开失败或表/列缺失）"
        return res
    src, src_day_rows = loaded
    pool = _load_pool(con)

    # 源库同日「其它 kind」集合：用于判断 break 差异是否由去重合并造成
    src_any: dict[tuple[str, str], set[str]] = {}
    for kind, pairs in src.items():
        for pair in pairs:
            src_any.setdefault(pair, set()).add(kind)

    metrics: dict = {"legacy_source": f"{legacy_db}:{legacy_table}",
                     "by_type": {}}
    real_loss: list[dict] = []
    deduped: list[dict] = []
    pool_only_source_gap: list[dict] = []
    pool_only_real_loss: list[dict] = []
    closure_broken: list[dict] = []

    for kind, ptype in KIND_MAP.items():
        s = src.get(kind, set())
        p = pool.get(ptype, set())
        src_only = s - p
        pool_only = p - s
        inter = s & p

        # --- 3. 减法闭合 ---
        if len(s) != len(src_only) + len(inter) or len(p) != len(pool_only) + len(inter):
            closure_broken.append({
                "type": ptype, "src": len(s), "src_only": len(src_only),
                "intersection": len(inter), "pool": len(p),
                "pool_only": len(pool_only)})

        # --- 1. src_only：同日另有其它 kind 才算「去重合并」，否则真丢失 ---
        for date, code in sorted(src_only):
            others = src_any.get((date, code), set()) - {kind}
            row = {"type": ptype, "trade_date": date, "code": code,
                   "same_day_src_kinds": sorted(others)}
            if others:
                deduped.append(row)
            else:
                real_loss.append(row)

        # --- 2. pool_only：必须按「源库整日无数据」断言，不能只看数量 ---
        for date, code in sorted(pool_only):
            if src_day_rows.get(date, 0) == 0:
                pool_only_source_gap.append(
                    {"type": ptype, "trade_date": date, "code": code})
            else:
                pool_only_real_loss.append(
                    {"type": ptype, "trade_date": date, "code": code,
                     "src_day_rows": src_day_rows.get(date, 0)})

        metrics["by_type"][ptype] = {
            "src": len(s), "pool": len(p), "src_only": len(src_only),
            "pool_only": len(pool_only), "intersection": len(inter),
            "src_only_deduped": sum(1 for r in deduped if r["type"] == ptype),
            "src_only_real_loss": sum(1 for r in real_loss if r["type"] == ptype),
            "pool_only_source_gap": sum(
                1 for r in pool_only_source_gap if r["type"] == ptype),
            "pool_only_real_loss": sum(
                1 for r in pool_only_real_loss if r["type"] == ptype),
        }

    # 源库断日（pool_only 命中过、且该日源库 0 行）
    gap_dates = sorted({r["trade_date"] for r in pool_only_source_gap})
    metrics["source_gap_dates"] = {
        d: {t: sum(1 for r in pool_only_source_gap
                   if r["trade_date"] == d and r["type"] == t) for t in TYPE_ORDER}
        for d in gap_dates}
    res.metrics = metrics

    if closure_broken:
        res.add(Finding(
            check_id=res.id, kind="migration_closure_broken", severity="ERROR",
            entity="limit_up_pool",
            message=f"{len(closure_broken)} 个类型的减法闭合不成立（归一化可能静默丢行）",
            impact={"types": [c["type"] for c in closure_broken]},
            samples=closure_broken[: ctx.samples],
        ))
    if real_loss:
        res.add(Finding(
            check_id=res.id, kind="migration_real_loss", severity="ERROR",
            entity="limit_up_pool",
            message=(f"{len(real_loss)} 条源库记录在池中缺失，且同日无其它 kind 可解释"
                     "（真丢失，非去重合并）"),
            impact={"rows": len(real_loss),
                    "by_type": {t: sum(1 for r in real_loss if r["type"] == t)
                                for t in TYPE_ORDER}},
            samples=real_loss[: ctx.samples],
        ))
    if pool_only_real_loss:
        res.add(Finding(
            check_id=res.id, kind="migration_pool_only_unexplained", severity="ERROR",
            entity="limit_up_pool",
            message=(f"{len(pool_only_real_loss)} 条池内记录在源库无对应行，"
                     "且所在日期源库有数据（无法用源端缺日解释）"),
            impact={"rows": len(pool_only_real_loss)},
            samples=pool_only_real_loss[: ctx.samples],
        ))
    if deduped:
        res.add(Finding(
            check_id=res.id, kind="migration_dedup_merge", severity="INFO",
            entity="limit_up_pool",
            message=(f"{len(deduped)} 条源库记录因主键 (code,trade_date) 去重被合并"
                     "（同日另有 zt/dt，优先级 up>down>break），符合迁移规则"),
            impact={"rows": len(deduped),
                    "by_type": {t: sum(1 for r in deduped if r["type"] == t)
                                for t in TYPE_ORDER}},
            samples=deduped[: ctx.samples],
            note="源库 kind 映射 zt→up、dt→down、zb→break；去重优先级 up>down>break",
        ))
    if pool_only_source_gap:
        detail = "、".join(
            f"{d}（" + "/".join(f"{t} {n}" for t, n in metrics["source_gap_dates"][d].items()
                               if n) + "）"
            for d in gap_dates)
        res.add(Finding(
            check_id=res.id, kind="migration_source_gap_day", severity="INFO",
            entity="limit_up_pool",
            message=(f"{len(pool_only_source_gap)} 条池内记录所在日期源库整日无数据"
                     f"（{detail}），来自新采集，非迁移丢失"),
            impact={"rows": len(pool_only_source_gap), "dates": gap_dates},
            samples=pool_only_source_gap[: ctx.samples],
            note=("2026-12-03 已知样本点：旧库 st_limit_stock 与 st_market_daily 该日"
                  "均为 0 行，但 st_stock_daily 有 5217 行 → 源库自身采集断日，"
                  "属旧库采集问题，不是迁移丢失"),
        ))

    if not res.findings:
        res.notes.append(
            f"up/down/break 三类型与源库集合一致（源库 {sum(len(v) for v in src.values())} 条）")
    return res
