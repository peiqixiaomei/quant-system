"""预警取数上下文：只读 SQLite + 硬性 as-of 闸。

设计：
- ``Dataset`` 一次性把区间日线读进内存（回放时避免逐日重复查询），
  但**对外只通过 ``MarketContext`` 暴露**，后者任何访问都会校验
  ``date <= as_of``，越界直接抛 ``AsOfViolation``。
- ``MarketContext`` 同时提供涨停/跌停价计算、封板/触板判定、市场广度统计。
- 回放用的未来收益不在这里算（见 ``alerts/replay.py``），保证评估侧无未来数据。
"""
from __future__ import annotations

import bisect
import sqlite3
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Iterable, Sequence

from alerts.base import AlertError, AsOfViolation
from data.security_map import canonical_symbol, is_valid_row, rescale_factor
from engine.limits import board_of as _engine_board_of
from engine.limits import limit_band_pct as _engine_limit_band_pct

# 主板 ST 涨跌幅限制 2026-07-06 由 5% 放宽到 10%，沪深同断点
# （沪深交易所 2026 年修订《交易规则》；canonical 与 limit_up_pool 双侧验证）。


class DataUnavailable(AlertError):
    """行情库不存在或缺表。"""


@dataclass(frozen=True, slots=True)
class Bar:
    code: str
    trade_date: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    pre_close: float | None
    volume: float | None
    amount: float | None
    pct_chg: float | None
    turnover: float | None
    adj_factor: float | None
    is_st: bool | None
    is_limit_up: bool | None
    is_limit_down: bool | None


_COLS = (
    "code, trade_date, open, high, low, close, pre_close, volume, amount, "
    "pct_chg, turnover, adj_factor, is_st, is_limit_up, is_limit_down"
)


def _norm_date(value: object) -> str:
    return str(value)[:10]


def _as_bool(value: object) -> bool | None:
    if value is None:
        return None
    return bool(value)


def _as_float(value: object) -> float | None:
    return None if value is None else float(value)


def _bar(row: Sequence[object]) -> Bar:
    return Bar(
        code=str(row[0]),
        trade_date=_norm_date(row[1]),
        open=_as_float(row[2]),
        high=_as_float(row[3]),
        low=_as_float(row[4]),
        close=_as_float(row[5]),
        pre_close=_as_float(row[6]),
        volume=_as_float(row[7]),
        amount=_as_float(row[8]),
        pct_chg=_as_float(row[9]),
        turnover=_as_float(row[10]),
        adj_factor=_as_float(row[11]),
        is_st=_as_bool(row[12]),
        is_limit_up=_as_bool(row[13]),
        is_limit_down=_as_bool(row[14]),
    )


def _remap_bar(bar: Bar) -> Bar:
    """换代码映射：旧代码改成新代码，并把旧段价格重标到新代码的复权基准。

    ``k = adj_new_first / adj_old_last``：``open/high/low/close/pre_close`` 与
    ``adj_factor`` 同乘 k，``volume/amount/turnover/pct_chg`` 不动。frozen
    dataclass 需重建。
    """
    canonical = canonical_symbol(bar.code)
    k = rescale_factor(bar.code, bar.trade_date)
    if canonical == bar.code and k == 1.0:
        return bar

    def _scaled(value: float | None) -> float | None:
        return value if value is None else value * k

    return Bar(
        code=canonical,
        trade_date=bar.trade_date,
        open=_scaled(bar.open),
        high=_scaled(bar.high),
        low=_scaled(bar.low),
        close=_scaled(bar.close),
        pre_close=_scaled(bar.pre_close),
        volume=bar.volume,
        amount=bar.amount,
        pct_chg=bar.pct_chg,
        turnover=bar.turnover,
        adj_factor=_scaled(bar.adj_factor),
        is_st=bar.is_st,
        is_limit_up=bar.is_limit_up,
        is_limit_down=bar.is_limit_down,
    )


def limit_rate(code: str, is_st: bool | None, trade_date: str | None = None) -> float:
    """涨跌停幅度：主板 ST 5%（主板 ST 自 2026-07-06 起 10%，沪深同断点），
    创业板/科创板 20%，北交所 30%，非 ST 主板 10%。

    断点：主板 ST 涨跌幅限制 2026-07-06 由 5% 放宽到 10%
    （沪深交易所 2026 年修订《交易规则》）。
    ``trade_date`` 为 ``YYYY-MM-DD``，不传时按最新规则（主板 ST 10%）。

    ``is_st`` 未知（历史覆盖不全）时按非 ST 处理；只会漏判历史 ST 股，
    不会把非 ST 误判成触板。
    """
    board = _engine_board_of(code)
    if board in ("star", "chinext"):
        return 0.20
    if board == "bj":
        return 0.30
    if not is_st:
        return 0.10
    return _engine_limit_band_pct(code, True, trade_date) / 100.0


