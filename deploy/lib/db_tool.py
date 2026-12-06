"""SQLite backup, restore, and verification helper for deploy scripts.

All canonical database access is read-only.  Backups use the sqlite3 online
backup API so a live WAL database is copied consistently.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

CANONICAL_TABLES = ("stock_daily", "limit_up_pool", "fund_flow", "sector_daily", "lhb_seat")
BUSINESS_TABLES = (
    "paper_account",
    "paper_order",
    "paper_position",
    "backtest_run",
)

BUCKETS = (
    ("<=-10", None, -10.0),
    ("-10~-7", -10.0, -7.0),
    ("-7~-5", -7.0, -5.0),
    ("-5~-3", -5.0, -3.0),
    ("-3~-1", -3.0, -1.0),
    ("-1~1", -1.0, 1.0),
    ("1~3", 1.0, 3.0),
    ("3~5", 3.0, 5.0),
    ("5~7", 5.0, 7.0),
    ("7~10", 7.0, 10.0),
    (">=10", 10.0, None),
)


def open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def count(conn: sqlite3.Connection, table: str) -> int | None:
    if table not in tables(conn):
        return None
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_backup(src: Path, dst: Path, *, clean_sidecars: bool = False) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    source = open_ro(src)
    target = sqlite3.connect(str(dst))
    try:
        source.backup(target)
        target.commit()
        if clean_sidecars:
            try:
                target.execute("PRAGMA journal_mode=DELETE")
            except sqlite3.Error:
                pass
    finally:
        target.close()
        source.close()
    if clean_sidecars:
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(dst) + suffix)
            if sidecar.exists():
                sidecar.unlink()


def _copy_verified(src: Path, dst: Path) -> None:
    """Restore a verified backup byte-for-byte, then fsync before validation."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    with dst.open("rb+") as handle:
        os.fsync(handle.fileno())


def _quick_validate(path: Path) -> dict[str, Any]:
    conn = open_ro(path)
    try:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        names = sorted(tables(conn))
        return {
            "integrity_check": integrity,
            "tables": names,
            "table_counts": {name: count(conn, name) for name in names},
        }
    finally:
        conn.close()


def _manifest_db_entry(src: Path, dst: Path, started: float) -> dict[str, Any]:
    stats = _quick_validate(dst)
    return {
        "source": str(src),
        "path": str(dst),
        "size_bytes": dst.stat().st_size,
        "sha256": sha256(dst),
        "sqlite_version": sqlite3.sqlite_version,
        "elapsed_seconds": round(time.time() - started, 3),
        "source_size_bytes": src.stat().st_size,
        **stats,
    }


