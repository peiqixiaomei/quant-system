"""Limit-up-pool event study: ladder base rates, break rate regime, H1 test.

Three independent deliverables, all from the read-only canonical database:

* ``ladder_base_rates``: next-day promotion rate by ``board_count`` (descriptive).
* ``break_rate``: ``break / (up + break)`` by year, month and rolling window
  (descriptive; the point is the regime shift, not a signal).
* ``h1_test``: one pre-registered hypothesis, evaluated once on the test window.

Data facts that shape the code:

* ``board_count`` is only populated for ``limit_type='up'``; ``break``/``down``
  rows carry NULL.  That is semantics, not missing data.
* The pool has calendar holes (2023 H2 and a few 2026 days).  Every per-day
  series is aligned to the ``stock_daily`` trading calendar and left as NaN on
  missing days; nothing is forward-filled.
* ``stock_daily`` currently covers a subset of the pool's codes (backfill is
  alphabetical), so any return-based test is necessarily a biased subset.  The
  subset's composition is measured and reported rather than assumed away.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from data.security_map import PRICE_FIELDS, remap_rows, rescale_factors
from engine.limits import limit_band_pct
from engine.stats import mean_significance

H1_BOARD_MIN = 3
H1_HOLD_DAYS = 5
H1_TRAIN_START = "2023-05-17"
H1_TRAIN_END = "2024-12-31"
H1_TEST_START = "2025-01-01"
H1_TEST_END = "2026-12-04"
MONO_THRESHOLD = 0.4


@dataclass(frozen=True)
class PoolData:
    """Pool rows plus the trading calendar they must be aligned to."""

    pool: pd.DataFrame
    calendar: pd.DatetimeIndex

    @property
    def up(self) -> pd.DataFrame:
        return self.pool[self.pool["limit_type"] == "up"]

    @property
    def usable_start(self) -> pd.Timestamp:
        """First day with at least one ``up`` row.

        ``break`` rows exist from 2023-05-17 but ``up`` only starts 2023-07-10.
        Before that date the two halves of ``break / (up + break)`` are not
        measured on the same population, so every ratio is computed from this
        date onward.  The rows themselves are kept: they are real, they are just
        not comparable.
        """
        return self.up["trade_date"].min()

    @property
    def pool_dates(self) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(sorted(self.pool["trade_date"].unique()))

    @property
    def missing_dates(self) -> pd.DatetimeIndex:
        """Calendar days inside the pool's span with no pool rows at all."""
        lo, hi = self.pool_dates.min(), self.pool_dates.max()
        inside = self.calendar[(self.calendar >= lo) & (self.calendar <= hi)]
        return inside.difference(self.pool_dates)


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def load_pool(path: str | Path) -> PoolData:
    """Load the pool and the trading calendar from the canonical database."""
    con = connect_readonly(path)
    try:
        pool = pd.read_sql_query(
            "SELECT code, trade_date, limit_type, board_count, first_time, last_time "
            "FROM limit_up_pool",
            con,
        )
        calendar = pd.read_sql_query(
            "SELECT DISTINCT trade_date FROM stock_daily ORDER BY trade_date", con
        )
    finally:
        con.close()
    pool["trade_date"] = pd.to_datetime(pool["trade_date"])
    cal = pd.DatetimeIndex(pd.to_datetime(calendar["trade_date"]))
    return PoolData(pool=pool, calendar=cal)


