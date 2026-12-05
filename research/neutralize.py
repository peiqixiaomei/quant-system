"""Optional neutralization helpers.

The canonical database has ``stock_industry`` but **no market-cap field**, so
true size neutralization is impossible.  We provide:

* ``industry_demean``: subtract the equal-weight industry mean each date.  The
  industry table is a *current* snapshot (contract gap G12), so this is a
  robustness check, not the primary specification.
* ``amount_proxy_residual``: cross-sectional regression on ``log(amount)``.
  ``amount`` is a raw-price turnover value, so this is only a liquidity proxy
  and must never be described as size neutralization.
* ``size_residual``: cross-sectional regression on ``log(float_market_cap)``.
  Float shares are derived as ``volume / (turnover / 100)`` and raw price as
  ``close / adj_factor``; the result is a derived, noisy size control, not a
  contract field.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd


def load_industry(path: str | Path) -> pd.Series:
    """Map code -> sector_code from the read-only snapshot."""
    con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        frame = pd.read_sql_query("SELECT code, sector_code FROM stock_industry", con)
    finally:
        con.close()
    return frame.set_index("code")["sector_code"]


def industry_demean(panel: pd.DataFrame, industry: pd.Series) -> pd.DataFrame:
    """Per-date, per-industry demean; unknown industries are left unchanged."""
    sectors = industry.reindex(panel.columns)
    known = sectors.notna()
    sub = panel.loc[:, known]
    labels = sectors[known].to_numpy()
    values = sub.to_numpy(dtype=float)
    out_values = np.full_like(values, np.nan)
    for label in pd.unique(labels):
        cols = np.flatnonzero(labels == label)
        block = values[:, cols]
        present = np.isfinite(block)
        counts = present.sum(axis=1, keepdims=True)
        totals = np.where(present, block, 0.0).sum(axis=1, keepdims=True)
        with np.errstate(invalid="ignore", divide="ignore"):
            means = np.where(counts > 0, totals / counts, np.nan)
        out_values[:, cols] = block - means
    out = panel.copy()
    out.loc[:, known] = out_values
    return out


def amount_proxy_residual(panel: pd.DataFrame, amount: pd.DataFrame) -> pd.DataFrame:
    """Residual of a per-date OLS on ``log(amount)`` (liquidity proxy only)."""
    return _log_residual(panel, amount)


def size_residual(panel: pd.DataFrame, float_mcap: pd.DataFrame) -> pd.DataFrame:
    """Residual of a per-date OLS on ``log(float_market_cap)`` (derived size)."""
    return _log_residual(panel, float_mcap)


def _log_residual(panel: pd.DataFrame, exposure: pd.DataFrame) -> pd.DataFrame:
    log_exposure = np.log(exposure.where(exposure > 0))
    y = panel.to_numpy(dtype=float)
    x = log_exposure.reindex(index=panel.index, columns=panel.columns).to_numpy(dtype=float)
    valid = np.isfinite(y) & np.isfinite(x)
    out = np.full_like(y, np.nan)
    n = valid.sum(axis=1)
    # Batched OLS: beta = Cov(x, y) / Var(x), intercept = mean(y) - beta * mean(x).
    counts = np.maximum(n, 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean_x = np.where(valid, x, 0.0).sum(axis=1) / counts
        mean_y = np.where(valid, y, 0.0).sum(axis=1) / counts
        dx = np.where(valid, x - mean_x[:, None], 0.0)
        dy = np.where(valid, y - mean_y[:, None], 0.0)
        var_x = (dx * dx).sum(axis=1) / counts
        cov = (dx * dy).sum(axis=1) / counts
        beta = np.where(var_x > 0, cov / var_x, np.nan)
        fitted = mean_y[:, None] + beta[:, None] * (x - mean_x[:, None])
    out = np.where(valid, y - fitted, np.nan)
    out[n < 20] = np.nan
    return pd.DataFrame(out, index=panel.index, columns=panel.columns)
