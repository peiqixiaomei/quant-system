"""Reusable factor research package for the quant-system project.

The package is intentionally independent of ``signals``/``engine``: it only
consumes the canonical SQLite snapshot described in ``contracts/``.
"""

from research.data import LookaheadError, MarketData, SnapshotInfo, load_snapshot

__all__ = ["LookaheadError", "MarketData", "SnapshotInfo", "load_snapshot"]
