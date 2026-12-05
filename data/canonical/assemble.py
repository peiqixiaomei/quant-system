"""canonical 库组装：日线保留 Baostock 前复权，其余四表从 T3 迁移库补齐。

用法::

    python -m data.canonical.assemble \
        --target C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
        --source C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db

    # v0.2 主数据两表（源为旧只读库 app-market.db）
    python -m data.canonical.assemble \
        --target C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
        --source D:/codefile/Codex/ai-hub/backend/data/app-market.db \
        --tables stock_meta,stock_industry

行为：
  - 目标库按 ``contracts/db-schema.sql`` 的 CREATE TABLE IF NOT EXISTS 建缺失表；
  - 源库以 ``ATTACH ... (mode=ro)`` 只读挂载；
  - ``limit_up_pool`` / ``fund_flow`` / ``sector_daily`` 用契约主键 + ``INSERT OR IGNORE``，
    已存在的同键行保留目标值，重复执行不增行；
  - ``lhb_seat`` 无主键，按 (code, trade_date) 整日整股 DELETE + INSERT，保证幂等；
  - ``stock_meta`` / ``stock_industry`` 由旧库主数据派生：裸码按 ``market`` 加后缀
    （sh→.SH / sz→.SZ / bj→.BJ），主键 ``code`` + ``INSERT OR IGNORE``，``as_of`` 取落地时刻；
    可用 ``--master-source`` 单独指定主数据源，与 T3 四表同跑时互不干扰；
  - 默认**不碰** ``stock_daily``（Baostock 复权基准）；显式 ``--include-stock-daily``
    才按主键 OR IGNORE 补缺，绝不覆盖已有行。

并发保护：组装前探测目标库是否有 ``-wal`` 活跃写或写锁；检测到并发写时等待
（``--wait-seconds``，默认 30s），仍忙则退出码 3，除非 ``--force``。
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_SCHEMA = ROOT / "contracts" / "db-schema.sql"

DEFAULT_TABLES = ["limit_up_pool", "fund_flow", "sector_daily", "lhb_seat"]
PK = {
    "stock_daily": ("code", "trade_date"),
    "limit_up_pool": ("code", "trade_date"),
    "fund_flow": ("code", "trade_date"),
    "sector_daily": ("sector_code", "trade_date"),
    "stock_meta": ("code",),
    "stock_industry": ("code",),
}
# 无主键、按业务键整块替换的表
REPLACE_BY_KEY = {"lhb_seat": ("code", "trade_date")}
# v0.2 主数据：从旧库裸码派生，非直接拷贝
DERIVED_TABLES = {"stock_meta", "stock_industry"}
MASTER_SOURCE_TABLES = ("st_stock_universe", "st_sector_member", "st_sector_daily")
WAL_STALE_SECONDS = 10.0

# 旧库 is_st 可能是整数/文本/布尔，统一成 0/1
_ST_EXPR = (
    "CASE WHEN lower(CAST(is_st AS TEXT)) IN ('1','true','t','y','yes') "
    "THEN 1 ELSE 0 END"
)
# 裸码 → canonical 带后缀码：优先 market 字段，缺失时按 symbol 前缀，再按代码首位兜底
_SUFFIX_EXPR = (
    "CASE lower(COALESCE(NULLIF(market,''), substr(symbol,1,2), "
    "CASE WHEN code LIKE '6%' THEN 'sh' WHEN code LIKE '4%' OR code LIKE '8%' "
    "THEN 'bj' ELSE 'sz' END)) "
    "WHEN 'sh' THEN '.SH' WHEN 'sz' THEN '.SZ' WHEN 'bj' THEN '.BJ' "
    "ELSE '.' || upper(COALESCE(market, substr(symbol,1,2))) END"
)
# 同一规则用于 st_sector_member（别名 m）联表 st_stock_universe（别名 u）
_MEMBER_CODE_EXPR = (
    "m.code || "
    "CASE lower(COALESCE(NULLIF(u.market,''), substr(u.symbol,1,2), "
    "  CASE WHEN m.code LIKE '6%' THEN 'sh' "
    "       WHEN m.code LIKE '4%' OR m.code LIKE '8%' THEN 'bj' "
    "       ELSE 'sz' END)) "
    "  WHEN 'sh' THEN '.SH' WHEN 'sz' THEN '.SZ' WHEN 'bj' THEN '.BJ' "
    "  ELSE '.' || upper(COALESCE(u.market, substr(u.symbol,1,2))) END"
)


@dataclass
class TableResult:
    table: str
    written: int = 0
    skipped: int = 0
    elapsed: float = 0.0
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "table": self.table,
            "written": self.written,
            "skipped": self.skipped,
            "elapsed": round(self.elapsed, 3),
            "note": self.note,
        }


def _connect(path: Path) -> sqlite3.Connection:
    # uri=True 才能让 ATTACH 的 ?mode=ro URI 生效（Windows 路径需 resolve 成绝对路径）
    conn = sqlite3.connect(
        f"file:{path.resolve().as_posix()}?mode=rwc",
        uri=True, timeout=5, isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")  # 与后台回填争锁时等待而非直接报错
    return conn


def _copy_chunked(
    conn: sqlite3.Connection, table: str, collist: str, chunk: int
) -> tuple[int, int]:
    """按 rowid 分块 INSERT OR IGNORE，每块独立事务，缩短写锁占用。

    返回 (written, skipped)。分块让后台回填的短事务能在块间插进来。
    """
    max_rowid = conn.execute(f"SELECT MAX(rowid) FROM src.{table}").fetchone()[0]
    if max_rowid is None:
        return 0, 0
    written = skipped = 0
    lo = 0
    while lo < max_rowid:
        hi = lo + chunk
        src_n = int(conn.execute(
            f"SELECT COUNT(*) FROM src.{table} WHERE rowid > ? AND rowid <= ?",
            (lo, hi),
        ).fetchone()[0])
        conn.execute("BEGIN IMMEDIATE")
        try:
            before = conn.total_changes
            conn.execute(
                f"INSERT OR IGNORE INTO main.{table} ({collist}) "
                f"SELECT {collist} FROM src.{table} "
                f"WHERE rowid > ? AND rowid <= ?",
                (lo, hi),
            )
            inserted = conn.total_changes - before
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        written += inserted
        skipped += src_n - inserted
        lo = hi
    return written, skipped


def detect_concurrent_writer(target: Path, lock_timeout: float = 0.5) -> list[str]:
    """返回并发写证据列表；空列表表示空闲。"""
    evidence: list[str] = []
    wal = Path(str(target) + "-wal")
    if wal.exists():
        age = time.time() - wal.stat().st_mtime
        if age < WAL_STALE_SECONDS:
            evidence.append(f"-wal 活跃（{age:.1f}s 前更新）")
    try:
        probe = sqlite3.connect(str(target), timeout=lock_timeout, isolation_level=None)
        try:
            probe.execute("BEGIN IMMEDIATE")
            probe.execute("ROLLBACK")
        finally:
            probe.close()
    except sqlite3.OperationalError as exc:
        evidence.append(f"写锁被占用：{exc}")
    return evidence


def wait_for_idle(target: Path, seconds: float) -> list[str]:
    deadline = time.monotonic() + seconds
    evidence = detect_concurrent_writer(target)
    while evidence and time.monotonic() < deadline:
        time.sleep(1.0)
        evidence = detect_concurrent_writer(target)
    return evidence


def contract_ddl(tables: list[str]) -> str:
    """从契约文件抽取目标表的 CREATE TABLE IF NOT EXISTS 语句（不复制、不修改契约）。"""
    text = CONTRACT_SCHEMA.read_text(encoding="utf-8")
    stmts = []
    for table in tables:
        m = re.search(
            r"CREATE TABLE IF NOT EXISTS\s+" + re.escape(table) + r"\s*\(.*?\);",
            text,
            re.S,
        )
        if not m:
            raise SystemExit(f"契约中找不到表定义: {table}")
        stmts.append(m.group(0))
        # 一并带上该表的 CREATE INDEX IF NOT EXISTS（v0.2 stock_industry 有）
        for idx in re.finditer(
            r"CREATE INDEX IF NOT EXISTS\s+\w+\s+ON\s+" + re.escape(table) + r"\s*\([^)]*\);",
            text,
        ):
            stmts.append(idx.group(0))
    return "\n".join(stmts)


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _master_has(conn: sqlite3.Connection, schema: str, table: str) -> bool:
    return conn.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _derived_select(table: str, master: str) -> str:
    """派生的 ``SELECT`` 主体（不含 INSERT 前缀），统计与写入共用同一表达式。"""
    if table == "stock_meta":
        return (
            f"SELECT code || {_SUFFIX_EXPR}, name, {_ST_EXPR}, board "
            f"FROM {master}.st_stock_universe"
        )
    # 一级行业：kind='hy' 每个 node 一个名字；成员按 code 唯一归属（已验证无多归属）
    return (
        f"SELECT {_MEMBER_CODE_EXPR}, m.node, s.name "
        f"FROM {master}.st_sector_member m "
        f"JOIN (SELECT node, MAX(name) AS name FROM {master}.st_sector_daily "
        f"      WHERE kind='hy' GROUP BY node) s ON s.node = m.node "
        f"LEFT JOIN {master}.st_stock_universe u ON u.code = m.code"
    )


def assemble_derived(
    conn: sqlite3.Connection, table: str, master: str, as_of: str, dry_run: bool
) -> TableResult:
    """从旧库主数据派生 stock_meta / stock_industry（裸码补后缀，主键 OR IGNORE）。"""
    t0 = time.perf_counter()
    res = TableResult(table=table)
    needed = ("st_stock_universe",) if table == "stock_meta" else MASTER_SOURCE_TABLES
    missing = [t for t in needed if not _master_has(conn, master, t)]
    if missing:
        raise SystemExit(f"{table}: 主数据源缺表 {missing}")

    cols = "code, name, is_st, board, as_of" if table == "stock_meta" \
        else "code, sector_code, sector_name, as_of"
    select = _derived_select(table, master)
    insert_sql = (
        f"INSERT OR IGNORE INTO main.{table} ({cols}) "
        f"SELECT _d.*, ? FROM ({select}) AS _d"
    )
    src_n = int(conn.execute(f"SELECT COUNT(*) FROM ({select})").fetchone()[0])
    # 源主键在派生中唯一；与主库现有 code 交集即会被忽略的行
    conflict = int(conn.execute(
        f"SELECT COUNT(*) FROM ({_derived_pk_expr(table, master)} "
        f"INTERSECT SELECT code FROM main.{table})"
    ).fetchone()[0])
    if dry_run:
        res.written = src_n - conflict
        res.skipped = conflict
        res.note = "旧库主数据派生 + INSERT OR IGNORE（as_of=落地时刻）"
        res.elapsed = time.perf_counter() - t0
        return res
    conn.execute("BEGIN IMMEDIATE")
    try:
        before = conn.total_changes
        conn.execute(insert_sql, [as_of])
        inserted = conn.total_changes - before
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    res.written = inserted
    res.skipped = src_n - inserted
    res.note = "旧库主数据派生 + INSERT OR IGNORE（as_of=落地时刻）"
    res.elapsed = time.perf_counter() - t0
    return res


def _derived_pk_expr(table: str, master: str) -> str:
    """派生结果的主键 ``SELECT``（供统计交集用）。"""
    if table == "stock_meta":
        return f"SELECT code || {_SUFFIX_EXPR} FROM {master}.st_stock_universe"
    return (
        f"SELECT {_MEMBER_CODE_EXPR} FROM {master}.st_sector_member m "
        f"JOIN (SELECT DISTINCT node FROM {master}.st_sector_daily "
        f"      WHERE kind='hy') s ON s.node = m.node "
        f"LEFT JOIN {master}.st_stock_universe u ON u.code = m.code"
    )


def _count(conn: sqlite3.Connection, schema: str, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {schema}.{table}").fetchone()[0])


def assemble_table(
    conn: sqlite3.Connection,
    table: str,
    dry_run: bool,
    chunk: int = 200_000,
) -> TableResult:
    t0 = time.perf_counter()
    res = TableResult(table=table)
    cols = _columns(conn, "main", table)
    src_cols = _columns(conn, "src", table)
    missing = [c for c in cols if c not in src_cols]
    if missing:
        raise SystemExit(f"{table}: 源库缺列 {missing}")
    collist = ", ".join(cols)

    if table in REPLACE_BY_KEY:
        key = REPLACE_BY_KEY[table]
        key_expr = ", ".join(key)
        pairs = conn.execute(
            f"SELECT DISTINCT {key_expr} FROM src.{table}"
        ).fetchall()
        src_rows = _count(conn, "src", table)
        existing_keys = conn.execute(
            f"SELECT COUNT(*) FROM (SELECT {key_expr} FROM src.{table} INTERSECT "
            f"SELECT {key_expr} FROM main.{table})"
        ).fetchone()[0]
        if dry_run:
            res.written = src_rows
            res.skipped = 0
            res.note = f"按 ({key_expr}) 整块替换，命中已有键 {existing_keys} 个"
            res.elapsed = time.perf_counter() - t0
            return res
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                f"CREATE TEMP TABLE IF NOT EXISTS _replace_keys "
                f"(code TEXT, trade_date DATE, PRIMARY KEY (code, trade_date))"
            )
            conn.execute("DELETE FROM _replace_keys")
            conn.executemany(
                "INSERT OR IGNORE INTO _replace_keys VALUES (?, ?)", pairs
            )
            conn.execute(
                f"DELETE FROM main.{table} WHERE EXISTS ("
                f"SELECT 1 FROM _replace_keys k "
                f"WHERE k.code=main.{table}.code AND k.trade_date=main.{table}.trade_date)"
            )
            conn.execute(
                f"INSERT INTO main.{table} ({collist}) SELECT {collist} FROM src.{table}"
            )
            conn.execute("DROP TABLE _replace_keys")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        res.written = src_rows
        res.note = f"按 ({key_expr}) 整块替换，覆盖已有键 {existing_keys} 个"
        res.elapsed = time.perf_counter() - t0
        return res

    pk = PK[table]
    src_rows = _count(conn, "src", table)
    conflict = conn.execute(
        f"SELECT COUNT(*) FROM (SELECT {', '.join(pk)} FROM src.{table} INTERSECT "
        f"SELECT {', '.join(pk)} FROM main.{table})"
    ).fetchone()[0]
    if dry_run:
        res.written = src_rows - conflict
        res.skipped = conflict
        res.note = "INSERT OR IGNORE（主键已存在则跳过）"
        res.elapsed = time.perf_counter() - t0
        return res
    res.written, res.skipped = _copy_chunked(conn, table, collist, chunk)
    res.note = "INSERT OR IGNORE（主键已存在则跳过）"
    res.elapsed = time.perf_counter() - t0
    return res


def parse_tables(raw: str | None, include_stock_daily: bool) -> list[str]:
    if raw:
        tables = [t.strip() for t in raw.split(",") if t.strip()]
    else:
        tables = list(DEFAULT_TABLES)
    unknown = [t for t in tables if t not in PK and t not in REPLACE_BY_KEY]
    if unknown:
        raise SystemExit(f"未知表: {unknown}")
    if include_stock_daily and "stock_daily" not in tables:
        tables.insert(0, "stock_daily")
    if not include_stock_daily and "stock_daily" in tables:
        print("[warn] --tables 含 stock_daily 但未加 --include-stock-daily，已忽略",
              file=sys.stderr)
        tables = [t for t in tables if t != "stock_daily"]
    return tables


def run(
    target: Path,
    source: Path,
    tables: list[str],
    dry_run: bool,
    wait_seconds: float,
    force: bool,
    chunk: int = 200_000,
    master_source: Path | None = None,
    as_of: str | None = None,
) -> list[TableResult]:
    if not target.exists():
        raise SystemExit(f"目标库不存在: {target}")
    if not source.exists():
        raise SystemExit(f"源库不存在: {source}")
    if target.resolve() == source.resolve():
        raise SystemExit("目标库与源库相同，拒绝执行")
    derived = [t for t in tables if t in DERIVED_TABLES]
    master = master_source or source
    if derived and not master.exists():
        raise SystemExit(f"主数据源不存在: {master}")
    as_of = as_of or datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    evidence = wait_for_idle(target, wait_seconds)
    if evidence:
        msg = "检测到目标库并发写：" + "；".join(evidence)
        if not force:
            print(f"[abort] {msg}；等待 {wait_seconds:.0f}s 仍未空闲，"
                  f"请等回填结束后重跑（或 --force）", file=sys.stderr)
            raise SystemExit(3)
        print(f"[warn] {msg}；--force 继续", file=sys.stderr)

    conn = _connect(target)
    attached: list[str] = []
    try:
        # 源库用 mode=ro 挂载即只读；PRAGMA query_only 是连接级，会连主库一起锁死，勿用。
        conn.execute("ATTACH DATABASE ? AS src",
                     (f"file:{source.resolve().as_posix()}?mode=ro",))
        attached.append("src")
        if derived and master.resolve() != source.resolve():
            conn.execute("ATTACH DATABASE ? AS master",
                         (f"file:{master.resolve().as_posix()}?mode=ro",))
            attached.append("master")
        master_schema = "master" if "master" in attached else "src"
        if not dry_run:
            conn.executescript(contract_ddl(tables))
        results = []
        for table in tables:
            if dry_run:
                exists = conn.execute(
                    "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not exists:
                    results.append(TableResult(table, note="目标库无此表（dry-run 未建表）"))
                    continue
            if table in DERIVED_TABLES:
                results.append(
                    assemble_derived(conn, table, master_schema, as_of, dry_run))
            else:
                results.append(assemble_table(conn, table, dry_run, chunk))
        return results
    finally:
        for name in attached:
            try:
                conn.execute(f"DETACH DATABASE {name}")
            except sqlite3.Error:
                pass
        conn.close()


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="canonical 库组装（日线保留 Baostock 前复权）")
    ap.add_argument("--target", required=True, help="canonical 库（可写）")
    ap.add_argument("--source", required=True, help="T3 迁移库（只读）")
    ap.add_argument("--tables", default=None,
                    help=f"逗号分隔；默认 {','.join(DEFAULT_TABLES)}")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写目标库")
    ap.add_argument("--include-stock-daily", action="store_true",
                    help="显式把 stock_daily 纳入组装（仅 OR IGNORE 补缺，不覆盖）")
    ap.add_argument("--wait-seconds", type=float, default=30.0,
                    help="检测到并发写时最多等待秒数，默认 30")
    ap.add_argument("--force", action="store_true", help="并发写检测到也继续")
    ap.add_argument("--chunk", type=int, default=200_000,
                    help="分块写入行数，默认 200000（每块独立事务，缩短写锁）")
    ap.add_argument("--master-source", default=None,
                    help="stock_meta/stock_industry 的主数据源（只读）；省略时用 --source")
    ap.add_argument("--as-of", default=None,
                    help="主数据 as_of（默认当前时刻）；仅测试/复现用")
    args = ap.parse_args(argv)

    tables = parse_tables(args.tables, args.include_stock_daily)
    if "stock_daily" in tables:
        print("[warn] 本次包含 stock_daily：只按主键补缺，不覆盖 Baostock 已有行",
              file=sys.stderr)

    results = run(
        Path(args.target), Path(args.source), tables,
        args.dry_run, args.wait_seconds, args.force, args.chunk,
        master_source=Path(args.master_source) if args.master_source else None,
        as_of=args.as_of,
    )

    print(f"{'table':<16}{'written':>10}{'skipped':>10}{'elapsed_s':>11}  note")
    total_w = total_s = 0
    for r in results:
        total_w += r.written
        total_s += r.skipped
        print(f"{r.table:<16}{r.written:>10}{r.skipped:>10}{r.elapsed:>11.3f}  {r.note}")
    print(f"{'TOTAL':<16}{total_w:>10}{total_s:>10}{'':>11}  "
          f"{'dry-run' if args.dry_run else 'committed'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