def _prune(root: Path, keep_daily: int, keep_weekly: int, log: list[str]) -> list[str]:
    if not root.is_dir():
        return []
    entries = sorted(
        (p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").is_file()),
        key=lambda p: p.name,
        reverse=True,
    )
    keep: set[Path] = set(entries[: max(0, keep_daily)])
    if entries:
        keep.add(entries[0])
    seen_weeks: set[tuple[int, int]] = set()
    for entry in entries:
        try:
            dt = datetime.strptime(entry.name.split("-")[0], "%Y%m%d")
        except ValueError:
            continue
        week = dt.isocalendar()[:2]
        if week not in seen_weeks and len(seen_weeks) < max(0, keep_weekly):
            seen_weeks.add(week)
            keep.add(entry)
    removed: list[str] = []
    for entry in entries:
        if entry in keep:
            continue
        try:
            for child in sorted(entry.rglob("*"), reverse=True):
                if child.is_file():
                    child.unlink()
                elif child.is_dir():
                    child.rmdir()
            entry.rmdir()
            removed.append(entry.name)
            log.append(f"pruned {entry}")
        except OSError as exc:
            log.append(f"prune failed {entry}: {exc}")
    return removed


def cmd_backup(args: argparse.Namespace) -> int:
    root = Path(args.backup_root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = root / stamp
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "backup.log"
    log: list[str] = []

    def emit(message: str) -> None:
        line = f"{datetime.now().isoformat(timespec='seconds')} {message}"
        log.append(line)
        print(line, flush=True)

    manifest: dict[str, Any] = {
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "backup_dir": str(out),
        "sqlite_version": sqlite3.sqlite_version,
        "databases": {},
        "retention": {"daily": args.keep_daily, "weekly": args.keep_weekly},
    }
    exit_code = 0
    canonical = Path(args.canonical_db)
    business = Path(args.business_db)

    for kind, src in (("canonical", canonical), ("business", business)):
        if not src.is_file():
            emit(f"{kind}: skipped (missing {src})")
            manifest["databases"][kind] = {
                "source": str(src),
                "status": "skipped",
                "reason": "source database does not exist",
            }
            continue
        dst = out / f"{kind}.db"
        emit(f"{kind}: backing up {src} -> {dst}")
        started = time.time()
        try:
            _sqlite_backup(src, dst, clean_sidecars=True)
            entry = _manifest_db_entry(src, dst, started)
            entry["status"] = "ok"
            manifest["databases"][kind] = entry
            emit(
                f"{kind}: ok size={entry['size_bytes']} sha256={entry['sha256']} "
                f"elapsed={entry['elapsed_seconds']}s"
            )
        except Exception as exc:  # noqa: BLE001 - CLI must report and continue
            exit_code = 1
            manifest["databases"][kind] = {
                "source": str(src),
                "status": "failed",
                "error": str(exc),
            }
            emit(f"{kind}: FAILED {exc}")

    manifest["log"] = log
    manifest_path = out / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log_path.write_text("\n".join(log) + "\n", encoding="utf-8")
    removed = _prune(root, args.keep_daily, args.keep_weekly, log)
    manifest["pruned"] = removed
    manifest["log"] = log
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log_path.write_text("\n".join(log) + "\n", encoding="utf-8")
    print(json.dumps({"backup_dir": str(out), "exit_code": exit_code, "pruned": removed}))
    return exit_code


def _bucket_counts(values: list[float]) -> dict[str, int]:
    out = {name: 0 for name, _, _ in BUCKETS}
    for value in values:
        for name, lo, hi in BUCKETS:
            if (lo is None or value >= lo) and (hi is None or value < hi):
                out[name] += 1
                break
    return out


def verify_canonical(conn: sqlite3.Connection) -> dict[str, Any]:
    names = tables(conn)
    counts = {table: count(conn, table) for table in CANONICAL_TABLES}
    result: dict[str, Any] = {
        "integrity_check": str(conn.execute("PRAGMA integrity_check").fetchone()[0]),
        "table_counts": counts,
        "missing_tables": [t for t, n in counts.items() if n is None],
    }
    if "stock_daily" not in names:
        result["error"] = "stock_daily missing"
        return result
    day = conn.execute("SELECT MAX(trade_date) FROM stock_daily").fetchone()[0]
    result["sample_trade_date"] = day
    result["stock_daily_duplicate_keys"] = int(
        conn.execute(
            "SELECT COUNT(*) FROM (SELECT code, trade_date FROM stock_daily "
            "GROUP BY code, trade_date HAVING COUNT(*) > 1)"
        ).fetchone()[0]
    )
    result["stock_daily_as_of_null"] = int(
        conn.execute("SELECT COUNT(*) FROM stock_daily WHERE as_of IS NULL").fetchone()[0]
    )
    result["stock_daily_as_of_duplicate_groups"] = int(
        conn.execute(
            "SELECT COUNT(*) FROM (SELECT code, trade_date, as_of FROM stock_daily "
            "GROUP BY code, trade_date, as_of HAVING COUNT(*) > 1)"
        ).fetchone()[0]
    )
    for table in CANONICAL_TABLES:
        if table not in names:
            continue
        columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
        if "as_of" in columns:
            result[f"{table}_as_of_null"] = int(
                conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE as_of IS NULL').fetchone()[0]
            )
    if day is not None:
        rows = conn.execute(
            "SELECT pct_chg FROM stock_daily WHERE trade_date=? AND pct_chg IS NOT NULL",
            (day,),
        ).fetchall()
        values = [float(row[0]) for row in rows]
        buckets = _bucket_counts(values)
        sample = len(values)
        result["breadth"] = {
            "trade_date": day,
            "sample": sample,
            "buckets": buckets,
            "bucket_sum": sum(buckets.values()),
            "sum_matches_sample": sum(buckets.values()) == sample,
        }
    return result


def verify_business(conn: sqlite3.Connection) -> dict[str, Any]:
    names = tables(conn)
    required = {table: count(conn, table) for table in BUSINESS_TABLES}
    optional = {"paper_trade": count(conn, "paper_trade")}
    counts = {**required, **optional}
    result: dict[str, Any] = {
        "integrity_check": str(conn.execute("PRAGMA integrity_check").fetchone()[0]),
        "table_counts": counts,
        "required_tables": list(BUSINESS_TABLES),
        "optional_tables": ["paper_trade"],
        "missing_tables": [t for t, n in required.items() if n is None],
    }
    checks: dict[str, int] = {}
    if "paper_order" in names:
        checks["orphan_orders"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM paper_order o LEFT JOIN paper_account a "
                "ON o.account_id=a.account_id WHERE a.account_id IS NULL"
            ).fetchone()[0]
        )
    if "paper_trade" in names:
        checks["orphan_trades"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM paper_trade t LEFT JOIN paper_order o "
                "ON t.order_id=o.order_id WHERE o.order_id IS NULL"
            ).fetchone()[0]
        )
        checks["orphan_trade_accounts"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM paper_trade t LEFT JOIN paper_account a "
                "ON t.account_id=a.account_id WHERE a.account_id IS NULL"
            ).fetchone()[0]
        )
    if "paper_position" in names:
        checks["orphan_positions"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM paper_position p LEFT JOIN paper_account a "
                "ON p.account_id=a.account_id WHERE a.account_id IS NULL"
            ).fetchone()[0]
        )
    if "backtest_run" in names:
        checks["backtest_run_null_run_id"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM backtest_run WHERE run_id IS NULL OR run_id=''"
            ).fetchone()[0]
        )
    result["reference_checks"] = checks
    return result


