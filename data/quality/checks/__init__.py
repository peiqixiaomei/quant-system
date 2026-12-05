"""数据质量巡检检查集合。

每个模块暴露 ``run(con, ctx) -> CheckResult``，彼此独立、可单测。
只读 canonical 库，不联网、不 import baostock（安全红线）。
"""
from __future__ import annotations

from . import (
    adj_factor,
    as_of,
    breadth,
    calendar,
    delisted,
    four_equal,
    is_st,
    limit,
    limit_crowding,
    ohlc,
    pct_consistency,
    pool_calendar,
    pool_coverage,
    pool_migration_fidelity,
    pool_vs_daily_flags,
    price_volume,
)

# 注册顺序即报告顺序（覆盖率放最前，最该被一句话看到）
CHECKS = [
    pool_coverage,
    pool_migration_fidelity,
    pool_calendar,
    pool_vs_daily_flags,
    limit_crowding,
    breadth,
    pct_consistency,
    limit,
    ohlc,
    price_volume,
    four_equal,
    adj_factor,
    calendar,
    as_of,
    is_st,
    delisted,
]

__all__ = ["CHECKS"]
