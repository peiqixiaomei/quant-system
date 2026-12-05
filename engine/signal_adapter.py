"""signals（B2/T5）→ engine（B3/T6）适配层。

为什么需要它：两个包的公共接口不同，但语义可以一一对齐。

| signals 侧 | engine 侧 | 适配方式 |
| --- | --- | --- |
| `Signal.run(view, date, params) -> RunResult` | `SignalSource.generate(access, date) -> list[SignalRow]` | `SignalBacktestSource` 包一层 |
| `MarketView`（自带 SQLite 连接，`as_of` 硬约束） | `DataAccess`（内存 `DataStore`，`as_of` 硬约束） | `StoreView` 用 `DataStore` 实现 `MarketView` 的**鸭子类型**子集 |
| `SignalResult(code, trade_date, direction, score, reason)` | `SignalRow(code, trade_date, direction, score)` | 字段直接对应，`trade_date` 取**决策日**（信号在 T 日收盘后生成） |
| `signals.base.Bar` | `engine.data.Bar` | 直接复用 engine 的 `Bar`：signals 只按属性读取（open/close/high/low/volume/turnover/pct_chg/is_limit_down），字段齐全 |

`signals/**` 一行未改。`StoreView` 只是把 `MarketView` 的方法用内存数据重写，
并保留同样的 `as_of` 闸门（越过即抛 `FutureDataError`）和 `guard_as_of` 逐行校验，
所以 `signals` 侧的防未来函数逻辑照常生效。

`StoreView` 存在的另一个原因：`MarketView.bars_window` 每天都要把 ~5400 只股票、
~103 根日线从 SQLite 拉出来重建对象，单日 ~5s。直接切片 `DataStore` 里已有的
`Bar` 对象可以降到 ~0.2s，8 个回测组合才跑得完。
"""
from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left, bisect_right
from pathlib import Path

from engine.data import Bar, DataAccess, DataStore, FutureDataError
from engine.signals import SignalRow, SignalSource, validate_signal_rows
from signals.auxdata import Aux
from signals.base import LimitUpRow, guard_as_of
from signals.registry import get as get_signal

# ---------------------------------------------------------------------------
# 涨停池：一次性载入内存（约 3.8 万行 limit_type='up'），按日期索引。
# ---------------------------------------------------------------------------


class LimitUpPool:
    def __init__(self, by_date: dict[str, list[LimitUpRow]]):
        self.by_date = by_date
        self.dates = sorted(by_date)

    @classmethod
    def from_db(cls, db_path: str | Path, start: str | None = None,
                end: str | None = None) -> "LimitUpPool":
        path = Path(db_path)
        if not path.exists():
            raise FileNotFoundError(f"db not found: {path}")
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            sql = ("SELECT code, trade_date, board_count, as_of FROM limit_up_pool "
                   "WHERE limit_type='up'")
            args: list[str] = []
            if start:
                sql += " AND trade_date >= ?"
                args.append(start)
            if end:
                sql += " AND trade_date <= ?"
                args.append(end)
            sql += " ORDER BY trade_date, code"
            rows = conn.execute(sql, tuple(args)).fetchall()
        finally:
            conn.close()
        by_date: dict[str, list[LimitUpRow]] = {}
        for code, trade_date, board_count, as_of in rows:
            d = str(trade_date)[:10]
            if str(as_of)[:10] > d:
                raise FutureDataError(
                    f"limit_up_pool row as_of={as_of} > trade_date={d} (code={code})"
                )
            by_date.setdefault(d, []).append(
                LimitUpRow(code=str(code), trade_date=d,
                           board_count=None if board_count is None else int(board_count))
            )
        return cls(by_date)

    def rows(self, start: str, end: str) -> list[LimitUpRow]:
        lo = bisect_left(self.dates, start)
        hi = bisect_right(self.dates, end)
        out: list[LimitUpRow] = []
        for d in self.dates[lo:hi]:
            out.extend(self.by_date[d])
        return out