def _limit_price(pre_close: float, rate: float, sign: int) -> float:
    """``pre_close × (1 ± rate)`` 全 Decimal 计算，避免 float 乘算误差。"""
    value = Decimal(str(pre_close)) * (Decimal(1) + sign * Decimal(str(rate)))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def round2(value: float) -> float:
    """交易所口径的四舍五入到分（Python 内置 round 是银行家舍入）。"""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_up_price(bar: Bar) -> float | None:
    if bar.pre_close is None or bar.pre_close <= 0:
        return None
    return _limit_price(bar.pre_close, limit_rate(bar.code, bar.is_st, bar.trade_date), 1)


def limit_down_price(bar: Bar) -> float | None:
    if bar.pre_close is None or bar.pre_close <= 0:
        return None
    return _limit_price(bar.pre_close, limit_rate(bar.code, bar.is_st, bar.trade_date), -1)


_TOL = 0.005  # 半分钱容差，吸收浮点误差


def sealed_up(bar: Bar) -> bool:
    lp = limit_up_price(bar)
    return lp is not None and bar.close is not None and bar.close >= lp - _TOL


def sealed_down(bar: Bar) -> bool:
    lp = limit_down_price(bar)
    return lp is not None and bar.close is not None and bar.close <= lp + _TOL


def touched_up(bar: Bar) -> bool:
    lp = limit_up_price(bar)
    return lp is not None and bar.high is not None and bar.high >= lp - _TOL


def touched_down(bar: Bar) -> bool:
    lp = limit_down_price(bar)
    return lp is not None and bar.low is not None and bar.low <= lp + _TOL


class Dataset:
    """区间日线 + 交易日历（一次性加载）。"""

    def __init__(self, bars: Iterable[Bar], calendar: Sequence[str]) -> None:
        # item 74 方案③：换代码映射到新代码并丢弃镜像行，使横截面统计不把同一只票
        # 双计。``300114.SZ`` 切换日前的行改记为 ``302132.SZ``，之后的行本就没有。
        self.bars = [
            _remap_bar(b) for b in bars if is_valid_row(b.code, b.trade_date)
        ]
        self.calendar = list(calendar)
        self._by_date: dict[str, list[Bar]] = {}
        self._by_code: dict[str, list[Bar]] = {}
        for b in self.bars:
            self._by_date.setdefault(b.trade_date, []).append(b)
            self._by_code.setdefault(b.code, []).append(b)
        for seq in self._by_code.values():
            seq.sort(key=lambda x: x.trade_date)
        for seq in self._by_date.values():
            seq.sort(key=lambda x: x.code)
        self._index = {
            (b.code, b.trade_date): i
            for seq in self._by_code.values()
            for i, b in enumerate(seq)
        }
        if not self.calendar:
            self.calendar = sorted(self._by_date)

    @classmethod
    def from_sqlite(
        cls,
        db_path: str | Path,
        start: str | None = None,
        end: str | None = None,
    ) -> "Dataset":
        path = Path(db_path)
        if not path.exists():
            raise DataUnavailable(f"行情库不存在: {path}")
        uri = f"file:{path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            has = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_daily'"
            ).fetchone()
            if has is None:
                raise DataUnavailable(f"{path} 缺少 stock_daily 表")
            sql = f"SELECT {_COLS} FROM stock_daily WHERE 1=1"
            args: list[object] = []
            if start:
                sql += " AND trade_date >= ?"
                args.append(start)
            if end:
                sql += " AND trade_date <= ?"
                args.append(end)
            sql += " ORDER BY trade_date, code"
            bars = [_bar(r) for r in conn.execute(sql, args)]
            cal_sql = "SELECT DISTINCT trade_date FROM stock_daily"
            cal_args: list[object] = []
            if start or end:
                cal_sql += " WHERE 1=1"
                if start:
                    cal_sql += " AND trade_date >= ?"
                    cal_args.append(start)
                if end:
                    cal_sql += " AND trade_date <= ?"
                    cal_args.append(end)
            cal_sql += " ORDER BY trade_date"
            calendar = [_norm_date(r[0]) for r in conn.execute(cal_sql, tuple(cal_args))]
        finally:
            conn.close()
        return cls(bars, calendar)

    def all_codes(self) -> list[str]:
        return sorted(self._by_code)

    def full_series(self, code: str) -> list[Bar]:
        return self._by_code.get(code, [])