def _compare(before: dict[str, Any], after: dict[str, Any]) -> bool:
    return (
        before.get("table_counts") == after.get("table_counts")
        and before.get("integrity_check") == "ok"
        and after.get("integrity_check") == "ok"
        and before.get("breadth", {}).get("buckets") == after.get("breadth", {}).get("buckets")
        and before.get("breadth", {}).get("sample") == after.get("breadth", {}).get("sample")
    )


def _verification_problems(
    kind: str, result: dict[str, Any], expected: dict[str, Any] | None
) -> list[str]:
    problems: list[str] = []
    if result.get("integrity_check") != "ok":
        problems.append("integrity_check failed")
    if result.get("missing_tables"):
        problems.append(f"missing tables: {', '.join(result['missing_tables'])}")
    expected_counts = expected or {}
    wanted_tables = CANONICAL_TABLES if kind == "canonical" else (*BUSINESS_TABLES, "paper_trade")
    for table in wanted_tables:
        if table not in expected_counts:
            continue
        if result.get("table_counts", {}).get(table) != expected_counts[table]:
            problems.append(f"{table} row count differs from manifest")
    if kind == "canonical":
        if result.get("stock_daily_duplicate_keys") != 0:
            problems.append("stock_daily duplicate keys")
        if result.get("stock_daily_as_of_null") != 0:
            problems.append("stock_daily as_of contains nulls")
        if result.get("stock_daily_as_of_duplicate_groups") != 0:
            problems.append("stock_daily as_of duplicates")
        for table in CANONICAL_TABLES:
            if result.get(f"{table}_as_of_null") not in (None, 0):
                problems.append(f"{table} as_of contains nulls")
        if not result.get("breadth", {}).get("sum_matches_sample"):
            problems.append("11 bucket sum does not match sample")
    else:
        for name, value in result.get("reference_checks", {}).items():
            if value != 0:
                problems.append(f"{name}={value}")
    return problems


