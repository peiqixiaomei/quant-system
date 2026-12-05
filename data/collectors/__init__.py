"""数据采集器包。

统一接口：`collector.fetch(dataset, date) -> DataFrame`（契约列，不含 as_of）。
"""
from .base import (
    BaseCollector,
    CollectorConfig,
    CollectorError,
    DataContractError,
    DatasetUnsupported,
    NotTradingDay,
    RateLimiter,
    SourceUnavailable,
    with_retry,
)

__all__ = [
    "BaseCollector", "CollectorConfig", "CollectorError", "DataContractError",
    "DatasetUnsupported", "NotTradingDay", "RateLimiter", "SourceUnavailable", "with_retry",
]
