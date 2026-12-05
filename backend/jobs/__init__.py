"""收盘后批量调度（信号 → 预警 → 报告）。

入口：``python -m backend.jobs.run_daily --trade-date YYYY-MM-DD``。
本包只在显式调用时读写数据库，import 不启动线程、不建表。
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
