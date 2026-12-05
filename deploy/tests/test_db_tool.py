from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "lib"))

import db_tool  # noqa: E402


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE stock_daily (
          code TEXT NOT NULL, trade_date DATE NOT NULL, pct_chg REAL,
          as_of TIMESTAMP NOT NULL, PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE limit_up_pool (code TEXT, trade_date DATE, as_of TIMESTAMP);
        CREATE TABLE fund_flow (code TEXT, trade_date DATE, as_of TIMESTAMP);
        CREATE TABLE sector_daily (sector_code TEXT, trade_date DATE, as_of TIMESTAMP);
        CREATE TABLE lhb_seat (code TEXT, trade_date DATE, as_of TIMESTAMP);
        """
    )
    rows = [
        ("600000.SH", "2026-12-04", -10.5, "2026-12-04 16:00:00"),
        ("600001.SH", "2026-12-04", -1.0, "2026-12-04 16:00:00"),
        ("600002.SH", "2026-12-04", 0.0, "2026-12-04 16:00:00"),
        ("600003.SH", "2026-12-04", 10.0, "2026-12-04 16:00:00"),
    ]
    conn.executemany("INSERT INTO stock_daily VALUES (?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_verify_canonical_counts_buckets_and_keys(tmp_path: Path) -> None:
    db = tmp_path / "quant.db"
    _make_db(db)
    conn = db_tool.open_ro(db)
    try:
        result = db_tool.verify_canonical(conn)
    finally:
        conn.close()
    assert result["integrity_check"] == "ok"
    assert result["stock_daily_duplicate_keys"] == 0
    assert result["stock_daily_as_of_null"] == 0
    breadth = result["breadth"]
    assert breadth["sample"] == 4
    assert breadth["bucket_sum"] == 4
    assert breadth["sum_matches_sample"] is True
    assert breadth["buckets"]["<=-10"] == 1
    assert breadth["buckets"][">=10"] == 1


def test_backup_and_restore_drill(tmp_path: Path) -> None:
    canonical = tmp_path / "quant.db"
    business = tmp_path / "paper.db"
    _make_db(canonical)
    conn = sqlite3.connect(str(business))
    conn.executescript(
        """
        CREATE TABLE paper_account (account_id TEXT PRIMARY KEY, name TEXT, cash REAL);
        CREATE TABLE paper_order (
          order_id TEXT PRIMARY KEY, account_id TEXT, code TEXT, qty INTEGER
        );
        CREATE TABLE paper_position (
          account_id TEXT, code TEXT, qty INTEGER, avg_cost REAL,
          PRIMARY KEY (account_id, code)
        );
        CREATE TABLE backtest_run (run_id TEXT PRIMARY KEY, signal_id TEXT);
        INSERT INTO paper_account VALUES ('a1', 'demo', 1000);
        INSERT INTO paper_order VALUES ('o1', 'a1', '600000.SH', 100);
        INSERT INTO backtest_run VALUES ('r1', 'sig');
        """
    )
    conn.commit()
    conn.close()
    root = tmp_path / "backups"
    code = db_tool.main(
        [
            "backup",
            "--canonical-db",
            str(canonical),
            "--business-db",
            str(business),
            "--backup-root",
            str(root),
            "--keep-daily",
            "7",
            "--keep-weekly",
            "4",
        ]
    )
    assert code == 0
    backup_dir = sorted(root.iterdir())[-1]
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["databases"]["canonical"]["table_counts"]["stock_daily"] == 4
    assert manifest["databases"]["business"]["table_counts"]["paper_order"] == 1
    assert not list(backup_dir.glob("*.db-wal"))

    report = tmp_path / "drill.json"
    code = db_tool.main(
        [
            "restore-drill",
            "--backup-root",
            str(root),
            "--temp-dir",
            str(tmp_path / "tmp"),
            "--report",
            str(report),
        ]
    )
    assert code == 0
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["ok"] is True
    assert result["databases"]["canonical"]["sha256_matches"] is True
    assert result["databases"]["business"]["sha256_matches"] is True


def test_restore_requires_force(tmp_path: Path) -> None:
    canonical = tmp_path / "quant.db"
    _make_db(canonical)
    root = tmp_path / "backups"
    db_tool.main(
        [
            "backup",
            "--canonical-db",
            str(canonical),
            "--business-db",
            str(tmp_path / "missing.db"),
            "--backup-root",
            str(root),
        ]
    )
    code = db_tool.main(
        [
            "restore",
            "--backup-root",
            str(root),
            "--canonical-db",
            str(canonical),
            "--business-db",
            str(tmp_path / "missing.db"),
            "--target",
            "canonical",
        ]
    )
    assert code == 3


def test_prune_keeps_newest_with_zero_retention(tmp_path: Path) -> None:
    root = tmp_path / "backups"
    for stamp in ("20260101-000000", "20260102-000000", "20260103-000000"):
        entry = root / stamp
        entry.mkdir(parents=True)
        (entry / "manifest.json").write_text("{}", encoding="utf-8")
    log: list[str] = []
    removed = db_tool._prune(root, 0, 0, log)
    assert removed == ["20260102-000000", "20260101-000000"]
    assert [p.name for p in root.iterdir()] == ["20260103-000000"]


def test_restore_rejects_manifest_count_mismatch(tmp_path: Path) -> None:
    canonical = tmp_path / "quant.db"
    _make_db(canonical)
    root = tmp_path / "backups"
    db_tool.main(
        [
            "backup",
            "--canonical-db",
            str(canonical),
            "--business-db",
            str(tmp_path / "missing.db"),
            "--backup-root",
            str(root),
        ]
    )
    backup_dir = sorted(root.iterdir())[-1]
    manifest_path = backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["databases"]["canonical"]["table_counts"]["stock_daily"] += 1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    target = tmp_path / "restored.db"
    code = db_tool.main(
        [
            "restore",
            "--backup-root",
            str(root),
            "--backup-dir",
            str(backup_dir),
            "--canonical-db",
            str(target),
            "--business-db",
            str(tmp_path / "missing.db"),
            "--target",
            "canonical",
            "--force",
            "--no-safety-copy",
        ]
    )
    assert code == 1
