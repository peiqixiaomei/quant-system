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

本模块是这套逻辑的唯一来源；不要在别处再写一份 if。``adj_missing`` 巡检仍按
库内行数计 1,124 行（1,046 行换代码继承 + 78 行新股首端），属 item 75/83 范围。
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
