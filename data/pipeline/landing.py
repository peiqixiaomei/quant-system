"""落地器：DataFrame -> 契约表。

规则（全部来自 contracts/）：
- 建表只用 contracts/db-schema.sql（本模块只读，不修改）。
- 每行写 as_of（数据可得时点，默认取本地收盘后写入时刻）。
- 缺失写 NULL，绝不补 0：NaN/NaT/None -> SQL NULL。
- 幂等：按契约主键 UPSERT；无声明主键的表（lhb_seat）按 (code, trade_date) 整股整日替换。
- 契约缺表（stock_fina）明确报错，不偷偷建表。

用法::

    from data.pipeline.landing import Landing, connect
    con = connect("data/quant.db")
    Landing(con).write(df, "stock_daily")
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from data.collectors import schema

log = logging.getLogger("data.pipeline.landing")

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_SCHEMA = ROOT / "contracts" / "db-schema.sql"
DEFAULT_DB = ROOT / "data" / "quant.db"

# db-schema.sql 中真实存在的表
CONTRACT_TABLES = frozenset({
    "stock_daily", "sector_daily", "fund_flow", "lhb_seat", "limit_up_pool",
    "signal_def", "backtest_run", "paper_account", "paper_order", "paper_position",
})

# db-schema.sql 里声明了 PRIMARY KEY 的表 -> 用 UPSERT；其余用业务键先删后插。
# lhb_seat 在契约里没有主键（同一席位同一天可能多条），因此不能 UPSERT。
CONTRACT_PK: dict[str, tuple[str, ...]] = {
    "stock_daily": ("code", "trade_date"),
    "sector_daily": ("sector_code", "trade_date"),
    "fund_flow": ("code", "trade_date"),
    "limit_up_pool": ("code", "trade_date"),
}


class ContractTableMissing(RuntimeError):
    """契约字典里有、db-schema.sql 里没有的表。需要走契约决策门，不能在数据层私建。"""


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


# 契约演进新增列：CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，
# 这里按 (表, 列, 类型) 幂等 ALTER，避免旧库缺列导致 UPSERT 报错。
_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("stock_daily", "is_st", "BOOLEAN"),
)


def _ensure_added_columns(con: sqlite3.Connection) -> None:
    for table, column, ddl_type in _ADDED_COLUMNS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")
            log.info("schema: ALTER TABLE %s ADD COLUMN %s %s", table, column, ddl_type)


def ensure_schema(con: sqlite3.Connection) -> None:
    """执行契约 DDL（只读引用 contracts/db-schema.sql），并为旧库补契约新增列。"""
    con.executescript(CONTRACT_SCHEMA.read_text(encoding="utf-8"))
    _ensure_added_columns(con)
    con.commit()


def now_as_of(tz: str = "Asia/Shanghai") -> str:
    """当前时刻作为 as_of。用带时区的本地时间字符串（SQLite 无 TZ 类型）。"""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:  # pragma: no cover - 极简环境兜底
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class WriteResult:
    dataset: str
    table: str
    rows_in: int
    rows_written: int
    as_of: str

    def as_dict(self) -> dict:
        return {
            "dataset": self.dataset, "table": self.table,
            "rows_in": self.rows_in, "rows_written": self.rows_written,
            "as_of": self.as_of,
        }


class Landing:
    def __init__(self, con: sqlite3.Connection, *, as_of: str | None = None):
        self.con = con
        self.as_of = as_of  # None 表示每次写入取当前时刻

    # ------------------------------------------------------------------ 主入口
    def write(self, df: pd.DataFrame, dataset: str, *, as_of: str | None = None) -> WriteResult:
        if dataset not in schema.DATASET_COLUMNS:
            raise ValueError(f"未知数据集 {dataset}")
        if dataset not in CONTRACT_TABLES:
            raise ContractTableMissing(
                f"contracts/db-schema.sql 无表 {dataset}（data-dictionary 有定义）；"
                "需走契约决策门补表，数据层不私建。"
            )
        table = dataset
        columns = schema.DATASET_COLUMNS[dataset]
        stamp = as_of or self.as_of or now_as_of()
        rows_in = 0 if df is None else len(df)

        if df is None or df.empty:
            return WriteResult(dataset, table, rows_in, 0, stamp)

        missing = [c for c in columns if c not in df.columns]
        if missing:
            raise ValueError(f"{dataset} 缺少契约列: {missing}")

        payload = df[columns].copy()
        # 历史回填每行的数据可得时点不同（= 该行 trade_date 15:30），
        # 若 df 自带 as_of 列则逐行采用；否则统一写 stamp（增量口径）。
        if "as_of" in df.columns:
            payload["as_of"] = df["as_of"].astype(object)
            payload["as_of"] = payload["as_of"].where(payload["as_of"].notna(), stamp)
        else:
            payload["as_of"] = stamp
        payload = _nullify(payload)

        records = [tuple(r) for r in payload.itertuples(index=False, name=None)]
        pk = CONTRACT_PK.get(dataset)
        with self.con:  # 事务
            if pk:
                written = self._upsert(table, columns + ["as_of"], pk, records)
            else:
                written = self._replace_by_key(table, columns + ["as_of"], dataset, payload)
        log.info("landed %s: in=%d written=%d as_of=%s", dataset, rows_in, written, stamp)
        return WriteResult(dataset, table, rows_in, written, stamp)

    # ------------------------------------------------------------------ UPSERT
    def _upsert(
        self, table: str, columns: list[str], pk: tuple[str, ...], records: list[tuple]
    ) -> int:
        col_list = ",".join(columns)
        placeholders = ",".join("?" * len(columns))
        updates = ",".join(f"{c}=excluded.{c}" for c in columns if c not in pk)
        sql = (
            f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "
            f"ON CONFLICT({','.join(pk)}) DO UPDATE SET {updates}"
        )
        self.con.executemany(sql, records)
        return len(records)

    # ------------------------------------------------------------------ 无主键表
    def _replace_by_key(
        self, table: str, columns: list[str], dataset: str, payload: pd.DataFrame
    ) -> int:
        """lhb_seat 无声明主键：按 (code, trade_date) 先删后插，保证重跑幂等。"""
        col_list = ",".join(columns)
        placeholders = ",".join("?" * len(columns))
        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"
        # 无主键表：按 (code, trade_date) 整日整股替换，保证重跑幂等且不残留旧席位
        delete_sql = f"DELETE FROM {table} WHERE code=? AND trade_date=?"
        pairs = payload[["code", "trade_date"]].drop_duplicates()
        for row in pairs.itertuples(index=False, name=None):
            self.con.execute(delete_sql, row)
        records = [tuple(r) for r in payload[columns].itertuples(index=False, name=None)]
        self.con.executemany(sql, records)
        return len(records)


def _nullify(df: pd.DataFrame) -> pd.DataFrame:
    """NaN/NaT/None -> None（SQL NULL），并保持列序。"""
    out = df.astype(object).where(pd.notna(df), None)
    return out


def table_stats(con: sqlite3.Connection, table: str, date: str | None = None) -> dict:
    """简单落地校验：行数、日期范围、as_of 覆盖。"""
    if table not in CONTRACT_TABLES:
        raise ContractTableMissing(table)
    date_col = "trade_date"
    where, args = ("", ())
    if date:
        where, args = (f" WHERE {date_col}=?", (date,))
    row = con.execute(
        f"SELECT COUNT(*), MIN({date_col}), MAX({date_col}), "
        f"SUM(CASE WHEN as_of IS NULL THEN 1 ELSE 0 END) FROM {table}{where}", args
    ).fetchone()
    return {
        "table": table,
        "rows": row[0],
        "date_min": row[1],
        "date_max": row[2],
        "as_of_missing": row[3] or 0,
    }
