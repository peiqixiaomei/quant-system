"""Data access layer for factor research.

Contract notes (v0.3, verified against the 2026-12-05 snapshot):

* ``stock_daily.open/high/low/close`` are already forward-adjusted. For
  ``600000.SH`` the ratio ``close[t] / close[t-1] - 1`` matches
  ``pct_chg / 100`` to better than 1e-6, ``adj_factor`` is 1.0 on the latest
  date and below 1 historically.  Therefore ``adj_close = close``; multiplying
  by ``adj_factor`` again would be wrong.  ``raw_close = close / adj_factor``.
* ``amount / volume`` is a raw-price VWAP, so it is a liquidity proxy only.
* Suspended days are absent rows, not zero-volume rows.
* ``is_st`` is daily history from Baostock; NULL means unknown (the column was
  added in v0.3 and 187 codes are entirely NULL).

Every access path is bounded by ``MarketData.as_of``.  A request for a later
date raises :class:`LookaheadError` instead of silently truncating.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from data.security_map import (
    PRICE_FIELDS,
    alias_codes,
    canonical_symbol,
    remap_rows,
    rescale_factors,
    valid_row_sql,
)

FIELDS = (
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "turnover",
    "adj_factor",
    "is_limit_up",
    "is_limit_down",
    "is_st",
)


class LookaheadError(ValueError):
    """Raised when data later than the allowed as-of date is requested."""


@dataclass(frozen=True)
class SnapshotInfo:
    """Provenance for one immutable SQLite snapshot.

    ``rows`` / ``codes`` are **library-level** counts: raw ``stock_daily`` rows and
    distinct raw codes, including the pre-change alias (``300114.SZ``) that item 74
    maps onto ``302132.SZ`` downstream. They describe the bytes on disk.

    ``rows_canonical`` / ``codes_canonical`` are the same counts after the security
    map (item 74 方案③): mirror rows dropped and alias codes folded into the new
    code. They are what ``MarketData`` / ``DataStore.version()`` see, so any
    user-facing coverage number must use these to stay comparable with the engine.
    """

    path: str
    rows: int
    codes: int
    start: str
    end: str
    mtime: str
    sha256: str
    size_bytes: int
    rows_canonical: int | None = None
    codes_canonical: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "rows": self.rows,
            "codes": self.codes,
            "rows_canonical": self.rows_canonical,
            "codes_canonical": self.codes_canonical,
            "start": self.start,
            "end": self.end,
            "mtime": self.mtime,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


def _sha256(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot_info(path: str | os.PathLike[str]) -> SnapshotInfo:
    """Read row/date/code counts and checksum from a snapshot (read-only).

    ``sha256`` hashes the bytes of the main database file only.  It is a
    content fingerprint **only for a single-file snapshot with no WAL**: on a
    database that is still being written, pending ``-wal`` pages are not part
    of the main file, so the hash does not cover the visible content.  Files
    produced by :func:`export_snapshot` satisfy that precondition.
    """
    p = Path(path)
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        rows, codes, start, end = _counts(con)
        rows_canonical, codes_canonical = _canonical_counts(con)
    finally:
        con.close()
    stat = p.stat()
    return SnapshotInfo(
        path=str(p),
        rows=int(rows),
        codes=int(codes),
        start=str(start),
        end=str(end),
        mtime=datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        sha256=_sha256(p),
        size_bytes=stat.st_size,
        rows_canonical=int(rows_canonical),
        codes_canonical=int(codes_canonical),
    )


def _counts(con: sqlite3.Connection) -> tuple[int, int, str, str]:
    rows, codes, start, end = con.execute(
        "SELECT COUNT(*), COUNT(DISTINCT code), MIN(trade_date), MAX(trade_date) "
        "FROM stock_daily"
    ).fetchone()
    return int(rows), int(codes), str(start), str(end)


def _canonical_counts(con: sqlite3.Connection) -> tuple[int, int]:
    """Row/code counts after the security map (item 74 方案③).

    Same rule as :func:`engine.data.DataStore.from_rows`: drop the alias mirror
    rows via :func:`data.security_map.valid_row_sql`, then fold alias codes onto
    the new code.  ``GROUP BY code`` keeps this cheap (one row per raw code) and
    never materializes the full 7M-row table in Python.
    """
    where, params = valid_row_sql()
    per_code = con.execute(
        f"SELECT code, COUNT(*) FROM stock_daily WHERE {where} GROUP BY code",
        params,
    ).fetchall()
    canonical: dict[str, int] = {}
    for code, count in per_code:
        mapped = canonical_symbol(str(code))
        canonical[mapped] = canonical.get(mapped, 0) + int(count)
    return sum(canonical.values()), len(canonical)


def _duplicate_keys(con: sqlite3.Connection) -> int:
    (count,) = con.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT code, trade_date FROM stock_daily "
        "GROUP BY 1, 2 HAVING COUNT(*) > 1)"
    ).fetchone()
    return int(count)


def _verify_snapshot(
    dst: Path,
    before: int,
    after: int,
    src: str | Path | None = None,
) -> None:
    """Assert that ``dst`` is one consistent snapshot taken during a copy.

    The source may be written while ``VACUUM INTO`` runs, so the export is not
    expected to match the pre-copy count exactly.  It must instead satisfy:

    * ``before <= dst.rows <= after`` (it contains a point-in-time state);
    * ``(code, trade_date)`` has no duplicate rows (no torn write);
    * when ``src`` is given, the snapshot is a *subset* of the post-copy
      source: ``dst.codes <= src.codes``, ``dst.start >= src.start`` and
      ``dst.end <= src.end``.  Backfill adds whole stocks, so a snapshot taken
      mid-copy legitimately lacks the codes and dates written after its point
      in time; only data the source no longer has is an error.

    Raises :class:`ValueError` with the observed counts otherwise.
    """
    info = snapshot_info(dst)
    rows, codes, start, end = info.rows, info.codes, info.start, info.end
    con = sqlite3.connect(f"file:{dst.as_posix()}?mode=ro", uri=True)
    try:
        duplicates = _duplicate_keys(con)
    finally:
        con.close()
    problems: list[str] = []
    if not before <= rows <= after:
        problems.append(f"rows {rows} outside [{before}, {after}]")
    if duplicates:
        problems.append(f"{duplicates} duplicate (code, trade_date) keys")
    if src is not None:
        src_con = sqlite3.connect(f"file:{Path(src).as_posix()}?mode=ro", uri=True)
        try:
            _, src_codes, src_start, src_end = _counts(src_con)
        finally:
            src_con.close()
        if codes > src_codes:
            problems.append(f"codes {codes} > source {src_codes}")
        if start < src_start:
            problems.append(f"start {start} earlier than source {src_start}")
        if end > src_end:
            problems.append(f"end {end} later than source {src_end}")
    if problems:
        raise ValueError(
            "snapshot self-check failed: "
            f"before={before}, dst.rows={rows}, after={after}, "
            f"duplicate_keys={duplicates}; " + "; ".join(problems)
        )


def export_snapshot(src: str | Path, dst: str | Path) -> SnapshotInfo:
    """Copy a live SQLite database into an immutable single-file snapshot.

    ``src`` is opened read-only and copied with ``VACUUM INTO``, so no write
    lock is taken and uncheckpointed WAL pages are folded into ``dst``.  The
    destination must not exist; it is never overwritten.  Because the source
    may keep accepting writes during the copy, the exported row count is only
    required to fall between counts taken immediately before and after the
    copy; see :func:`_verify_snapshot`.  A failed check deletes ``dst``.
    """
    source = Path(src)
    target = Path(dst)
    if not source.is_file():
        raise FileNotFoundError(f"source database not found: {source}")
    if target.exists():
        raise FileExistsError(f"destination snapshot already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    try:
        before = _counts(con)[0]
        con.execute("VACUUM INTO ?", (str(target),))
    finally:
        con.close()

    try:
        after_con = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
        try:
            after = _counts(after_con)[0]
        finally:
            after_con.close()
        _verify_snapshot(target, before, after, source)
        info = snapshot_info(target)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return info


def _coerce_frame(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"code", "trade_date"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"stock_daily frame missing columns: {sorted(missing)}")
    out = frame.copy()
    # item 74 方案③：换代码的下游映射去重。300114.SZ -> 302132.SZ，切换日之前
    # 302132 的镜像行丢弃、切换日之后 300114 的行丢弃，合成一条连续序列。
    raw_codes = out["code"].tolist()
    raw_dates = out["trade_date"].tolist()
    codes, keep = remap_rows(raw_codes, raw_dates)
    out["code"] = codes
    out = out.loc[pd.Series(keep, index=out.index)]
    # 拼接必须复权对齐：旧段价格与 adj_factor 同乘 k，否则切换日凭空跳空。
    scale = [k for k, ok in zip(rescale_factors(raw_codes, raw_dates), keep) if ok]
    if any(k != 1.0 for k in scale):
        for col in (*PRICE_FIELDS, "adj_factor"):
            if col in out.columns:
                out[col] = pd.to_numeric(out[col], errors="coerce") * scale
    out["trade_date"] = pd.to_datetime(out["trade_date"])
    for col in FIELDS:
        if col not in out.columns:
            out[col] = np.nan
    for col in FIELDS:
        if col == "is_st":
            out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
        else:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.sort_values(["trade_date", "code"]).reset_index(drop=True)
    return out


class MarketData:
    """A date-bounded view of the canonical daily panel.

    ``frame`` is long-form and is never mutated.  Wide panels are cached and
    all of them are sliced from the bounded frame, so no caller can reach a
    row later than ``as_of`` through this object.
    """

    def __init__(
        self,
        frame: pd.DataFrame,
        *,
        as_of: str | date | pd.Timestamp | None = None,
        info: SnapshotInfo | None = None,
    ) -> None:
        clean = _coerce_frame(frame)
        bound = pd.Timestamp(as_of) if as_of is not None else clean["trade_date"].max()
        if pd.isna(bound):
            raise ValueError("cannot build MarketData from an empty frame without as_of")
        late = clean["trade_date"] > bound
        if late.any():
            first_late = clean.loc[late, "trade_date"].min()
            raise LookaheadError(
                f"frame contains rows after as_of={bound.date()}; first late row is "
                f"{first_late.date()}. Slice the data before constructing MarketData."
            )
        self._frame = clean
        self._as_of = pd.Timestamp(bound).normalize()
        self.info = info
        self._wide: dict[str, pd.DataFrame] = {}
        self._dates = pd.DatetimeIndex(sorted(clean["trade_date"].unique()))
        self._codes = pd.Index(sorted(clean["code"].unique()))

    @classmethod
    def from_sqlite(
        cls,
        path: str | os.PathLike[str],
        *,
        as_of: str | date | pd.Timestamp | None = None,
        codes: Iterable[str] | None = None,
        info: SnapshotInfo | None = None,
    ) -> "MarketData":
        """Load a read-only SQLite snapshot, optionally truncated at ``as_of``."""
        p = Path(path)
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        sql = f"SELECT code, trade_date, {', '.join(FIELDS)} FROM stock_daily"
        clauses: list[str] = []
        params: list[object] = []
        if as_of is not None:
            clauses.append("date(trade_date) <= ?")
            params.append(pd.Timestamp(as_of).strftime("%Y-%m-%d"))
        if codes is not None:
            # 请求新代码时一并取旧代码的行，映射后才能拼出切换日之前的完整历史。
            code_list = sorted({c for code in codes for c in alias_codes(code)})
            clauses.append(f"code IN ({', '.join('?' for _ in code_list)})")
            params.extend(code_list)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        try:
            frame = pd.read_sql_query(sql, con, params=params)
        finally:
            con.close()
        return cls(frame, as_of=as_of, info=info)

    @property
    def as_of(self) -> pd.Timestamp:
        return self._as_of

    @property
    def dates(self) -> pd.DatetimeIndex:
        return self._dates

    @property
    def codes(self) -> pd.Index:
        return self._codes

    @property
    def frame(self) -> pd.DataFrame:
        """Long-form visible rows (defensive copy of the index, not values)."""
        return self._frame

    def at(self, as_of: str | date | pd.Timestamp) -> "MarketData":
        """Return a narrower view; later as-of dates are rejected."""
        ts = pd.Timestamp(as_of).normalize()
        if ts > self._as_of:
            raise LookaheadError(
                f"requested as_of={ts.date()} exceeds visible bound={self._as_of.date()}"
            )
        sliced = self._frame[self._frame["trade_date"] <= ts]
        return MarketData(sliced, as_of=ts, info=self.info)

    def wide(self, field: str) -> pd.DataFrame:
        """Return a dates x codes panel for one field, bounded by ``as_of``."""
        if field not in FIELDS:
            raise KeyError(f"unknown stock_daily field: {field}")
        if field not in self._wide:
            panel = self._frame.pivot(index="trade_date", columns="code", values=field)
            panel = panel.reindex(index=self._dates, columns=self._codes)
            panel = panel.sort_index().sort_index(axis=1)
            if len(panel.index) and panel.index.max() > self._as_of:
                raise LookaheadError("wide panel escaped its as_of bound")
            self._wide[field] = panel
        return self._wide[field]

    def window(
        self,
        codes: Iterable[str] | None,
        start: str | date | pd.Timestamp,
        end: str | date | pd.Timestamp,
    ) -> pd.DataFrame:
        """Explicit long-form window access with a hard upper-bound assertion."""
        lo = pd.Timestamp(start).normalize()
        hi = pd.Timestamp(end).normalize()
        if hi > self._as_of:
            raise LookaheadError(
                f"window end={hi.date()} exceeds visible bound={self._as_of.date()}"
            )
        if lo > hi:
            raise ValueError(f"window start={lo.date()} is after end={hi.date()}")
        mask = self._frame["trade_date"].between(lo, hi)
        if codes is not None:
            mask &= self._frame["code"].isin(list(codes))
        out = self._frame.loc[mask]
        if len(out) and out["trade_date"].max() > self._as_of:
            raise LookaheadError("window escaped its as_of bound")
        return out

    def daily_returns(self) -> pd.DataFrame:
        """Adjusted close-to-close returns; missing rows stay missing."""
        return self.wide("close").pct_change(fill_method=None)

    def float_shares(self) -> pd.DataFrame:
        """Derived free-float share count: ``volume / (turnover / 100)``.

        ``turnover`` is in percent, so this is shares, not lots.  It is a
        derived quantity with jumps around issuance/unlock events, not a
        canonical contract field.
        """
        turnover = self.wide("turnover")
        return self.wide("volume") / (turnover / 100.0)

    def float_market_cap(self) -> pd.DataFrame:
        """Derived float market cap: ``float_shares * raw_close``.

        ``raw_close = close / adj_factor`` because ``close`` is forward
        adjusted.  Values are in yuan.  No market-cap field exists in the
        contract; this is a noisy derivation used only for size control.
        """
        raw_close = self.wide("close") / self.wide("adj_factor")
        return self.float_shares() * raw_close

    def forward_return(self, horizon: int) -> pd.DataFrame:
        """``adj_open[t+1+h] / adj_open[t+1] - 1`` on the global calendar.

        A stock must have an open on both the next global trading date and the
        date ``h`` sessions later; otherwise the label is NaN (suspension
        samples are dropped rather than bridged).
        """
        if horizon < 1:
            raise ValueError("horizon must be positive")
        opens = self.wide("open")
        buy = opens.shift(-1)
        sell = opens.shift(-(1 + horizon))
        return sell / buy - 1.0

    def eligible_universe(
        self,
        *,
        min_listed: int = 60,
        include_st: bool = False,
        require_known_st: bool = True,
    ) -> pd.DataFrame:
        """Boolean eligibility mask on the global dates x codes grid.

        Rules: at least ``min_listed`` observed trading rows since the stock's
        first row in this database (a left-censored, survivorship-biased
        proxy), positive volume, positive adjusted close, and non-ST unless
        ``include_st`` is set.  With ``require_known_st`` a NULL ``is_st`` is
        excluded rather than assumed to be zero.
        """
        close = self.wide("close")
        volume = self.wide("volume")
        is_st = self.wide("is_st")
        positions = np.arange(len(close))
        first_seen = close.apply(lambda col: col.first_valid_index())
        first_pos = close.index.get_indexer(pd.DatetimeIndex(first_seen))
        listed = pd.DataFrame(
            positions[:, None] - first_pos[None, :] + 1,
            index=close.index,
            columns=close.columns,
        )
        ok = (listed >= min_listed) & (volume > 0) & (close > 0)
        if require_known_st:
            ok &= is_st.notna()
        if not include_st:
            ok &= is_st == 0
        return ok.fillna(False)

    def snapshot_summary(self) -> dict[str, object]:
        return {
            "as_of": self._as_of.strftime("%Y-%m-%d"),
            "rows": int(len(self._frame)),
            "codes": int(len(self._codes)),
            "dates": int(len(self._dates)),
            "start": self._dates.min().strftime("%Y-%m-%d"),
            "end": self._dates.max().strftime("%Y-%m-%d"),
        }


def load_snapshot(
    path: str | os.PathLike[str],
    *,
    as_of: str | date | pd.Timestamp | None = None,
) -> tuple[MarketData, SnapshotInfo]:
    """Convenience loader returning both the bounded panel and provenance."""
    info = snapshot_info(path)
    market = MarketData.from_sqlite(path, as_of=as_of, info=info)
    return market, info