def ladder_base_rates(data: PoolData, *, by_year: bool = False) -> pd.DataFrame:
    """Promotion rate by ``board_count``.

    A board of ``k`` promotes when the same code is ``up`` on the *next trading
    day* (from the ``stock_daily`` calendar, not from the pool's own dates) with
    ``board_count == k + 1``.  Rows on the last calendar day are dropped: their
    outcome is unobservable.

    Rows whose next trading day is a known pool hole are **also dropped**: the
    stock may well have been limit-up that day, the record is simply absent, so
    counting it as "not promoted" would bias the rate downward.  The number of
    such rows is returned in ``unobservable``.
    """
    up = data.up.copy()
    positions = {d: i for i, d in enumerate(data.calendar)}
    board_of = {(r.code, r.trade_date): r.board_count for r in up.itertuples()}
    holes = set(data.missing_dates)

    records: list[tuple[int, int, bool]] = []
    unobservable = 0
    no_slot = 0
    for row in up.itertuples():
        i = positions.get(row.trade_date)
        if i is None or i + 1 >= len(data.calendar):
            no_slot += 1
            continue
        next_day = data.calendar[i + 1]
        if next_day in holes:
            unobservable += 1
            continue
        promoted = board_of.get((row.code, next_day)) == row.board_count + 1
        records.append((row.trade_date.year, row.board_count, promoted))

    frame = pd.DataFrame(records, columns=["year", "board", "promoted"])
    if by_year:
        grouped = frame.groupby(["board", "year"])["promoted"]
    else:
        grouped = frame.groupby("board")["promoted"]
    out = grouped.agg(promoted="sum", n="count").reset_index()
    out["rate"] = out["promoted"] / out["n"]
    out = out.sort_values(["board"] + (["year"] if by_year else [])).reset_index(drop=True)
    out.attrs["unobservable"] = unobservable
    out.attrs["no_slot"] = no_slot
    out.attrs["up_rows"] = int(len(up))
    return out


def break_rate(
    data: PoolData, *, by: str = "year", exclude: Iterable[str] = ()
) -> pd.DataFrame:
    """``break / (up + break)`` per calendar period.

    ``down`` rows are excluded from both numerator and denominator: a limit-down
    is not a failed limit-up.  Missing days contribute nothing; this is a ratio
    of counts, not a daily mean, so holes do not bias it (they do bias any
    per-day average).

    Counting starts at :attr:`PoolData.usable_start`.  Before that date only
    ``break`` rows were captured, so including them would inflate the ratio with
    a population that was never measured on the ``up`` side.
    """
    pool = data.pool[data.pool["trade_date"] >= data.usable_start]
    drop = pd.DatetimeIndex(pd.to_datetime(list(exclude)))
    if len(drop):
        pool = pool[~pool["trade_date"].isin(drop)]
    counts = (
        pool.pivot_table(
            index="trade_date", columns="limit_type", values="code", aggfunc="count"
        )
        .fillna(0)
        .astype(int)
    )
    counts = counts.reindex(data.calendar).fillna(0).astype(int)
    counts.index.name = "trade_date"
    for col in ("up", "break"):
        if col not in counts:
            counts[col] = 0
    counts["break_rate"] = counts["break"] / (counts["up"] + counts["break"])

    if by == "day":
        return counts[["up", "break", "break_rate"]]
    freq = {"year": "YE", "month": "ME"}[by]
    grouped = counts[["up", "break"]].resample(freq).sum()
    grouped["break_rate"] = grouped["break"] / (grouped["up"] + grouped["break"])
    grouped["label"] = grouped.index.strftime("%Y" if by == "year" else "%Y-%m")
    # Periods before the pool starts are structurally empty, not 0% broken.
    grouped = grouped[(grouped["up"] + grouped["break"]) > 0]
    return grouped.reset_index()


def rolling_break_rate(data: PoolData, window: int = 20) -> pd.Series:
    """Trailing ``window``-day break rate, NaN until enough observations.

    The window counts *observations*, not calendar days, and days with no pool
    rows stay NaN so a hole is visible rather than silently averaged over.
    """
    daily = break_rate(data, by="day")
    rate = daily["break_rate"].where(daily["up"] + daily["break"] > 0)
    return rate.rolling(window, min_periods=window).mean()


OUTCOMES = ("promoted", "broke", "limit_down", "absent")