# ---------------------------------------------------------------------------
# MarketView 兼容视图（只实现 signals 实际调用的方法）
# ---------------------------------------------------------------------------


class StoreView:
    """用 `DataStore` 实现 `signals.view.MarketView` 的只读子集。

    所有读取都以 `self.as_of` 为上界，越界抛 `FutureDataError`；返回前再用
    `signals.base.guard_as_of` 逐行校验，与 MarketView 的语义一致。
    """

    def __init__(self, store: DataStore, as_of: str, pool: LimitUpPool,
                 aux: Aux | None = None) -> None:
        self.store = store
        self.as_of = str(as_of)[:10]
        self.pool = pool
        self.aux = aux or Aux()
        self._calendar: list[str] | None = None
        self._day_index: dict[str, list[str]] | None = None

    # ------------------------------------------------------------ 基础
    @property
    def st_codes(self) -> set[str]:
        return self.aux.st_codes

    @property
    def st_source(self) -> str:
        return self.aux.st_source

    def calendar(self) -> list[str]:
        if self._calendar is None:
            hi = bisect_right(self.store.dates, self.as_of)
            self._calendar = list(self.store.dates[:hi])
        return self._calendar

    def is_trading_day(self, date: str) -> bool:
        date = str(date)[:10]
        return date <= self.as_of and date in self.store.dates

    def has_daily(self, date: str) -> bool:
        return date in self._codes_on(date)

    def trading_days_before(self, date: str, n: int) -> list[str]:
        cal = [d for d in self.calendar() if d < date]
        return cal[-n:] if n > 0 else []

    # ------------------------------------------------------------ 日线
    def bars(self, code: str, end: str | None = None,
             limit: int | None = None) -> list[Bar]:
        end = self._check(end or self.as_of)
        ds = self.store.dates_by_code.get(code, [])
        hi = bisect_right(ds, end)
        lo = 0 if limit is None else max(0, hi - limit)
        rows = [self.store.bars[(code, d)] for d in ds[lo:hi]]
        guard_as_of(rows, self.as_of, f"bars({code})")
        return rows

    def bars_on(self, date: str) -> list[Bar]:
        date = self._check(date)
        rows = [self.store.bars[(c, date)] for c in self._codes_on(date)]
        guard_as_of(rows, self.as_of, f"bars_on({date})")
        return rows

    def bars_window(self, start: str, end: str) -> dict[str, list[Bar]]:
        end = self._check(end)
        if start > end:
            return {}
        out: dict[str, list[Bar]] = {}
        for code, ds in self.store.dates_by_code.items():
            lo = bisect_left(ds, start)
            hi = bisect_right(ds, end)
            if hi <= lo:
                continue
            # 等价于逐行 guard_as_of：切片上界是 bisect_right(ds, end)，
            # end 已由 _check 保证 <= as_of，故每行 trade_date <= end <= as_of。
            # 这里只校验每段末行，把 O(行数) 的守卫降为 O(代码数)。
            if ds[hi - 1] > self.as_of:
                raise FutureDataError(
                    f"bars_window({code}) 含未来数据 {ds[hi - 1]} > as_of {self.as_of}"
                )
            out[code] = [self.store.bars[(code, d)] for d in ds[lo:hi]]
        return out

    def bar_counts(self, end: str | None = None) -> dict[str, int]:
        end = self._check(end or self.as_of)
        return {
            code: bisect_right(ds, end) for code, ds in self.store.dates_by_code.items()
        }

    def bar_count(self, code: str, end: str | None = None) -> int:
        end = self._check(end or self.as_of)
        return bisect_right(self.store.dates_by_code.get(code, []), end)

    # ------------------------------------------------------------ 涨停池
    def limit_up_rows(self, start: str, end: str | None = None) -> list[LimitUpRow]:
        end = self._check(end or self.as_of)
        rows = self.pool.rows(start, end)
        guard_as_of(rows, self.as_of, "limit_up_rows")
        return rows

    def max_board_on(self, date: str) -> int | None:
        date = self._check(date)
        boards = [r.board_count for r in self.pool.rows(date, date)
                  if r.board_count is not None]
        return max(boards) if boards else None

    def limit_up_dates(self, start: str, end: str | None = None) -> set[str]:
        end = self._check(end or self.as_of)
        return {r.trade_date for r in self.pool.rows(start, end)}

    # ------------------------------------------------------------ 其它
    def is_st(self, code: str, date: str | None = None) -> bool | None:
        """按 view 的决策日 ``date``（默认 ``self.as_of``）查历史 ST，
        无历史覆盖时降级快照；都无数据返回 None。"""
        if not self.aux.has_st:
            return None
        return self.aux.is_st(code, date if date is not None else self.as_of)

    def industry_of(self, code: str) -> str | None:
        if not self.aux.has_industry:
            return None
        return self.aux.industry.get(str(code).split(".")[0])

    # ------------------------------------------------------------ 内部
    def _check(self, date: str) -> str:
        date = str(date)[:10]
        if date > self.as_of:
            raise FutureDataError(
                f"拒绝读取未来数据: 请求 {date}，决策时点 {self.as_of}"
            )
        return date

    def _codes_on(self, date: str) -> list[str]:
        """date 当日有日线的代码（按代码升序，确定性）。"""
        if self._day_index is None:
            idx: dict[str, list[str]] = {}
            for code, ds in self.store.dates_by_code.items():
                for d in ds:
                    idx.setdefault(d, []).append(code)
            for codes in idx.values():
                codes.sort()
            self._day_index = idx
        return self._day_index.get(date, [])


