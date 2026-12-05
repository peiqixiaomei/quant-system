"""Export an immutable snapshot from a live SQLite database.

Example::

    python -m research.export \
        --src ~/orca/quant-data/quant.db \
        --dst /tmp/snapshot-20261206.db

The source is opened read-only and copied with ``VACUUM INTO``; the
destination must not already exist.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from research.data import export_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True, help="live SQLite database")
    parser.add_argument("--dst", type=Path, required=True, help="new snapshot file")
    args = parser.parse_args(argv)
    try:
        info = export_snapshot(args.src, args.dst)
    except (FileExistsError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"snapshot: {info.path}")
    print(f"rows:     {info.rows}")
    print(f"codes:    {info.codes}")
    print(f"start:    {info.start}")
    print(f"end:      {info.end}")
    print(f"sha256:   {info.sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
