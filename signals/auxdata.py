"""可选补充数据（ST 标记 / 行业归属）。

契约 v0.1 的行情库没有 ST 字段，也没有个股→行业映射表：
- ``stock_daily`` 只有 OHLCV/涨跌停标记；
- ``sector_daily`` 只有板块级日线，没有成分股。

因此本模块提供两条**可选**补口，均只读、缺失时降级并在 meta 里如实标注：

1. 主库若存在 ``stock_meta(code, is_st)`` 或 ``stock_universe(code, is_st)``，
   直接使用；若存在 ``stock_industry(code, sector_code)`` 则用作行业映射。
2. ``--aux-db`` 指向旧库（只读）时，从 ``st_stock_universe.is_st`` 取 ST，
   从 ``st_sector_member`` + ``st_sector_daily(kind='hy')`` 取同花顺一级行业。

两条都没有时：ST 判定返回 ``None``（未知，不剔除），行业缺失时
``scope=sector`` 降级为 ``market``，meta 中标记 ``degraded``。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _bare(code: str) -> str:
    """``000158.SZ`` -> ``000158``；已裸码原样返回。"""
    return str(code).split(".")[0]


@dataclass
class Aux:
    st_codes: set[str] = field(default_factory=set)
    st_source: str = "none"
    industry: dict[str, str] = field(default_factory=dict)  # bare code -> sector_code
    industry_source: str = "none"

    @property
    def has_st(self) -> bool:
        return self.st_source != "none"

    @property
    def has_industry(self) -> bool:
        return self.industry_source != "none"

    def describe(self) -> dict[str, str]:
        return {"st_source": self.st_source, "industry_source": self.industry_source}


def _probe_main(conn: sqlite3.Connection, aux: Aux) -> None:
    for table in ("stock_meta", "stock_universe"):
        if not _has_table(conn, table):
            continue
        cols = _columns(conn, table)
        if {"code", "is_st"} <= cols and not aux.has_st:
            aux.st_codes = {
                _bare(r[0])
                for r in conn.execute(
                    f"SELECT code FROM {table} WHERE is_st IS NOT NULL AND is_st <> 0"
                )
            }
            aux.st_source = table
    if _has_table(conn, "stock_industry") and not aux.has_industry:
        if {"code", "sector_code"} <= _columns(conn, "stock_industry"):
            aux.industry = {
                _bare(r[0]): str(r[1])
                for r in conn.execute("SELECT code, sector_code FROM stock_industry")
            }
            aux.industry_source = "stock_industry"


def _probe_aux_db(aux_path: str | Path, aux: Aux) -> None:
    path = Path(aux_path)
    if not path.exists():
        raise FileNotFoundError(f"aux-db 不存在: {path}")
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        if _has_table(conn, "st_stock_universe") and not aux.has_st:
            cols = _columns(conn, "st_stock_universe")
            if {"code", "is_st"} <= cols:
                aux.st_codes = {
                    _bare(r[0])
                    for r in conn.execute(
                        "SELECT code FROM st_stock_universe "
                        "WHERE is_st IS NOT NULL AND is_st <> 0"
                    )
                }
                aux.st_source = f"aux:{path.name}:st_stock_universe"
        if (
            _has_table(conn, "st_sector_member")
            and _has_table(conn, "st_sector_daily")
            and not aux.has_industry
        ):
            # kind='hy' 为同花顺一级行业，一只股票恰好一个（已验证无多归属）。
            rows = conn.execute(
                "SELECT m.code, m.node FROM st_sector_member m "
                "JOIN (SELECT DISTINCT node FROM st_sector_daily WHERE kind='hy') s "
                "ON s.node = m.node"
            )
            aux.industry = {_bare(c): str(n) for c, n in rows}
            if aux.industry:
                aux.industry_source = f"aux:{path.name}:sector_member/hy"
    finally:
        conn.close()


def load_aux(conn: sqlite3.Connection, aux_db: str | Path | None = None) -> Aux:
    aux = Aux()
    _probe_main(conn, aux)
    if aux_db is not None:
        _probe_aux_db(aux_db, aux)
    return aux
