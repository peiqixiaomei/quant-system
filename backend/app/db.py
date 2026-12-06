"""存储层：DuckDB 优先，不可用回退 SQLite。

- 目标库：`QUANT_DB`（默认 data/quant.duckdb）。
- 源库：`QUANT_SOURCE_DB`（默认 data/quant.db，SQLite）存在则只读 attach 并同步 stock_daily。
- 表结构：contracts/db-schema.sql，启动时 CREATE TABLE IF NOT EXISTS。
- 连接：threading.local，每线程一个。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # backend 不是包，data 在仓库根
    sys.path.insert(0, str(ROOT))

from data.security_map import (  # noqa: E402
    PRICE_FIELDS,
    alias_codes,
    canonical_symbol,
    rescale_factor,
    valid_row_sql,
)
SCHEMA = ROOT / "contracts" / "db-schema.sql"

_QDB = os.environ.get("QUANT_DB", "")
# QUANT_DB 指向 .db/.sqlite 时视为源库；否则视为 DuckDB 目标库。
_QDB_IS_SQLITE = bool(_QDB) and Path(_QDB).suffix.lower() in (".db", ".sqlite", ".sqlite3")

TARGET = Path(_QDB) if (_QDB and not _QDB_IS_SQLITE) else ROOT / "data" / "quant.duckdb"
SOURCE_SQLITE = Path(
    os.environ.get("QUANT_SOURCE_DB")
    or (_QDB if _QDB_IS_SQLITE else str(ROOT / "data" / "quant.db"))
)

log = logging.getLogger("quant.db")

_local = threading.local()

# 所有线程打开过的连接都登记在这里，close_all() 才能统一关闭。
# 同步端点跑在 anyio 的 worker 线程里，只关主线程的连接会漏掉它们，
# 进程退出时 DuckDB 析构在 Linux 上抛 terminate。
_all_conns: set = set()
_all_lock = threading.Lock()

BACKEND = "sqlite"      # duckdb | sqlite，init 后确定
DB_PATH = str(TARGET)
SOURCE = "seed"         # db | seed，init 后确定

# init() 是否跑过。TestClient 不进 with 时 lifespan 不触发，此时取数需自行补 init。
_initialized = False
_init_lock = threading.Lock()

# code, trade_date, open, high, low, close, pre_close, volume, amount,
# pct_chg, turnover, adj_factor, is_limit_up, is_limit_down, as_of
SEED_ROWS = [
    ("600000.SH", "2026-12-04", 8.00, 8.10, 7.90, 8.05, 7.80, 1000000, 40000000,
     3.21, 1.1, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("600001.SH", "2026-12-04", 10.0, 10.0, 10.0, 10.0, 9.09, 2000000, 20000000,
     10.01, 2.0, 1.0, 1, 0, "2026-12-04 15:30:00"),
    ("000001.SZ", "2026-12-04", 12.5, 12.6, 11.6, 11.7, 12.50, 3000000, 35000000,
     -6.40, 1.5, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("000002.SZ", "2026-12-04", 20.0, 20.1, 18.0, 18.0, 20.00, 1500000, 27000000,
     -10.00, 3.0, 1.0, 0, 1, "2026-12-04 15:30:00"),
    ("300001.SZ", "2026-12-04", 30.0, 30.5, 29.0, 29.2, 29.50, 800000, 23000000,
     -1.02, 0.9, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("300002.SZ", "2026-12-04", 15.0, 15.6, 15.0, 15.6, 15.00, 900000, 14000000,
     4.00, 1.2, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("002001.SZ", "2026-12-04", 25.0, 25.2, 24.0, 24.1, 24.50, 700000, 17000000,
     -1.63, 0.8, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("688001.SH", "2026-12-04", 60.0, 62.0, 59.0, 61.5, 59.00, 600000, 36000000,
     4.24, 2.2, 1.0, 0, 0, "2026-12-04 15:30:00"),
]

# 老库迁移用：补 source 列前就存在的种子行会被 DEFAULT 'db' 漏标，只能按全字段
# 元组精确删除。ON CONFLICT DO NOTHING 保证种子行从未被部分覆盖，15 个字段一定
# 与 SEED_ROWS 逐位相同，所以不会误伤真实行。CAST 显式对齐 DuckDB 列类型
# （FLOAT/BOOLEAN/TIMESTAMP），避免 float32 与 Python float 比较失效。
LEGACY_SEED_DELETE_SQL = (
    "DELETE FROM stock_daily WHERE code=? AND trade_date=CAST(? AS DATE)"
    " AND open=CAST(? AS FLOAT) AND high=CAST(? AS FLOAT) AND low=CAST(? AS FLOAT)"
    " AND close=CAST(? AS FLOAT) AND pre_close=CAST(? AS FLOAT)"
    " AND volume=CAST(? AS BIGINT) AND amount=CAST(? AS FLOAT)"
    " AND pct_chg=CAST(? AS FLOAT) AND turnover=CAST(? AS FLOAT)"
    " AND adj_factor=CAST(? AS FLOAT)"
    " AND is_limit_up=CAST(? AS BOOLEAN) AND is_limit_down=CAST(? AS BOOLEAN)"
    " AND as_of=CAST(? AS TIMESTAMP)"
)

SEED_SQL = (
    "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,volume,"
    "amount,pct_chg,turnover,adj_factor,is_limit_up,is_limit_down,as_of)"
    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
# DuckDB 目标库有 source 列，种子行显式打 'seed' 标记，同步前按标记清理。
SEED_SQL_SRC = (
    "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,volume,"
    "amount,pct_chg,turnover,adj_factor,is_limit_up,is_limit_down,as_of,source)"
    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'seed')"
)

DAILY_COLS = ["code", "trade_date", "open", "high", "low", "close",
              "pre_close", "pct_chg", "volume", "amount", "is_st"]

# DuckDB 的 REAL 是 float32，取数时统一转 DOUBLE，避免 -6.4 变 -6.400000095...
_NUMERIC = ("open", "high", "low", "close", "pre_close", "pct_chg", "volume",
            "amount", "turnover", "adj_factor")


def _statements() -> list[str]:
    raw = SCHEMA.read_text(encoding="utf-8")
    return [s.strip() for s in raw.split(";") if s.strip()]


def _duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
        return True
    except Exception:
        return False


def _is_duckdb_file(path: str | Path) -> bool:
    """按文件头判定 DuckDB 库（前 8 字节为 'DUCK' magic）。

    不只看 BACKEND 全局变量：未 init 时 BACKEND 停在 "sqlite"，但 DB_PATH 可能
    指向已有的 DuckDB 文件，sqlite3 打开会报 "file is not a database"。
    """
    p = Path(path)
    try:
        if not p.is_file():
            return False
        with p.open("rb") as f:
            head = f.read(8)
        return head[:4] == b"DUCK"
    except OSError:
        return False


def _open():
    # 文件头优先：DB_PATH 已是 DuckDB 文件时必须用 duckdb 打开，否则 sqlite3 会报
    # "file is not a database"（未 init 时 BACKEND 仍停在默认 "sqlite"）。
    path = Path(DB_PATH)
    if _is_duckdb_file(path):
        backend = "duckdb"
    elif BACKEND == "duckdb":
        backend = "duckdb"
    elif (
        not path.is_file()
        and _duckdb_available()
        and str(path) != str(SOURCE_SQLITE)
    ):
        backend = "duckdb"
    else:
        backend = "sqlite"
    if backend == "duckdb":
        import duckdb
        return duckdb.connect(DB_PATH)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def ensure_init() -> None:
    """幂等：未跑过 init 时补跑，供未走 lifespan 的调用方（如裸 TestClient）使用。"""
    if not _initialized:
        init()


def get_conn():
    c = getattr(_local, "conn", None)
    if c is None:
        if not _initialized:
            init()  # 未 init 时补跑，避免 BACKEND/DB_PATH 不一致
        c = _open()
        _local.conn = c
        with _all_lock:
            _all_conns.add(c)
    return c


def close_all() -> None:
    """关闭所有线程打开过的连接。

    DuckDB 的 C++ 析构在进程退出时可能抛 `terminate called without an active
    exception`（Linux 上实测）。同步端点跑在 anyio worker 线程，必须按登记表
    统一关闭，只关当前线程不够。
    """
    with _all_lock:
        conns = list(_all_conns)
        _all_conns.clear()
    for c in conns:
        try:
            c.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("关闭连接失败: %s", exc)
    _local.conn = None


def _rows(sql: str, args: tuple = ()) -> list[dict]:
    c = get_conn()
    cur = c.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _exec_init(conn):
    stmts = _statements()
    if BACKEND != "duckdb":
        for stmt in stmts:
            conn.execute(stmt)
        conn.commit()
        return
    # 索引建好后再 ALTER 会报 Dependency Error，所以先建表、补列、最后建索引。
    is_index = lambda s: s.lstrip().upper().startswith("CREATE INDEX")  # noqa: E731
    for stmt in stmts:
        if not is_index(stmt):
            conn.execute(stmt)
    # 旧 DuckDB 目标库已存在时 CREATE TABLE IF NOT EXISTS 不会补列，显式补 is_st。
    conn.execute("ALTER TABLE stock_daily ADD COLUMN IF NOT EXISTS is_st BOOLEAN")
    # source 只属于后端目标库（db/seed），不进 contracts 契约：种子是本地兜底，
    # 不该污染源库 schema。DuckDB 不支持 ADD COLUMN IF NOT EXISTS + NOT NULL
    # 组合，先探测再补；老库已有索引时 NOT NULL 补列会被拒，退化为带默认值的可空列。
    if not _has_col(conn, "stock_daily", "source"):
        try:
            conn.execute(
                "ALTER TABLE stock_daily ADD COLUMN source TEXT NOT NULL DEFAULT 'db'"
            )
        except Exception as e:  # 已有索引依赖该表
            log.warning("source 列按 NOT NULL 补列失败，退化为可空: %s", e)
            conn.execute(
                "ALTER TABLE stock_daily ADD COLUMN source TEXT DEFAULT 'db'"
            )
        # 老库迁移：补列前存在的行一律标 'db'，其中 8 条种子行会被漏标，
        # /health 的 seed_rows 就会谎报 0。只在新补列这一次按全字段元组精确删除。
        try:
            conn.executemany(LEGACY_SEED_DELETE_SQL, SEED_ROWS)
            log.info("老库迁移：按种子元组清理残留假数据")
        except Exception as e:  # 删不掉也不该阻塞启动
            log.warning("清理老库种子行失败: %s", e)
    for stmt in stmts:
        if is_index(stmt):
            conn.execute(stmt)
    if BACKEND == "sqlite":
        conn.commit()


def _seed(conn):
    sql = SEED_SQL_SRC if _has_col(conn, "stock_daily", "source") else SEED_SQL
    conn.executemany(sql, SEED_ROWS)
    if BACKEND == "sqlite":
        conn.commit()


# 同步口径：stock_daily 每次启动增量补（ON CONFLICT DO NOTHING，源库仍在回填）；
# 其余四表仅当目标表为空时整表灌入（lhb_seat 无主键，不能 ON CONFLICT）。
# stock_daily 的 SQL 里 {is_st} 由源库列探测结果替换（契约 v0.3：源库可能还没 ALTER 出该列）。
_SYNC_TABLES: list[tuple[str, str, bool]] = [
    (
        "stock_daily",
        # 显式列名：旧目标库的 is_st 由 ALTER 追加在末尾，位置插入会错位。
        "INSERT INTO stock_daily(code, trade_date, open, high, low, close, pre_close,"
        " volume, amount, pct_chg, turnover, adj_factor, is_limit_up, is_limit_down,"
        " is_st, as_of, source)"
        " SELECT code, CAST(trade_date AS DATE), open, high, low,"
        " close, pre_close, volume, amount, pct_chg, turnover, adj_factor,"
        " (is_limit_up <> 0), (is_limit_down <> 0), {is_st},"
        " CAST(as_of AS TIMESTAMP), 'db'"
        " FROM src.stock_daily ON CONFLICT DO NOTHING",
        True,
    ),
    (
        "limit_up_pool",
        "INSERT INTO limit_up_pool SELECT code, CAST(trade_date AS DATE), limit_type,"
        " board_count, first_time, last_time, CAST(as_of AS TIMESTAMP)"
        " FROM src.limit_up_pool ON CONFLICT DO NOTHING",
        False,
    ),
    (
        "fund_flow",
        "INSERT INTO fund_flow SELECT code, CAST(trade_date AS DATE), main_net_inflow,"
        " super_large, large, medium, small, CAST(as_of AS TIMESTAMP)"
        " FROM src.fund_flow ON CONFLICT DO NOTHING",
        False,
    ),
    (
        "sector_daily",
        "INSERT INTO sector_daily SELECT sector_code, sector_name,"
        " CAST(trade_date AS DATE), pct_chg, amount, rank, up_count, down_count,"
        " CAST(as_of AS TIMESTAMP) FROM src.sector_daily ON CONFLICT DO NOTHING",
        False,
    ),
    (
        "lhb_seat",
        "INSERT INTO lhb_seat SELECT code, CAST(trade_date AS DATE), seat_name, side,"
        " buy_amount, sell_amount, CAST(as_of AS TIMESTAMP) FROM src.lhb_seat",
        False,
    ),
]


def _count(conn, table: str) -> int:
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except Exception:
        return -1


def _source_columns(conn, table: str) -> set[str]:
    """探测 attach 的源 SQLite 表列名；表不存在时返回空集。"""
    try:
        rows = conn.execute(f"PRAGMA table_info('src.{table}')").fetchall()
    except Exception as e:
        log.warning("探测源表 %s 列失败: %s", table, e)
        return set()
    return {r[1] for r in rows}


def _render_sync_sql(conn, table: str, sql: str) -> str:
    """按源表实际列填充同步 SQL 模板。

    契约 v0.3 的 stock_daily.is_st 是后加的：源库尚未 ALTER 出该列时用
    NULL AS is_st 保持目标列结构一致；其余未知占位符直接报错，不静默吞掉。
    """
    if "{is_st}" not in sql:
        return sql
    cols = _source_columns(conn, table)
    if not cols:
        raise ValueError(f"源表 {table} 不存在或无列信息")
    is_st = "TRY_CAST(is_st AS BOOLEAN)" if "is_st" in cols else "NULL"
    return sql.replace("{is_st}", is_st)


def _source_available() -> bool:
    """源库存在且可读（能查到 stock_daily）才算可用。

    可用时绝不 seed：真实库没数据就用空表，假数据会盖住真实行情。
    """
    if not SOURCE_SQLITE.exists() or _is_duckdb_file(SOURCE_SQLITE):
        return False
    try:
        src = sqlite3.connect(f"file:{SOURCE_SQLITE.as_posix()}?mode=ro", uri=True)
        try:
            src.execute("SELECT COUNT(*) FROM stock_daily").fetchone()
        finally:
            src.close()
        return True
    except Exception as e:
        log.warning("探测源库失败: %s", e)
        return False


def _sync_from_sqlite(conn) -> bool:
    """DuckDB 目标：attach 源 SQLite，按表同步。返回 attach 是否成功。

    单表失败只告警、不影响其它表与启动；源库缺失/损坏时返回 False。
    """
    if not SOURCE_SQLITE.exists():
        return False
    try:
        conn.execute("INSTALL sqlite")
        conn.execute("LOAD sqlite")
        conn.execute(f"ATTACH '{SOURCE_SQLITE.as_posix()}' AS src (TYPE sqlite, READ_ONLY)")
    except Exception as e:  # 源库损坏/扩展不可用 -> 走种子
        log.warning("attach 源库失败，回退种子: %s", e)
        return False
    try:
        # 先清种子再同步：种子行与真实行同主键时 ON CONFLICT DO NOTHING 会挡住
        # 真实数据，必须先删掉 source='seed' 的行。attach 失败时不会走到这里，
        # 种子保留，行为与改动前一致。
        try:
            conn.execute("DELETE FROM stock_daily WHERE source='seed'")
        except Exception as e:  # 旧目标库无 source 列：跳过清理
            log.warning("清理种子行失败: %s", e)
        for table, sql, incremental in _SYNC_TABLES:
            try:
                if incremental or _count(conn, table) == 0:
                    conn.execute(_render_sync_sql(conn, table, sql))
            except Exception as e:  # 源库缺表/字段不一致：跳过该表
                log.warning("同步 %s 失败: %s", table, e)
        return True
    finally:
        try:
            conn.execute("DETACH src")
        except Exception:
            pass


def init() -> None:
    global BACKEND, DB_PATH, SOURCE, _initialized

    with _init_lock:
        if _initialized:
            return
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        if _duckdb_available():
            BACKEND = "duckdb"
            DB_PATH = str(TARGET)
        else:
            BACKEND = "sqlite"
            DB_PATH = str(SOURCE_SQLITE)
            log.warning("DuckDB 不可用，回退 SQLite: %s", DB_PATH)

        conn = _open()
        try:
            _exec_init(conn)
            count = conn.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
            synced = False
            if BACKEND == "duckdb":
                # 总是尝试同步：stock_daily 增量补（源库仍在回填），四张辅表空时整表灌入。
                synced = _sync_from_sqlite(conn)
                count = conn.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
            if count == 0 and not synced and not _source_available():
                # 源库可用时不 seed（即使同步后表为空）：真实库没数据就用空表，
                # 不能用假数据掩盖。仅源库缺失/不可读时才兜底。
                _seed(conn)
                SOURCE = "seed"
            else:
                SOURCE = "db" if (synced or BACKEND == "sqlite") else "seed"
        finally:
            conn.close()

        _initialized = True
        log.info("backend=%s db=%s source=%s", BACKEND, DB_PATH, SOURCE)


def health() -> dict:
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
    # seed_rows 与 source 分开：source 表示同步是否成功，seed_rows 表示表里是否
    # 还残留假数据，两者语义不同，混在一个字段里会误读。
    try:
        seed_rows = int(
            conn.execute("SELECT COUNT(*) FROM stock_daily WHERE source='seed'").fetchone()[0]
        )
    except Exception:
        seed_rows = 0
    return {"status": "ok", "db": DB_PATH, "backend": BACKEND,
            "stock_daily_rows": int(n), "source": SOURCE,
            "seed_rows": seed_rows,
            "source_db": str(SOURCE_SQLITE),
            "tables": {t: _count(conn, t) for t, _, _ in _SYNC_TABLES}}


def _has_col(conn, table: str, col: str) -> bool:
    try:
        rows = conn.execute(f"PRAGMA table_info('{table}')").fetchall()
    except Exception:
        return False
    return any(r[1] == col for r in rows)


def _select_cols() -> str:
    # 回退 SQLite 时目标库可能就是旧 canonical，未必有 is_st（v0.3 才加）。
    has_is_st = _has_col(get_conn(), "stock_daily", "is_st")
    cols = []
    for c in DAILY_COLS:
        if c == "is_st" and not has_is_st:
            cols.append("NULL AS is_st")
        elif BACKEND == "duckdb" and c in _NUMERIC:
            cols.append(f"CAST({c} AS DOUBLE) AS {c}")
        else:
            cols.append(c)
    return ", ".join(cols)


def daily(code: str, start: str | None, end: str | None) -> list[dict]:
    """返回日线行；调用方需要 total 时用 daily_page()。"""
    rows, _ = daily_page(code, start, end)
    return rows


def _where_daily(code: str, start: str | None, end: str | None) -> tuple[str, list]:
    """查询条件；换代码按 ``alias_codes`` 取并集，并过滤镜像行。

    item 74 方案③：``302132.SZ`` 查切换日前的历史要带上 ``300114.SZ``，
    ``300114.SZ`` 查到的行统一按新代码返回。只在查询侧过滤，不改同步逻辑。
    """
    clauses: list[str] = []
    args: list = []
    if code:
        aliases = alias_codes(code)
        clauses.append(f"code IN ({', '.join('?' for _ in aliases)})")
        args.extend(aliases)
    if start:
        clauses.append("trade_date>=?")
        args.append(start)
    if end:
        clauses.append("trade_date<=?")
        args.append(end)
    clause, cparams = valid_row_sql()
    clauses.append(clause)
    args.extend(cparams)
    return " WHERE " + " AND ".join(clauses), args


def _apply_security_map(rows: list[dict]) -> list[dict]:
    """换代码映射 + 拼接复权对齐（与其它下游同一份口径）。"""
    for r in rows:
        code = r.get("code")
        if code is None:
            continue
        k = rescale_factor(code, r.get("trade_date"))
        if k != 1.0:
            for col in PRICE_FIELDS:
                if r.get(col) is not None:
                    r[col] = float(r[col]) * k
        r["code"] = canonical_symbol(code)
    return rows


def _iso_rows(out: list[dict]) -> list[dict]:
    for r in out:
        for k, v in r.items():
            if k in ("trade_date", "as_of") and hasattr(v, "isoformat"):
                r[k] = v.isoformat()
    return out


def daily_page(code: str, start: str | None, end: str | None,
               limit: int | None = None, offset: int = 0) -> tuple[list[dict], int]:
    """按 code/日期区间取日线；limit=None 表示不分页。返回 (rows, total)。"""
    where, args = _where_daily(code, start, end)
    total = int(
        get_conn().execute(f"SELECT COUNT(*) FROM stock_daily{where}", tuple(args)).fetchone()[0]
    )
    sql = f"SELECT {_select_cols()} FROM stock_daily{where} ORDER BY trade_date, code"
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        args = [*args, int(limit), int(offset)]
    elif offset:
        sql += " LIMIT -1 OFFSET ?"
        args = [*args, int(offset)]
    return _iso_rows(_apply_security_map(_rows(sql, tuple(args)))), total


def latest_trade_date() -> dict:
    """stock_daily 最大 trade_date + 该日最晚 as_of 判定是否收盘。

    库空时返回 has_data=false / trade_date=null，不抛 500。
    """
    row = _rows("SELECT MAX(trade_date) AS d FROM stock_daily")[0]
    raw = row["d"]
    if raw is None:
        return {"trade_date": None, "has_data": False, "is_closed": False,
                "as_of": None, "source": SOURCE}
    d = raw.isoformat() if hasattr(raw, "isoformat") else str(raw)[:10]
    as_of = _rows("SELECT MAX(CAST(as_of AS VARCHAR)) AS a FROM stock_daily"
                  " WHERE trade_date=?", (d,))[0]["a"]
    as_of_s = str(as_of).replace("T", " ") if as_of is not None else None
    closed = bool(as_of_s and str(as_of_s)[11:19] >= "15:00:00")
    return {"trade_date": d, "has_data": True, "is_closed": closed,
            "as_of": as_of_s, "source": SOURCE}


def latest_closes(codes: list[str], date: str) -> dict[str, float]:
    """每只 code 取不晚于 date 的最近收盘价（前复权），缺行情不补。

    换代码按 ``alias_codes`` 取并集：``302132.SZ`` 切换日前的收盘价来自
    ``300114.SZ``，并按 ``k`` 重标到新代码的复权基准。
    """
    out: dict[str, float] = {}
    col = "CAST(close AS DOUBLE)" if BACKEND == "duckdb" else "close"
    clause, cparams = valid_row_sql()
    for code in codes:
        aliases = alias_codes(code)
        row = _rows(
            f"SELECT code, trade_date, {col} AS close FROM stock_daily"
            f" WHERE code IN ({', '.join('?' for _ in aliases)})"
            f" AND trade_date<=? AND close IS NOT NULL AND {clause}"
            " ORDER BY trade_date DESC LIMIT 1",
            (*aliases, date, *cparams),
        )
        if row and row[0]["close"] is not None:
            k = rescale_factor(row[0]["code"], row[0]["trade_date"])
            out[code] = float(row[0]["close"]) * k
    return out


def pct_chg_values(date: str) -> list[float | None]:
    """当日全部有效 pct_chg（含 NULL），NULL 保留为 None，用于自洽计数。

    换代码的镜像行被过滤，所以 ``up+down+flat+null == 当日有效行数`` 自洽；
    ``pct_chg`` 是原始价涨跌幅，与复权基准无关，不重标。
    """
    col = "CAST(pct_chg AS DOUBLE)" if BACKEND == "duckdb" else "pct_chg"
    clause, cparams = valid_row_sql()
    out = _rows(
        f"SELECT {col} AS pct_chg FROM stock_daily WHERE trade_date=? AND {clause}",
        (date, *cparams),
    )
    return [None if r["pct_chg"] is None else float(r["pct_chg"]) for r in out]


def pct_chgs(date: str) -> list[float]:
    return [v for v in pct_chg_values(date) if v is not None]