def next_day_outcomes(data: PoolData, *, by_year: bool = False) -> pd.DataFrame:
    """What happened on the next trading day, split four ways.

    ``board_count`` is only populated on ``up`` rows, so a ``break`` row cannot
    say how high the stock had climbed.  The question is therefore asked from
    the other side: take every ``up`` row with board ``k``, look at the *next*
    trading day, and classify what is there for the same code.

    * ``promoted``   -- ``up`` again with ``board_count == k + 1``.
    * ``broke``      -- ``break`` (touched the limit, did not close there).
    * ``limit_down`` -- ``down``.
    * ``absent``     -- no pool row at all.

    ``absent`` is the residual and it is **not** a synonym for "flat": it covers
    both "traded normally without touching either limit" and "did not trade"
    (suspension, delisting).  The pool alone cannot separate those two, so the
    report must not present ``absent`` as a return or as a failure.

    Rows whose next trading day is a pool hole are dropped: the outcome is
    unobservable there, and counting it as ``absent`` would bias the split.
    """
    up = data.up
    kind = {(r.code, r.trade_date): r.limit_type for r in data.pool.itertuples()}
    board_of = {(r.code, r.trade_date): r.board_count for r in up.itertuples()}
    holes = set(data.missing_dates)
    positions = {d: i for i, d in enumerate(data.calendar)}

    records: list[tuple[int, int, str]] = []
    for row in up.itertuples():
        i = positions.get(row.trade_date)
        if i is None or i + 1 >= len(data.calendar):
            continue
        next_day = data.calendar[i + 1]
        if next_day in holes:
            continue
        key = (row.code, next_day)
        if board_of.get(key) == row.board_count + 1:
            outcome = "promoted"
        elif kind.get(key) == "break":
            outcome = "broke"
        elif kind.get(key) == "down":
            outcome = "limit_down"
        else:
            outcome = "absent"
        records.append((int(row.board_count), row.trade_date.year, outcome))

    frame = pd.DataFrame(records, columns=["board", "year", "outcome"])
    key = ["board", "year"] if by_year else ["board"]
    out = (
        frame.groupby(key + ["outcome"]).size().unstack(fill_value=0).reset_index()
    )
    for col in OUTCOMES:
        if col not in out:
            out[col] = 0
    out = out[key + list(OUTCOMES)]
    out["n"] = out[list(OUTCOMES)].sum(axis=1)
    for col in OUTCOMES:
        out[f"{col}_share"] = out[col] / out["n"]
    return out.sort_values(key).reset_index(drop=True)


def cusum_breakpoint(values: Iterable[float]) -> dict[str, Any]:
    """Locate a single mean shift by maximising the two-segment t statistic.

    Deliberately simple and stated as such in the report: no PELT, no Bayesian
    prior.  Returns the split index, both segment means and the t statistic.
    """
    xs = np.asarray([v for v in values if np.isfinite(v)], dtype=float)
    n = len(xs)
    if n < 20:
        return {"index": None, "n": n, "t": float("nan"), "reason": "too few points"}
    best: tuple[float, int] = (-np.inf, -1)
    for split in range(10, n - 10):
        left, right = xs[:split], xs[split:]
        var = left.var(ddof=1) / len(left) + right.var(ddof=1) / len(right)
        if var <= 0:
            continue
        t = abs(right.mean() - left.mean()) / np.sqrt(var)
        if t > best[0]:
            best = (float(t), split)
    t, split = best
    return {
        "index": split,
        "n": n,
        "t": t,
        "left_mean": float(xs[:split].mean()),
        "right_mean": float(xs[split:].mean()),
        "reason": "max |two-segment t| over interior splits",
    }


@dataclass(frozen=True)
class H1Config:
    """Everything about H1 that must be fixed before the test window is read."""

    board_min: int = H1_BOARD_MIN
    hold_days: int = H1_HOLD_DAYS
    train_start: str = H1_TRAIN_START
    train_end: str = H1_TRAIN_END
    test_start: str = H1_TEST_START
    test_end: str = H1_TEST_END
    slippage_bps: float = 5.0

    def as_dict(self) -> dict[str, object]:
        return {
            "board_min": self.board_min,
            "hold_days": self.hold_days,
            "entry": "T+1 open, buy only if the open is not at the limit-up price",
            "exit": f"T+{self.hold_days + 1} open",
            "train": [self.train_start, self.train_end],
            "test": [self.test_start, self.test_end],
            "slippage_bps": self.slippage_bps,
            "cost_model": "engine.matcher.FeeModel (commission 2.5bps min 5, "
            "stamp 10bps sell, transfer 0.1bps both sides)",
        }


