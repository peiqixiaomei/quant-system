"""证券代码映射：换代码不换公司（item 74 方案③，下游去重）。

背景（canonical 只读实测，2026-12-06）：

- ``302132.SZ``（中航成飞）与 ``300114.SZ``（中航电测）是同一家公司的**换代码**，
  不是两只独立证券。Baostock ``query_stock_basic``：300114 于 2025-02-17 退市、
  302132 同日启用。
- 库内 2020-09-30 ~ 2025-02-14 的 1,046 行里，302132 是 300114 的未复权镜像
  （volume/amount 逐日相等，``300114.close / 302132.close == 300114.adj_factor``），
  属重复数据，不是回填缺失。

处置（owner 定案，方案③）：**不改库、不删行、不升契约版本**，只在下游构造股票池
时把旧代码映射到新代码、丢弃新代码在切换日之前的镜像行。映射后 302132 是一条
从 2020-09-30 到最新日的连续序列：切换日前来自 300114，切换日起来自 302132。

**拼接必须复权对齐**：两段的复权基准不同（旧段末端 ``adj_factor=1.0``，即原始价；
新段起点 ``adj_factor=0.986265``，即 qfq 价），只改 code 会在切换日凭空造出
``-7.07%`` 的跳空（真实 ``pct_chg=-5.78%``）。因此旧段价格按
``k = adj_new_first / adj_old_last = 0.986265`` 重标：``open/high/low/close/pre_close``
与 ``adj_factor`` 同乘 k（``close/adj_factor`` 不变，仍是 0.01 整数倍），
``volume/amount/turnover/pct_chg`` 不动。重标后 ``pre_close_t == close_{t-1}``
在拼接点连续，``adj_factor`` 单调不减，``validate_adj_factor`` 可通过。

本模块是这套逻辑的唯一来源（映射表、行过滤、重标系数）；不要在别处再写一份 if
或各自算 k。``adj_missing`` 巡检仍按库内行数计 1,124 行（1,046 行换代码继承 +
78 行新股首端），属 item 75/83 范围。
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

# 显式常量表：只记录已核实的换代码，新增需附源端证据（公告 / query_stock_basic）。
SECURITY_CODE_CHANGES: tuple[dict[str, str], ...] = (
    {
        "from": "300114.SZ",
        "to": "302132.SZ",
        "switch_date": "2025-02-17",
        "reason": "换代码（中航电测→中航成飞），同一证券",
    },
)

_TO_NEW = {c["from"]: c["to"] for c in SECURITY_CODE_CHANGES}
_TO_OLD = {c["to"]: c["from"] for c in SECURITY_CODE_CHANGES}
_SWITCH_BY_OLD = {c["from"]: c["switch_date"] for c in SECURITY_CODE_CHANGES}
_SWITCH_BY_NEW = {c["to"]: c["switch_date"] for c in SECURITY_CODE_CHANGES}

# 拼接重标系数：``k = adj_new_first / adj_old_last``。
# canonical 只读实测（2026-12-06）：旧段 300114.SZ 末行 adj_factor=1.0，
# 新段 302132.SZ 首行（2025-02-17）adj_factor=0.986265。
SPLICE_SCALE: dict[str, float] = {"300114.SZ": 0.986265}

# 需要随 k 重标的价格列（pct_chg/volume/amount/turnover 与复权基准无关，不动）。
PRICE_FIELDS: tuple[str, ...] = ("open", "high", "low", "close", "pre_close")


def canonical_symbol(code: str) -> str:
    """把旧代码映射到新代码；非映射代码原样返回（只去首尾空白）。"""
    c = str(code).strip()
    return _TO_NEW.get(c, c)


def alias_codes(code: str) -> tuple[str, ...]:
    """该证券在库内可能用过的全部代码（含自身），用于 ``WHERE code IN (...)``。"""
    c = str(code).strip()
    if c in _TO_OLD:
        return (c, _TO_OLD[c])
    if c in _TO_NEW:
        return (c, _TO_NEW[c])
    return (c,)


def is_valid_row(code: str, trade_date: str) -> bool:
    """该 ``(code, trade_date)`` 行是否算有效。

    规则（切换日之前/之后各只保留一侧）：

    - 新代码：``trade_date >= switch_date`` 有效（之前是旧代码的未复权镜像，丢弃）；
    - 旧代码：``trade_date < switch_date`` 有效（之后本无行）；
    - 其他代码：全部有效。

    ``trade_date`` 取 ISO 前 10 位（``YYYY-MM-DD``），与库内格式一致。
    """
    c = str(code).strip()
    d = str(trade_date)[:10]
    if c in _SWITCH_BY_NEW:
        return d >= _SWITCH_BY_NEW[c]
    if c in _SWITCH_BY_OLD:
        return d < _SWITCH_BY_OLD[c]
    return True


def valid_row_sql() -> tuple[str, list[str]]:
    """:func:`is_valid_row` 的 SQL 等价条件，供不便逐行过滤的查询使用。

    返回 ``(where_clause, params)``；条件为 ``AND`` 连接，与其它 ``WHERE``
    子句并列即可。映射表是唯一来源，新增换代码自动生效。
    """
    clauses: list[str] = []
    params: list[str] = []
    for c in SECURITY_CODE_CHANGES:
        # 新代码切换日前的镜像行、旧代码切换日起的行都排除。
        clauses.append("NOT (code=? AND trade_date<?)")
        params.extend([c["to"], c["switch_date"]])
        clauses.append("NOT (code=? AND trade_date>=?)")
        params.extend([c["from"], c["switch_date"]])
    return (" AND ".join(clauses) if clauses else "1=1"), params


def rescale_factor(code: str, trade_date: str) -> float:
    """该行拼接时价格与 ``adj_factor`` 需要乘的系数；无需重标的行返回 ``1.0``。

    只有「旧代码、切换日之前」的行需要重标到新代码的复权基准：乘以
    ``k = adj_new_first / adj_old_last``。新代码的行本来就是新基准；其余代码
    不涉及换代码，系数恒为 1.0。
    """
    c = str(code).strip()
    if c not in SPLICE_SCALE:
        return 1.0
    return SPLICE_SCALE[c] if str(trade_date)[:10] < _SWITCH_BY_OLD[c] else 1.0


def rescale_factors(codes: Sequence[str], trade_dates: Sequence[str]) -> np.ndarray:
    """向量化 :func:`rescale_factor`，返回等长 float64 数组。"""
    c = np.asarray(codes, dtype=object)
    d = np.asarray([str(x)[:10] for x in trade_dates], dtype=object)
    out = np.ones(c.shape, dtype=np.float64)
    for old, k in SPLICE_SCALE.items():
        out[(c == old) & (d < _SWITCH_BY_OLD[old])] = k
    return out


def canonical_symbols(codes: Sequence[str]) -> np.ndarray:
    """向量化 :func:`canonical_symbol`，返回等长 object 数组。"""
    out = np.asarray(codes, dtype=object).copy()
    for old, new in _TO_NEW.items():
        out[out == old] = new
    return out


def valid_row_mask(codes: Sequence[str], trade_dates: Sequence[str]) -> np.ndarray:
    """向量化 :func:`is_valid_row`，返回等长 bool 数组。"""
    c = np.asarray(codes, dtype=object)
    d = np.asarray([str(x)[:10] for x in trade_dates], dtype=object)
    ok = np.ones(c.shape, dtype=bool)
    for old, new in _TO_NEW.items():
        switch = _SWITCH_BY_OLD[old]
        ok &= ~((c == new) & (d < switch))
        ok &= ~((c == old) & (d >= switch))
    return ok


def remap_rows(
    codes: Sequence[str], trade_dates: Sequence[str]
) -> tuple[np.ndarray, np.ndarray]:
    """一次返回 ``(映射后的 code 数组, 保留掩码)``；调用方按掩码取行。"""
    return canonical_symbols(codes), valid_row_mask(codes, trade_dates)
