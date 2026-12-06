"""采集器统一接口与公共能力：重试、限速、异常分类、交易日历。

统一接口（与任务约定一致）::

    fetch(dataset: str, date: str) -> pd.DataFrame   # 契约列，不含 as_of

- `date` 一律 YYYY-MM-DD（交易日）。非交易日由调用方先过 `is_trade_date`。
- 返回值只做「源 -> 契约列」归一化，as_of 由 data.pipeline.landing 统一写。
- 空结果返回空 DataFrame（列齐全），不抛异常；网络/接口异常抛 CollectorError。
"""
from __future__ import annotations

import logging
import random
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, TypeVar

import pandas as pd

from . import schema

log = logging.getLogger("data.collectors")

T = TypeVar("T")


# ---------------------------------------------------------------- 异常体系
class CollectorError(RuntimeError):
    """采集失败的统一基类。"""


class NotTradingDay(CollectorError):
    """请求日不是交易日（或数据源尚未产出当日数据）。"""


class DatasetUnsupported(CollectorError):
    """该数据源不提供此数据集。"""


class SourceUnavailable(CollectorError):
    """数据源不可达（网络、限流、代理、证书等）。"""


class DataContractError(CollectorError):
    """源数据无法映射到契约列（列缺失/类型不符）。"""


# ---------------------------------------------------------------- 限速器
class RateLimiter:
    """线程安全的最小间隔限速器；可选随机抖动，避免固定节奏被限流。"""

    def __init__(self, min_interval: float = 0.0, jitter: float = 0.0):
        self.min_interval = max(0.0, float(min_interval))
        self.jitter = max(0.0, float(jitter))
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        if self.min_interval <= 0 and self.jitter <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self.min_interval + random.uniform(0, self.jitter)
            gap = now - self._last
            if gap < delay:
                time.sleep(delay - gap)
            self._last = time.monotonic()


# ---------------------------------------------------------------- 重试
def with_retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 1.0,
    backoff: float = 2.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    label: str = "",
) -> T:
    """指数退避重试；最后一次仍失败则原样抛出，由上层转成 CollectorError。"""
    last_exc: BaseException | None = None
    for i in range(max(1, attempts)):
        try:
            return fn()
        except retry_on as exc:  # noqa: PERF203 - 重试必须逐个捕获
            last_exc = exc
            if i == attempts - 1:
                break
            delay = base_delay * (backoff ** i)
            log.warning(
                "retry %s (%d/%d) in %.1fs: %s",
                label or fn.__name__, i + 1, attempts, delay, exc,
            )
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


# ---------------------------------------------------------------- 基类
@dataclass
class CollectorConfig:
    retries: int = 3
    retry_base_delay: float = 1.0
    min_interval: float = 0.0
    jitter: float = 0.0


class BaseCollector(ABC):
    """采集器基类。子类实现 `_fetch(dataset, date)`，返回契约列 DataFrame。"""

    name: str = "base"
    supported: frozenset[str] = frozenset()

    def __init__(self, config: CollectorConfig | None = None):
        self.config = config or CollectorConfig()
        self.limiter = RateLimiter(self.config.min_interval, self.config.jitter)

    # ---- 公共入口
    def fetch(self, dataset: str, date: str) -> pd.DataFrame:
        if dataset not in schema.DATASET_COLUMNS:
            raise DatasetUnsupported(f"{self.name}: 未知数据集 {dataset}")
        if dataset not in self.supported:
            raise DatasetUnsupported(f"{self.name}: 不支持 {dataset}")
        date = _normalize_date(date)
        self.limiter.wait()
        try:
            df = with_retry(
                lambda: self._fetch(dataset, date),
                attempts=self.config.retries,
                base_delay=self.config.retry_base_delay,
                retry_on=(CollectorError, ConnectionError, TimeoutError, OSError),
                label=f"{self.name}.{dataset}",
            )
        except (DatasetUnsupported, NotTradingDay, DataContractError):
            raise
        except CollectorError:
            raise
        except Exception as exc:  # 第三方库异常统一包装
            raise SourceUnavailable(f"{self.name}.{dataset} 失败: {exc}") from exc
        if df is None:
            return schema.empty(dataset)
        return schema.finalize(df, dataset, date)

    # ---- 子类实现
    @abstractmethod
    def _fetch(self, dataset: str, date: str) -> pd.DataFrame:
        ...

    # ---- 可选：交易日历
    def is_trade_date(self, date: str) -> bool:
        raise NotImplementedError(f"{self.name} 未提供交易日历")


def _normalize_date(date: str) -> str:
    """接受 2026-12-04 / 20261204 / datetime，统一为 YYYY-MM-DD。"""
    text = str(date).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        raise ValueError(f"非法日期: {date}")
    return parsed.strftime("%Y-%m-%d")


def compact(date: str) -> str:
    return _normalize_date(date).replace("-", "")