def _limit_up_price(
    pre_close: float, code: str, trade_date: pd.Timestamp, is_st: bool
) -> float:
    """Limit-up price for ``code`` on ``trade_date``.

    The band comes from :mod:`engine.limits` so the study and the backtest
    cannot drift apart on the main-board ST widening (SH and SZ share the
    same 2026-07-06 break date).  ``limit_band_pct`` is
    given the trade date explicitly: without it the engine answers "what is
    the band now", which would apply the widened band to pre-July history.

    The multiplication stays in :class:`Decimal` rather than calling the
    engine's ``limit_prices``: that helper rounds a float product, and 4 of the
    3,998 low-price cases still land one tick low (``1.90 * 1.05`` rounds to
    1.99 instead of 2.00).  Fixing it belongs in ``engine/limits.py``; until
    then this study must not inherit the error, because a limit price one tick
    low turns a real limit-up into a "fillable" entry.
    """
    # ``engine.limits`` compares the result against ``ST_REFORM_DATE``, a plain
    # ``datetime.date``.  A ``Timestamp`` passes its ``isinstance(date)`` check
    # and is returned unchanged, so the comparison becomes
    # ``Timestamp < date`` -- which pandas refuses with a TypeError.  Passing a
    # plain date here keeps the comparison in one type.  The fix belongs in
    # ``engine/limits.py`` (``_as_date`` should return ``.date()``); this is
    # call-site normalisation, not a limitation of the engine's signature.
    band = limit_band_pct(code, is_st, pd.Timestamp(trade_date).date())
    price = Decimal(str(pre_close)) * (1 + Decimal(str(band)) / 100)
    return float(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def load_returns(path: str | Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Open-price wide panel and the ST/limit-up inputs for entry screening.

    item 74 方案③：换代码的下游映射去重 + 拼接复权对齐。``300114.SZ`` 切换日
    之前的行改记为 ``302132.SZ`` 并按 ``k`` 重标 ``open/pre_close``（库里有
    ``close`` 时一并取出并对账），切换日之前 302132 的镜像行丢弃；否则同一只票
    既双计、又在拼接日造出虚假跳空。
    """
    con = connect_readonly(path)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(stock_daily)")}
        select = "code, trade_date, open, pre_close, is_st"
        if "close" in cols:
            select = "code, trade_date, open, pre_close, close, is_st"
        frame = pd.read_sql_query(
            f"SELECT {select} FROM stock_daily WHERE open > 0",
            con,
        )
    finally:
        con.close()
    raw_codes = frame["code"].tolist()
    raw_dates = frame["trade_date"].tolist()
    codes, keep = remap_rows(raw_codes, raw_dates)
    frame["code"] = codes
    frame = frame.loc[pd.Series(keep, index=frame.index)].copy()
    scale = [k for k, ok in zip(rescale_factors(raw_codes, raw_dates), keep) if ok]
    if any(k != 1.0 for k in scale):
        for col in PRICE_FIELDS:
            if col in frame.columns:
                frame[col] = frame[col] * scale
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    wide = frame.pivot(index="trade_date", columns="code", values="open").sort_index()
    frame = frame.set_index(["code", "trade_date"]).sort_index()
    return wide, frame


def build_h1_sample(
    data: PoolData,
    wide_open: pd.DataFrame,
    daily: pd.DataFrame,
    cfg: H1Config,
    *,
    start: str,
    end: str,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """One row per entry that the matcher would actually fill.

    The filters are applied in the order a real order would meet them:
    the stock must have an open on T+1 (not suspended) and on T+1+h (can exit),
    the open must not be at the limit-up price (the matcher rejects those buys),
    and the same-day benchmark must exist.

    ``attrition`` records how many candidates each filter removed so the report
    can show the loss is not silently absorbed.
    """
    calendar = data.calendar
    positions = {d: i for i, d in enumerate(calendar)}
    bench = wide_open.shift(-cfg.hold_days) / wide_open.shift(-1) - 1
    bench_mean = bench.mean(axis=1)
    pool = data.up[data.up["board_count"] >= cfg.board_min]
    pool = pool[
        (pool["trade_date"] >= pd.Timestamp(start))
        & (pool["trade_date"] <= pd.Timestamp(end))
    ]

    counts = {
        "pool_candidates": int(len(pool)),
        "dropped_no_calendar_slot": 0,
        "dropped_no_entry_bar": 0,
        "dropped_no_exit_bar": 0,
        "dropped_limit_up_open": 0,
        "dropped_no_benchmark": 0,
        "entered": 0,
    }
    rows: list[dict[str, Any]] = []
    for row in pool.itertuples():
        i = positions.get(row.trade_date)
        if i is None or i + cfg.hold_days + 1 >= len(calendar):
            counts["dropped_no_calendar_slot"] += 1
            continue
        entry_day = calendar[i + 1]
        exit_day = calendar[i + 1 + cfg.hold_days]
        try:
            entry = daily.loc[(row.code, entry_day)]
        except KeyError:
            counts["dropped_no_entry_bar"] += 1
            continue
        try:
            exit_bar = daily.loc[(row.code, exit_day)]
        except KeyError:
            counts["dropped_no_exit_bar"] += 1
            continue
        if not entry["open"] or not exit_bar["open"]:
            counts["dropped_no_entry_bar"] += 1
            continue
        limit_up = _limit_up_price(
            entry["pre_close"], row.code, entry_day, entry["is_st"] == 1
        )
        if entry["open"] >= limit_up - 0.005:
            counts["dropped_limit_up_open"] += 1
            continue
        benchmark = bench_mean.get(entry_day)
        if benchmark is None or not np.isfinite(benchmark):
            counts["dropped_no_benchmark"] += 1
            continue
        counts["entered"] += 1
        rows.append(
            {
                "code": row.code,
                "signal_date": row.trade_date,
                "entry_date": entry_day,
                "exit_date": exit_day,
                "board": int(row.board_count),
                "entry_open": float(entry["open"]),
                "exit_open": float(exit_bar["open"]),
                "gross_return": float(exit_bar["open"] / entry["open"] - 1),
                "benchmark": float(benchmark),
            }
        )
    return pd.DataFrame(rows), counts


def net_returns(sample: pd.DataFrame, fees: Any, slippage_bps: float) -> pd.Series:
    """Round-trip net return using the engine's fee model, in return space.

    Entry pays slippage on the buy and exit pays it on the sell; commission,
    stamp duty and transfer fee are taken from ``FeeModel`` so the study does
    not invent a second cost convention.
    """
    buy_px = sample["entry_open"] * (1 + slippage_bps / 1e4)
    sell_px = sample["exit_open"] * (1 - slippage_bps / 1e4)
    gross = sell_px / buy_px - 1
    buy_fee = buy_px.map(lambda px: fees.total("buy", px * 100.0) / (px * 100.0))
    sell_fee = sell_px.map(lambda px: fees.total("sell", px * 100.0) / (px * 100.0))
    return gross - buy_fee.to_numpy() - sell_fee.to_numpy()


def h1_test(
    sample: pd.DataFrame, fees: Any, cfg: H1Config, *, label: str | None = None
) -> dict[str, Any]:
    """Evaluate H1 on the rows it is given; the caller picks the window.

    ``label`` overrides the conclusion vocabulary.  It exists because a window
    that has already been looked at cannot produce a ``tested_pass``: the
    caller passes ``"exploratory"`` and the numbers are kept, but they stop
    claiming to be evidence.
    """
    if sample.empty:
        return {
            # An empty window is never evidence, whatever the caller asked for.
            "status": "insufficient_sample",
            "n": 0,
            "reason": "no fillable entries in this window",
        }
    net = net_returns(sample, fees, cfg.slippage_bps)
    excess = net - sample["benchmark"].to_numpy()
    stats = mean_significance(excess.tolist())
    # The hypothesis has a direction: a significant *positive* excess would
    # contradict it just as much as a null result, so both conditions matter.
    passed = stats["p_value"] <= 0.05 and stats["mean"] < 0
    return {
        "status": label or ("tested_pass" if passed else "tested_fail"),
        "n": stats["n"],
        "mean_excess": stats["mean"],
        "t": stats["t"],
        "p_value": stats["p_value"],
        "ci_low": stats["ci_low"],
        "ci_high": stats["ci_high"],
        "mean_net": float(np.mean(net)),
        "mean_gross": float(sample["gross_return"].mean()),
        "mean_benchmark": float(sample["benchmark"].mean()),
        "win_rate": float((excess > 0).mean()),
        "hypothesis": "H1: board_count>=3, T+1 open buy, hold 5 days, "
        "excess over equal-weight market is negative",
        "direction_expected": "negative",
        "note": "tested_pass means the data are consistent with a negative "
        "excess at alpha=0.05; it does not mean the strategy is tradable",
    }