def cmd_restore_drill(args: argparse.Namespace) -> int:
    backup_dir = Path(args.backup_dir) if args.backup_dir else _latest_backup(
        Path(args.backup_root)
    )
    if backup_dir is None:
        print("no backup found", file=sys.stderr)
        return 2
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    temp_base = Path(args.temp_dir or os.environ.get("TEMP", "."))
    temp_root = temp_base / f"quant-restore-drill-{stamp}"
    temp_root.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "backup_dir": str(backup_dir),
        "temp_dir": str(temp_root),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "databases": {},
    }
    ok = True
    for kind in ("canonical", "business"):
        entry = manifest.get("databases", {}).get(kind, {})
        if entry.get("status") == "skipped":
            report["databases"][kind] = {"status": "skipped", "reason": entry.get("reason")}
            continue
        src = backup_dir / f"{kind}.db"
        if not src.is_file():
            ok = False
            report["databases"][kind] = {"status": "failed", "error": "backup file missing"}
            continue
        dst = temp_root / f"{kind}.db"
        _copy_verified(src, dst)
        conn = open_ro(dst)
        try:
            before = verify_canonical(conn) if kind == "canonical" else verify_business(conn)
        finally:
            conn.close()
        entry["backup_sha256"] = sha256(src)
        entry["restored_sha256"] = sha256(dst)
        entry["restored_size_bytes"] = dst.stat().st_size
        entry["verification"] = before
        matched = (
            entry.get("sha256") == entry["backup_sha256"]
            and entry.get("sha256") == entry["restored_sha256"]
        )
        entry["sha256_matches"] = matched
        problems = _verification_problems(kind, before, entry.get("table_counts"))
        if not matched:
            problems.append("sha256 mismatch")
        if problems:
            ok = False
            entry["problems"] = problems
        report["databases"][kind] = {"status": "ok" if not problems else "failed", **entry}
    report["ok"] = ok
    report_path = Path(args.report or (temp_base / f"quant-restore-drill-{stamp}.json"))
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if ok and not args.keep_temp:
        shutil.rmtree(temp_root, ignore_errors=True)
        report["temp_cleaned"] = True
    elif not ok:
        report["temp_cleaned"] = False
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _latest_backup(root: Path) -> Path | None:
    if not root.is_dir():
        return None
    entries = sorted(
        (p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").is_file()),
        key=lambda p: p.name,
        reverse=True,
    )
    return entries[0] if entries else None


def cmd_restore(args: argparse.Namespace) -> int:
    backup_dir = Path(args.backup_dir) if args.backup_dir else _latest_backup(
        Path(args.backup_root)
    )
    if backup_dir is None:
        print("no backup found", file=sys.stderr)
        return 2
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    targets = {"canonical": Path(args.canonical_db), "business": Path(args.business_db)}
    selected = [args.target] if args.target != "all" else ["canonical", "business"]
    if not args.force:
        print("refusing to overwrite production databases without -Force", file=sys.stderr)
        return 3
    report: dict[str, Any] = {"backup_dir": str(backup_dir), "databases": {}}
    ok = True
    for kind in selected:
        entry = manifest.get("databases", {}).get(kind, {})
        if entry.get("status") == "skipped":
            report["databases"][kind] = {"status": "skipped"}
            continue
        src = backup_dir / f"{kind}.db"
        dst = targets[kind]
        if not src.is_file():
            ok = False
            report["databases"][kind] = {"status": "failed", "error": "backup missing"}
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and not args.no_safety_copy:
            safety = dst.with_name(
                dst.name + ".pre-restore-" + datetime.now().strftime("%Y%m%d-%H%M%S")
            )
            _sqlite_backup(dst, safety)
            report["databases"].setdefault(kind, {})["safety_copy"] = str(safety)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(dst) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        _copy_verified(src, dst)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(dst) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        conn = open_ro(dst)
        try:
            result = verify_canonical(conn) if kind == "canonical" else verify_business(conn)
        finally:
            conn.close()
        problems = _verification_problems(kind, result, entry.get("table_counts"))
        restored_sha = sha256(dst)
        if restored_sha != entry.get("sha256"):
            problems.append("sha256 differs from manifest")
        report["databases"].setdefault(kind, {}).update(
            {
                "status": "ok" if not problems else "failed",
                "target": str(dst),
                "restored_sha256": restored_sha,
                "problems": problems,
                "verification": result,
            }
        )
        if problems:
            ok = False
    report["ok"] = ok
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_verify(args: argparse.Namespace) -> int:
    path = Path(args.db)
    if not path.is_file():
        print(f"database missing: {path}", file=sys.stderr)
        return 2
    conn = open_ro(path)
    try:
        result = verify_canonical(conn) if args.kind == "canonical" else verify_business(conn)
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("integrity_check") == "ok" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("backup")
    backup.add_argument("--canonical-db", required=True)
    backup.add_argument("--business-db", required=True)
    backup.add_argument("--backup-root", required=True)
    backup.add_argument("--keep-daily", type=int, default=7)
    backup.add_argument("--keep-weekly", type=int, default=4)
    backup.set_defaults(func=cmd_backup)

    drill = sub.add_parser("restore-drill")
    drill.add_argument("--backup-root", required=True)
    drill.add_argument("--backup-dir")
    drill.add_argument("--temp-dir")
    drill.add_argument("--report")
    drill.add_argument("--keep-temp", action="store_true")
    drill.set_defaults(func=cmd_restore_drill)

    restore = sub.add_parser("restore")
    restore.add_argument("--backup-root", required=True)
    restore.add_argument("--backup-dir")
    restore.add_argument("--canonical-db", required=True)
    restore.add_argument("--business-db", required=True)
    restore.add_argument("--target", choices=["all", "canonical", "business"], default="all")
    restore.add_argument("--force", action="store_true")
    restore.add_argument("--no-safety-copy", action="store_true")
    restore.set_defaults(func=cmd_restore)

    verify = sub.add_parser("verify")
    verify.add_argument("--db", required=True)
    verify.add_argument("--kind", choices=["canonical", "business"], required=True)
    verify.set_defaults(func=cmd_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