class MarketContext:
    """某个 as-of 交易日的只读视图；越界访问直接抛 ``AsOfViolation``。"""

    def __init__(self, dataset: Dataset, as_of: str) -> None:
        self.dataset = dataset
        self.as_of = _norm_date(as_of)
        self._calendar = [d for d in dataset.calendar if d <= self.as_of]
        self._calendar_set = set(self._calendar)
        self._limit_counts: dict[str, tuple[int, int]] = {}

    # ------------------------------------------------------------ 日历
    @property
    def calendar(self) -> list[str]:
        return list(self._calendar)

    def is_trading_day(self, date: str) -> bool:
        return _norm_date(date) in self._calendar_set

    def trading_days_before(self, date: str, n: int) -> list[str]:
        d = _norm_date(date)
        self._check(d)
        prior = [x for x in self._calendar if x < d]
        return prior[-n:] if n > 0 else []

    # ------------------------------------------------------------ 访问闸
    def _check(self, date: str) -> None:
        if date > self.as_of:
            raise AsOfViolation(f"访问 {date} 越过 as_of {self.as_of}")

    # ------------------------------------------------------------ 日线
    def bars(self, date: str) -> list[Bar]:
        d = _norm_date(date)
        self._check(d)
        return [b for b in self.dataset._by_date.get(d, ())]

    def series(self, code: str, end: str | None = None) -> list[Bar]:
        """某股截至 end（默认 as_of）的日线，升序。"""
        e = _norm_date(end) if end else self.as_of
        self._check(e)
        return [b for b in self.dataset._by_code.get(code, ()) if b.trade_date <= e]

    def bar(self, code: str, date: str) -> Bar | None:
        d = _norm_date(date)
        self._check(d)
        seq = self.dataset._by_code.get(code)
        if not seq:
            return None
        i = self.dataset._index.get((code, d))
        return seq[i] if i is not None else None

    def previous(self, code: str, date: str, n: int = 1) -> Bar | None:
        """``date`` 之前第 n 个交易日的该股日线（停牌则取更早的最近一根）。"""
        d = _norm_date(date)
        self._check(d)
        seq = self.dataset._by_code.get(code)
        if not seq:
            return None
        idx = bisect.bisect_left(self._code_dates(code), d)
        j = idx - n
        return seq[j] if 0 <= j < len(seq) else None

    def prior_bars(self, code: str, date: str, n: int) -> list[Bar]:
        """``date`` 之前 n 根（不含当日），升序。"""
        d = _norm_date(date)
        self._check(d)
        seq = self.dataset._by_code.get(code, ())
        end = bisect.bisect_left(self._code_dates(code), d)
        start = max(0, end - n)
        return list(seq[start:end])

    def recent(self, code: str, date: str, n: int) -> list[Bar]:
        """含 ``date`` 当日在内、截至该日最近 n 根日线，升序（回放热路径）。"""
        d = _norm_date(date)
        self._check(d)
        seq = self.dataset._by_code.get(code, ())
        end = bisect.bisect_right(self._code_dates(code), d)
        start = max(0, end - n)
        return list(seq[start:end])

    def _code_dates(self, code: str) -> list[str]:
        cache = self.dataset.__dict__.setdefault("_date_cache", {})
        dates = cache.get(code)
        if dates is None:
            dates = [b.trade_date for b in self.dataset._by_code.get(code, ())]
            cache[code] = dates
        return dates

    def market_limit_counts(self, date: str) -> tuple[int, int]:
        """当日按价格规则复算的涨停/跌停家数（封板，非触板）。"""
        d = _norm_date(date)
        self._check(d)
        if d not in self._limit_counts:
            up = down = 0
            for b in self.dataset._by_date.get(d, ()):
                if sealed_up(b):
                    up += 1
                elif sealed_down(b):
                    down += 1
            self._limit_counts[d] = (up, down)
        return self._limit_counts[d]

    def market_mean_pct(self, date: str) -> float | None:
        d = _norm_date(date)
        self._check(d)
        vals = [b.pct_chg for b in self.dataset._by_date.get(d, ()) if b.pct_chg is not None]
        return sum(vals) / len(vals) if vals else None