# ---------------------------------------------------------------------------
# SignalSource 适配
# ---------------------------------------------------------------------------


class SignalBacktestSource:
    """把 `signals.Signal` 包成 engine 的 `SignalSource`。

    - `params` 在构造时固定（walkforward 每个候选参数各建一个源）；
    - 输出行的 `trade_date` 取**决策日** `date`：信号在 date 收盘后生成，
      `signals` 侧的原始 `SignalResult.trade_date`（如首阴日）可能更早，属于
      证据字段而非成交时点；
    - 可选共享缓存：walkforward 的 train 窗口高度重叠，同一 (signal, params,
      date) 只算一次。
    """

    def __init__(self, signal_id: str, store: DataStore, pool: LimitUpPool,
                 params: dict | None = None,
                 cache: dict[tuple[str, str, str], list[SignalRow]] | None = None,
                 aux: Aux | None = None) -> None:
        self.signal = get_signal(signal_id)
        self.signal_id = signal_id
        self.store = store
        self.pool = pool
        self.params = dict(params or {})
        self.cache = cache if cache is not None else {}
        self.aux = aux or Aux()
        self._key_params = json.dumps(self.params, sort_keys=True, ensure_ascii=False)
        self.runs = 0
        self.cache_hits = 0

    def generate(self, access: DataAccess, date: str) -> list[SignalRow]:
        date = str(date)[:10]
        if date > access.as_of:
            raise FutureDataError(f"generate({date}) 晚于 as_of={access.as_of}")
        key = (self.signal_id, self._key_params, date)
        cached = self.cache.get(key)
        if cached is not None:
            self.cache_hits += 1
            return list(cached)

        view = StoreView(self.store, date, self.pool, self.aux)
        run = self.signal.run(view, date, self.params)
        rows = [
            SignalRow(code=r.code, trade_date=date, direction=r.direction,
                      score=float(r.score or 0.0))
            for r in run.results
            if r.direction == 1
        ]
        validate_signal_rows(rows, date)
        self.runs += 1
        self.cache[key] = rows
        return list(rows)


def make_source(signal_id: str, params: dict | None, store: DataStore,
                pool: LimitUpPool,
                cache: dict | None = None) -> SignalBacktestSource:
    return SignalBacktestSource(signal_id, store, pool, params, cache)


__all__ = ["LimitUpPool", "StoreView", "SignalBacktestSource", "make_source"]
