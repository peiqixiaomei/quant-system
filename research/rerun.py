"""Full-rebuild rerun: export a fresh snapshot, run the study, compare reports.

One command does three things:

1. export an immutable snapshot from the live database (``VACUUM INTO``);
2. run the factor study on that snapshot and write md + json;
3. print a side-by-side table of the baseline report and the new one.

Example::

    python -m research.rerun \
        --src ~/orca/quant-data/quant.db \
        --baseline research/docs/factor-report-20261205-partial928.json

The side-by-side table is the decision aid: per factor it shows the baseline
and new IC / ICIR / monotonicity / gross long-short, plus whether the sign
still agrees and whether monotonicity still clears the 0.4 bar.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from research.data import SnapshotInfo, export_snapshot, snapshot_info
from research.run import main as run_main

MONO_THRESHOLD = 0.4
MONO_TOLERANCE = 1e-9
SNAPSHOT_DIR = Path.home() / "orca" / "quant-data" / "snapshots"


def snapshot_name(info: SnapshotInfo, stamp: str) -> str:
    """Final archive name: date, code count, then the first 8 sha characters.

    The code count makes "is this the full sample?" readable at a glance; the
    sha only answers "was this file modified?".
    """
    return f"quant-{stamp}-{info.codes}-{info.sha256[:8]}.db"


def export_named_snapshot(
    src: Path, dest_dir: Path, stamp: str
) -> tuple[Path, SnapshotInfo]:
    """Export to a temporary name, then rename to include the measured sha.

    The sha is only known after the copy, so the file is written under a
    ``.partial`` name, hashed, then renamed.  The renamed file is re-checked
    for existence and unchanged size; the sha is re-verified as well, so a
    failed rename cannot leave a mislabelled archive behind.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    temporary = dest_dir / f".quant-{stamp}.partial.db"
    temporary.unlink(missing_ok=True)
    info = export_snapshot(src, temporary)
    final = dest_dir / snapshot_name(info, stamp)
    if final.exists():
        temporary.unlink(missing_ok=True)
        raise FileExistsError(f"destination snapshot already exists: {final}")
    temporary.rename(final)
    if not final.is_file():
        raise FileNotFoundError(f"rename did not produce {final}")
    checked = snapshot_info(final)
    if checked.size_bytes != info.size_bytes or checked.sha256 != info.sha256:
        raise ValueError(
            "snapshot changed during rename: "
            f"before size/sha={info.size_bytes}/{info.sha256[:8]}, "
            f"after={checked.size_bytes}/{checked.sha256[:8]}"
        )
    return final, checked


def _fmt(value: Any, digits: int = 4) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number != number or number in (float("inf"), float("-inf")):
        return "—"
    return f"{number:.{digits}f}"


def _fmt_pct(value: Any, digits: int = 1) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number != number:
        return "—"
    return f"{number * 100:.{digits}f}%"


def _metrics(report: dict[str, Any], name: str) -> dict[str, float] | None:
    factor = report.get("factors", {}).get(name)
    if factor is None:
        return None
    test = factor["test"]
    return {
        "ic": float(test["ic"]["ic_mean"]),
        "icir": float(test["ic"]["icir"]),
        "mono": float(test["groups"]["monotonicity"]),
        "ls": float(test["long_short"]["ann_return"]),
    }


def _same_sign(left: float, right: float) -> bool:
    if left != left or right != right:
        return False
    return (left > 0) == (right > 0) and left != 0 and right != 0


def _clears_mono(value: float) -> bool:
    return value == value and value >= MONO_THRESHOLD - MONO_TOLERANCE


def comparison_rows(
    baseline: dict[str, Any], new: dict[str, Any]
) -> list[dict[str, Any]]:
    """Per-factor baseline vs new metrics, in baseline order then new-only."""
    names = list(baseline.get("factors", {}))
    names += [n for n in new.get("factors", {}) if n not in names]
    rows: list[dict[str, Any]] = []
    for name in names:
        old = _metrics(baseline, name)
        cur = _metrics(new, name)
        row: dict[str, Any] = {"name": name, "baseline": old, "new": cur}
        if old and cur:
            row["sign_agrees"] = _same_sign(old["ic"], cur["ic"])
            row["mono_holds"] = _clears_mono(cur["mono"])
            row["ic_delta"] = cur["ic"] - old["ic"]
            row["mono_delta"] = cur["mono"] - old["mono"]
        else:
            row["sign_agrees"] = None
            row["mono_holds"] = None
            row["ic_delta"] = None
            row["mono_delta"] = None
        rows.append(row)
    return rows


