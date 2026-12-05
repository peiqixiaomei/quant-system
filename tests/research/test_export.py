"""Snapshot export: WAL capture, reproducibility, no overwrite, self-check."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pandas as pd
import pytest

import research.data
from research.data import _verify_snapshot, export_snapshot, snapshot_info
from research.export import main as export_main
from research.run import main as run_main
from tests.research.conftest import make_panel, write_sqlite


def _live_wal_db(path: Path, rows: int = 500) -> sqlite3.Connection:
    """Open a WAL database with autocheckpoint off and leave it open."""
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=wal")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute(
        "CREATE TABLE stock_daily (code TEXT, trade_date TEXT, close REAL, volume REAL)"
    )
    con.executemany(
        "INSERT INTO stock_daily VALUES (?, ?, ?, ?)",
        [
            (f"{i % 5:06d}.SZ", f"2024-01-{i // 5 + 1:02d}", 10.0 + i, 1_000_000.0)
            for i in range(rows)
        ],
    )
    con.commit()
    return con


def _readonly_rows(path: Path) -> int:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return int(con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0])
    finally:
        con.close()


def _readonly_codes(path: Path) -> int:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return int(con.execute("SELECT COUNT(DISTINCT code) FROM stock_daily").fetchone()[0])
    finally:
        con.close()


def _readonly_duplicates(path: Path) -> int:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return int(
            con.execute(
                "SELECT COUNT(*) FROM (SELECT code, trade_date FROM stock_daily "
                "GROUP BY 1, 2 HAVING COUNT(*) > 1)"
            ).fetchone()[0]
        )
    finally:
        con.close()


def test_export_includes_uncheckpointed_wal_rows(tmp_path: Path):
    src = tmp_path / "live.db"
    con = _live_wal_db(src, rows=500)
    try:
        assert _readonly_rows(src) == 500
        dst = tmp_path / "snap.db"
        info = export_snapshot(src, dst)
        assert info.rows == 500
        assert not Path(f"{dst}-wal").exists()
        check = sqlite3.connect(f"file:{dst.as_posix()}?mode=ro", uri=True)
        try:
            assert check.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        finally:
            check.close()
    finally:
        con.close()


def test_export_sha_is_reproducible_until_source_changes(tmp_path: Path):
    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2024-01-01", periods=10), ["000001.SZ", "000002.SZ"]),
    )
    first = export_snapshot(src, tmp_path / "a.db")
    second = export_snapshot(src, tmp_path / "b.db")
    assert first.sha256 == second.sha256
    assert first.rows == second.rows == 20

    con = sqlite3.connect(src)
    try:
        con.execute(
            "INSERT INTO stock_daily (code, trade_date, close, volume) "
            "VALUES ('000001.SZ', '2024-01-31', 10.0, 1000000)"
        )
        con.commit()
    finally:
        con.close()

    third = export_snapshot(src, tmp_path / "c.db")
    assert third.rows == first.rows + 1
    assert third.sha256 != first.sha256


def test_export_refuses_to_overwrite_existing_destination(tmp_path: Path):
    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2024-01-01", periods=5), ["000001.SZ"]),
    )
    dst = tmp_path / "taken.db"
    dst.write_bytes(b"do not touch")
    with pytest.raises(FileExistsError):
        export_snapshot(src, dst)
    assert dst.read_bytes() == b"do not touch"


def test_export_deletes_destination_when_self_check_fails(tmp_path: Path, monkeypatch):
    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2024-01-01", periods=5), ["000001.SZ"]),
    )
    dst = tmp_path / "snap.db"
    real_info = research.data.snapshot_info

    def bad_info(path):
        info = real_info(path)
        return research.data.SnapshotInfo(
            path=info.path,
            rows=info.rows - 5,
            codes=info.codes,
            start=info.start,
            end=info.end,
            mtime=info.mtime,
            sha256=info.sha256,
            size_bytes=info.size_bytes,
        )

    monkeypatch.setattr(research.data, "snapshot_info", bad_info)
    with pytest.raises(ValueError, match="rows 0 outside"):
        export_snapshot(src, dst)
    assert not dst.exists()


def test_verify_snapshot_rejects_row_count_below_before(tmp_path: Path):
    dst = write_sqlite(
        tmp_path / "snap.db",
        make_panel(pd.bdate_range("2024-01-01", periods=5), ["000001.SZ"]),
    )
    with pytest.raises(ValueError, match="outside"):
        _verify_snapshot(dst, before=10, after=20)


def test_verify_snapshot_rejects_duplicate_keys(tmp_path: Path):
    dst = write_sqlite(
        tmp_path / "snap.db",
        make_panel(pd.bdate_range("2024-01-01", periods=5), ["000001.SZ"]),
    )
    rows = snapshot_info(dst).rows
    con = sqlite3.connect(dst)
    try:
        existing = con.execute(
            "SELECT code, trade_date FROM stock_daily LIMIT 1"
        ).fetchone()
        con.execute(
            "INSERT INTO stock_daily (code, trade_date, close, volume) VALUES (?, ?, 10.0, 1.0)",
            existing,
        )
        con.commit()
    finally:
        con.close()
    with pytest.raises(ValueError, match="duplicate"):
        _verify_snapshot(dst, before=rows, after=rows + 1)


def test_export_succeeds_while_source_is_being_written(tmp_path: Path):
    src = tmp_path / "live.db"
    con = sqlite3.connect(src, check_same_thread=False)
    con.execute("PRAGMA journal_mode=wal")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute(
        "CREATE TABLE stock_daily (code TEXT, trade_date TEXT, close REAL, volume REAL)"
    )
    con.executemany(
        "INSERT INTO stock_daily VALUES (?, ?, ?, ?)",
        [
            (f"{i % 50:06d}.SZ", f"2024-{i // 500 + 1:02d}-{i // 50 % 10 + 1:02d}", 10.0, 1.0)
            for i in range(500)
        ],
    )
    con.commit()
    stop = threading.Event()
    counter = {"n": 500}

    def writer() -> None:
        writer_con = sqlite3.connect(src, check_same_thread=False, timeout=30)
        writer_con.execute("PRAGMA wal_autocheckpoint=0")
        try:
            while not stop.is_set():
                counter["n"] += 1
                i = counter["n"]
                writer_con.execute(
                    "INSERT INTO stock_daily VALUES (?, ?, ?, ?)",
                    (
                        f"{i % 50:06d}.SZ",
                        f"2026-{i:08d}",
                        10.0,
                        1.0,
                    ),
                )
                writer_con.commit()
        finally:
            writer_con.close()

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    results: list[tuple[int, int, int, int, int, int]] = []
    try:
        for attempt in range(4):
            dst = tmp_path / f"snap-{attempt}.db"
            before = _readonly_rows(src)
            info = export_snapshot(src, dst)
            after = _readonly_rows(src)
            src_codes = _readonly_codes(src)
            dup_count = _readonly_duplicates(dst)
            assert dup_count == 0
            assert info.codes == src_codes
            assert before <= info.rows <= after
            results.append((before, info.rows, after, info.codes, src_codes, dup_count))
    finally:
        stop.set()
        thread.join(timeout=10)
        con.close()
    assert len(results) == 4
    print("same-pool exports (before, dst_rows, after, dst_codes, src_codes, dup):", results)


def test_export_succeeds_while_source_gains_new_codes(tmp_path: Path):
    src = tmp_path / "live.db"
    con = sqlite3.connect(src, check_same_thread=False)
    con.execute("PRAGMA journal_mode=wal")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute(
        "CREATE TABLE stock_daily (code TEXT, trade_date TEXT, close REAL, volume REAL)"
    )
    con.executemany(
        "INSERT INTO stock_daily VALUES (?, ?, ?, ?)",
        [
            (f"{code:06d}.SZ", f"2024-01-{day:02d}", 10.0, 1.0)
            for code in range(200)
            for day in range(1, 21)
        ],
    )
    con.commit()
    stop = threading.Event()
    state = {"code": 200}

    def grow_pool() -> None:
        writer_con = sqlite3.connect(src, check_same_thread=False, timeout=30)
        writer_con.execute("PRAGMA wal_autocheckpoint=0")
        try:
            while not stop.is_set():
                code = state["code"]
                state["code"] = code + 1
                writer_con.executemany(
                    "INSERT INTO stock_daily VALUES (?, ?, ?, ?)",
                    [
                        (f"{code:06d}.SZ", f"2024-01-{day:02d}", 10.0, 1.0)
                        for day in range(1, 21)
                    ],
                )
                writer_con.commit()
        finally:
            writer_con.close()

    thread = threading.Thread(target=grow_pool, daemon=True)
    thread.start()
    results: list[tuple[int, int, int, int, int, int]] = []
    try:
        for attempt in range(4):
            dst = tmp_path / f"grow-{attempt}.db"
            before = _readonly_rows(src)
            info = export_snapshot(src, dst)
            after = _readonly_rows(src)
            src_codes = _readonly_codes(src)
            dup_count = _readonly_duplicates(dst)
            assert dup_count == 0
            assert info.codes <= src_codes
            assert before <= info.rows <= after
            results.append((before, info.rows, after, info.codes, src_codes, dup_count))
    finally:
        stop.set()
        thread.join(timeout=10)
        con.close()
    assert len(results) == 4
    assert any(r[3] < r[4] for r in results)
    print("growing-pool exports (before, dst_rows, after, dst_codes, src_codes, dup):", results)


def test_run_requires_explicit_snapshot():
    with pytest.raises(SystemExit) as excinfo:
        run_main([])
    assert excinfo.value.code != 0


def test_export_cli_writes_snapshot(tmp_path: Path):
    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2024-01-01", periods=5), ["000001.SZ"]),
    )
    dst = tmp_path / "out" / "snap.db"
    assert export_main(["--src", str(src), "--dst", str(dst)]) == 0
    assert dst.exists()
    assert snapshot_info(dst).rows == 5
    assert export_main(["--src", str(src), "--dst", str(dst)]) != 0
