"""交易日历：从 stock_daily 的 distinct trade_date 推导，不依赖外部日历。

日期统一为 `YYYY-MM-DD` 字符串（ISO 可直接字典序比较）。
"""
from __future__ import annotations

import bisect
import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class TradingCalendar:
    dates: tuple[str, ...]

    # ---------------------------------------------------------------- 构造
    @classmethod
    def from_dates(cls, dates) -> "TradingCalendar":
        return cls(tuple(sorted(set(str(d)[:10] for d in dates))))

    @classmethod
    def from_db(cls, conn: sqlite3.Connection, start: str | None = None,
                end: str | None = None) -> "TradingCalendar":
        sql = "SELECT DISTINCT trade_date FROM stock_daily"
        args: list[str] = []
        conds = []
        if start:
            conds.append("trade_date >= ?")
            args.append(start)
        if end:
            conds.append("trade_date <= ?")
            args.append(end)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        rows = conn.execute(sql, tuple(args)).fetchall()
        return cls.from_dates(r[0] for r in rows)

    # ---------------------------------------------------------------- 查询
    def __len__(self) -> int:
        return len(self.dates)

    def __contains__(self, date: str) -> bool:
        return self._index(date) is not None

    def _index(self, date: str) -> int | None:
        i = bisect.bisect_left(self.dates, date)
        if i < len(self.dates) and self.dates[i] == date:
            return i
        return None

    def is_trading_day(self, date: str) -> bool:
        return self._index(date) is not None

    def index(self, date: str) -> int:
        i = self._index(date)
        if i is None:
            raise KeyError(f"not a trading day: {date}")
        return i

    def next(self, date: str, n: int = 1) -> str | None:
        """date 之后第 n 个交易日；越界返回 None（date 本身必须是交易日）。"""
        i = self.index(date) + n
        return self.dates[i] if 0 <= i < len(self.dates) else None

    def prev(self, date: str, n: int = 1) -> str | None:
        i = self.index(date) - n
        return self.dates[i] if 0 <= i < len(self.dates) else None

    def between(self, start: str | None = None, end: str | None = None) -> list[str]:
        lo = 0 if start is None else bisect.bisect_left(self.dates, start)
        hi = len(self.dates) if end is None else bisect.bisect_right(self.dates, end)
        return list(self.dates[lo:hi])

    def sessions(self, start: str, end: str) -> int:
        """[start, end] 内的交易日数（含端点）。"""
        return len(self.between(start, end))