def render_comparison(
    baseline: dict[str, Any], new: dict[str, Any]
) -> list[str]:
    base_codes = baseline.get("market", {}).get("codes", "?")
    new_codes = new.get("market", {}).get("codes", "?")
    base_end = baseline.get("snapshot", {}).get("end", "?")
    new_end = new.get("snapshot", {}).get("end", "?")
    base_sha = str(baseline.get("snapshot", {}).get("sha256", "?"))[:12]
    new_sha = str(new.get("snapshot", {}).get("sha256", "?"))[:12]
    lines = [
        f"基线：{base_codes} 只，截至 {base_end}，sha {base_sha}",
        f"本次：{new_codes} 只，截至 {new_end}，sha {new_sha}",
        "",
        "| 因子 | 基线 IC | 新 IC | 基线 ICIR | 新 ICIR | "
        "基线单调 | 新单调 | 基线多空毛 | 新多空毛 | 符号一致 | 单调≥0.4 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in comparison_rows(baseline, new):
        old = row["baseline"] or {}
        cur = row["new"] or {}
        sign = "—" if row["sign_agrees"] is None else ("是" if row["sign_agrees"] else "否")
        mono = (
            "—"
            if row["mono_holds"] is None
            else ("是" if row["mono_holds"] else "否")
        )
        lines.append(
            f"| {row['name']} | {_fmt(old.get('ic'))} | {_fmt(cur.get('ic'))} | "
            f"{_fmt(old.get('icir'))} | {_fmt(cur.get('icir'))} | "
            f"{_fmt(old.get('mono'), 3)} | {_fmt(cur.get('mono'), 3)} | "
            f"{_fmt_pct(old.get('ls'))} | {_fmt_pct(cur.get('ls'))} | "
            f"{sign} | {mono} |"
        )
    flipped = [r["name"] for r in comparison_rows(baseline, new) if r["sign_agrees"] is False]
    lost = [r["name"] for r in comparison_rows(baseline, new) if r["mono_holds"] is False]
    lines.append("")
    lines.append(
        "符号翻转：" + ("、".join(flipped) if flipped else "无")
        + "；单调性跌破 0.4：" + ("、".join(lost) if lost else "无")
    )
    lines.append("")
    lines.append(
        "这只是样本扩充后的稳定性检查，不是因子有效性证据；"
        "两个快照的股票池不同，IC 不可直接做统计比较。"
    )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True, help="live SQLite database")
    parser.add_argument(
        "--baseline",
        type=Path,
        required=True,
        help="json report to compare against (the previous partial sample)",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help=(
            "where to write the exported snapshot (default: "
            "~/orca/quant-data/snapshots/quant-<date>-<codes>-<sha8>.db)"
        ),
    )
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        default=SNAPSHOT_DIR,
        help="directory for the archived snapshot (default: %(default)s)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="report path (default: research/docs/factor-report-<date>-full.md)",
    )
    args = parser.parse_args(argv)

    # The table is Chinese; a GBK console would raise or mangle it when the
    # output is piped or redirected.  Force UTF-8 and never fail on encoding.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - exotic streams
                pass

    if not args.baseline.is_file():
        print(f"error: baseline report not found: {args.baseline}", file=sys.stderr)
        return 1
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))

    stamp = datetime.now().strftime("%Y%m%d")
    out = args.out or Path(__file__).resolve().parent / "docs" / (
        f"factor-report-{stamp}-full.md"
    )

    try:
        if args.snapshot is not None:
            snapshot = args.snapshot
            info = export_snapshot(args.src, snapshot)
        else:
            snapshot, info = export_named_snapshot(args.src, args.snapshot_dir, stamp)
    except (FileExistsError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"snapshot: {info.path}")
    print(f"rows:     {info.rows:,}")
    print(f"codes:    {info.codes}")
    print(f"sha256:   {info.sha256}")

    code = run_main(["--snapshot", str(snapshot), "--out", str(out)])
    if code != 0:
        return code

    new = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    print()
    print("\n".join(render_comparison(baseline, new)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
