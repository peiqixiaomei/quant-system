"""可选补充数据（ST 标记 / 行业归属）。

契约 v0.3 起 ``stock_daily`` 带逐日 ``is_st``（Baostock ``isST``），这是 ST 判定的
**首选**来源，无前视偏差。旧快照（``stock_meta.is_st`` / 旧库
``st_stock_universe.is_st``）保留为**后备**，只在该日无历史标记时降级使用。

加载规则：
- 只有「当日所有行都写入了 ``is_st``（``COUNT(is_st)=COUNT(*)``）」的交易日才被视为
  历史覆盖完整；半覆盖的日期不参与历史判定，避免把未重采的股票误判为非 ST。
- 主库 ``stock_daily.is_st`` 有完整日期时 ``st_source="stock_daily.is_st"``。
- 主库 ``stock_meta(code, is_st)`` / ``stock_universe(code, is_st)`` 或 ``--aux-db``
  旧库 ``st_stock_universe.is_st`` 作为快照后备，记录在 ``st_snapshot_source``。
- 行业：主库 ``stock_industry`` 或 ``--aux-db`` 旧库（同花顺一级行业）。
- 两条 ST 来源都没有时 ``is_st`` 返回 ``None``（未知，不剔除）。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from data.security_map import canonical_symbol

ST_SOURCE_HISTORY = "stock_daily.is_st"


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
    # 快照 ST（后备）：裸码集合
    st_codes: set[str] = field(default_factory=set)
    st_source: str = "none"
    # 历史 ST：仅含 is_st 全覆盖的交易日
    st_by_date: dict[str, set[str]] = field(default_factory=dict)
    st_covered_dates: set[str] = field(default_factory=set)
    st_snapshot_source: str = "none"
    industry: dict[str, str] = field(default_factory=dict)  # bare code -> sector_code
    industry_source: str = "none"

    @property
    def has_st(self) -> bool:
        return self.st_source != "none"

    @property
    def has_st_history(self) -> bool:
        return bool(self.st_covered_dates)

    @property
    def has_industry(self) -> bool:
        return self.industry_source != "none"

    def describe(self) -> dict[str, str]:
        return {
            "st_source": self.st_source,
            "st_snapshot_source": self.st_snapshot_source,
            "industry_source": self.industry_source,
        }

    def source_for(self, date: str | None) -> str:
        """该日实际生效的 ST 来源；``none`` 表示无数据（未知）。"""
        if date is not None and str(date)[:10] in self.st_covered_dates:
            return ST_SOURCE_HISTORY
        return self.st_snapshot_source

    def is_st(self, code: str, date: str | None = None) -> bool | None:
        """``date`` 当日是否 ST；历史优先，无历史时降级快照，都没有返回 None。"""
        bare = _bare(code)
        if date is not None:
            d = str(date)[:10]
            if d in self.st_covered_dates:
                return bare in self.st_by_date.get(d, ())
        if self.st_codes:
            return bare in self.st_codes
        return None


def _probe_history(conn: sqlite3.Connection, aux: Aux) -> None:
    """读 ``stock_daily.is_st`` 逐日历史（仅全覆盖交易日）。"""
    if not _has_table(conn, "stock_daily"):
        return
    if "is_st" not in _columns(conn, "stock_daily"):
        return
    covered = {
        str(r[0])[:10]
        for r in conn.execute(
            "SELECT trade_date FROM stock_daily GROUP BY trade_date "
            "HAVING COUNT(is_st) = COUNT(*)"
        )
    }
    if not covered:
        return
    aux.st_covered_dates = covered
    for d, code in conn.execute("SELECT trade_date, code FROM stock_daily WHERE is_st = 1"):
        d = str(d)[:10]
        if d in covered:
            aux.st_by_date.setdefault(d, set()).add(_bare(canonical_symbol(code)))
    aux.st_source = ST_SOURCE_HISTORY


def _probe_snapshot(conn: sqlite3.Connection, aux: Aux) -> None:
    """主库快照 ST（``stock_meta`` / ``stock_universe``）。"""
    for table in ("stock_meta", "stock_universe"):
        if not _has_table(conn, table):
            continue
        cols = _columns(conn, table)
        if {"code", "is_st"} <= cols:
            if aux.st_snapshot_source == "none":
                aux.st_codes = {
                    _bare(r[0])
                    for r in conn.execute(
                        f"SELECT code FROM {table} WHERE is_st IS NOT NULL AND is_st <> 0"
                    )
                }
                aux.st_snapshot_source = table
                if aux.st_source == "none":
                    aux.st_source = table


def _probe_main(conn: sqlite3.Connection, aux: Aux) -> None:
    _probe_history(conn, aux)
    _probe_snapshot(conn, aux)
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
        if _has_table(conn, "st_stock_universe") and aux.st_snapshot_source == "none":
            cols = _columns(conn, "st_stock_universe")
            if {"code", "is_st"} <= cols:
                aux.st_codes = {
                    _bare(r[0])
                    for r in conn.execute(
                        "SELECT code FROM st_stock_universe "
                        "WHERE is_st IS NOT NULL AND is_st <> 0"
                    )
                }
                aux.st_snapshot_source = f"aux:{path.name}:st_stock_universe"
                if aux.st_source == "none":
                    aux.st_source = aux.st_snapshot_source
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
