"""canonical stock_daily 与旧库 st_stock_daily 的逐行覆盖比对。

pool_migration_fidelity 只比涨停池；stock_daily 本身没有逐行比对，这是缺口。

口径：
- 只对 **stock_daily 已覆盖的 code** 比较，避免覆盖差异制造假阳性；
- 源有而 canonical 无的 (code, trade_date) → ERROR（真实丢行），样本给源库 close；
- canonical 有而源库无 → 不报 ERROR，只给 INFO 计数（canonical 含 2020-2021
  旧数据段，来源不同，属正常）。

实测：源有而 canonical 无只有 1 行 —— 002087.SZ 2024-06-13（源库 close 0.16，
canonical 该日整行缺失，前后是 06-12 与 06-14）。该缺行同时会让 06-14 的
pre_close 取错、pct_chg 记 0，pre_close_chain 会一并报出。

只读、不联网、不 import baostock。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .base import CheckResult, Context, Finding, table_exists

DEFAULT_LEGACY_DB = "D:/codefile/Codex/ai-hub/backend/data/app-market.db"
DEFAULT_LEGACY_TABLE = "st_stock_daily"


def _normalize(raw) -> str | None:
    from data.collectors.schema import normalize_code
    return normalize_code(raw)


def _load_legacy(db: str, table: str,
                 codes: set[str]) -> dict[str, dict] | None:
    """返回 {(code, trade_date): {close, volume}}，只取 canonical 已覆盖的 code。"""
    path = Path(db)
    if not path.exists():
        return None
    con = None
    try:
        con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
        if not {"code", "trade_date"} <= cols:
            return None
        close_expr = "close" if "close" in cols else "NULL AS close"
        volume_expr = "volume" if "volume" in cols else "NULL AS volume"
        # 源库 code 是 6 位裸码；只查 canonical 已覆盖的股票，避免扫全表 400 万行
        bare = sorted({c.split(".")[0] for c in codes})
        out: dict[str, dict] = {}
        for i in range(0, len(bare), 500):
            chunk = bare[i:i + 500]
            marks = ",".join("?" for _ in chunk)
            for r in con.execute(
                    f'SELECT code, trade_date, {close_expr}, {volume_expr} '
                    f'FROM "{table}" WHERE code IN ({marks})', chunk):
                code = _normalize(r["code"])
                if not code:
                    continue
                date = str(r["trade_date"])[:10]
                out[(code, date)] = {"close": r["close"], "volume": r["volume"]}
        return out
    except sqlite3.Error:
        return None
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="source_row_fidelity", title="canonical 与旧库逐行覆盖比对")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    if not ctx.legacy_db:
        res.skipped = "未指定 --legacy-db，跳过逐行覆盖比对"
        return res
    legacy_db = ctx.legacy_db
    legacy_table = ctx.legacy_table_stock_daily or DEFAULT_LEGACY_TABLE

    where, args = ctx.where()
    canonical = {
        (r[0], str(r[1])[:10])
        for r in con.execute(f"SELECT code, trade_date FROM stock_daily{where}", args)}
    if not canonical:
        res.skipped = "stock_daily 在范围内无数据"
        return res
    codes = {c for c, _ in canonical}

    src = _load_legacy(legacy_db, legacy_table, codes)
    if src is None:
        res.skipped = (f"旧库不可用：{legacy_db}:{legacy_table}"
                       "（只读打开失败或表/列缺失）")
        return res

    src_pairs = set(src)
    missing = sorted(src_pairs - canonical)          # 源有、canonical 无
    extra = canonical - src_pairs                    # canonical 有、源无

    res.metrics = {
        "legacy_source": f"{legacy_db}:{legacy_table}",
        "canonical_rows": len(canonical),
        "legacy_rows": len(src_pairs),
        "source_only_rows": len(missing),
        "canonical_only_rows": len(extra),
        "codes_compared": len(codes),
    }
    if missing:
        by_date: dict[str, int] = {}
        for _, d in missing:
            by_date[d] = by_date.get(d, 0) + 1
        samples = []
        for code, date in missing[: ctx.samples]:
            samples.append({
                "code": code, "trade_date": date,
                "legacy_close": src[(code, date)]["close"],
                "legacy_volume": src[(code, date)]["volume"],
            })
        res.add(Finding(
            check_id=res.id, kind="source_row_missing", severity="ERROR",
            entity="stock_daily",
            message=(f"{len(missing)} 行旧库有而 canonical 缺失"
                     f"（{len(by_date)} 个交易日），会导致次日 pre_close 取错"),
            impact={"rows": len(missing),
                    "codes": len({c for c, _ in missing}),
                    "by_date": dict(sorted(by_date.items()))},
            samples=samples,
            note="canonical 该日整行缺失，属真实丢行；pre_close_chain 会一并报出断链",
        ))
    if extra:
        res.add(Finding(
            check_id=res.id, kind="canonical_only_rows", severity="INFO",
            entity="stock_daily",
            message=(f"{len(extra)} 行 canonical 有而旧库无"
                     "（含 2020-2021 旧数据段，来源不同，属正常）"),
            impact={"rows": len(extra)},
            samples=[{"code": c, "trade_date": d} for c, d in sorted(extra)[: ctx.samples]],
        ))
    if not missing:
        res.notes.append(
            f"stock_daily 已覆盖 {len(codes)} 只、{len(canonical)} 行，旧库无缺行")
    return res
