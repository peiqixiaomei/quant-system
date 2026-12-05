"""``batch_run`` 运行记录：幂等键 ``(trade_date, kind)``。

一行代表某个交易日某一步骤的**当前状态**，不是每次尝试一行的流水：

- 首次执行插入 ``attempt=1``、``status=running``；
- 成功后 ``status=success``、``error=NULL``；
- 失败后 ``status=failed``、``error`` 保留最后一次错误；
- 重试同一 (trade_date, kind) 时 ``attempt += 1``，只重跑失败步骤；
- 已成功再跑（``--force``）时 ``attempt += 1`` 且 ``forced=true``，留痕；
- 已成功且未 force 时不动记录，只把 ``skip_count += 1`` 作为跳过审计。

表在 ``contracts/db-schema.sql``，落在业务库（``QUANT_BUSINESS_DB`` /
默认 ``data/paper.db``），与 ``paper_*`` 同一可写 SQLite。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RUNNING = "running"
SUCCESS = "success"
FAILED = "failed"
SKIPPED = "skipped"
STATUSES = (RUNNING, SUCCESS, FAILED, SKIPPED)

KINDS = ("signal", "alert", "report")

_COLS = (
    "run_id, kind, trade_date, status, started_at, finished_at, error,"
    " attempt, forced, skip_count, detail_json, updated_at"
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["forced"] = bool(item.get("forced"))
    raw = item.pop("detail_json", None)
    try:
        item["detail"] = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        item["detail"] = None
    return item


def read_runs(
    db_path: str | Path | None = None,
    trade_date: str | None = None,
    kind: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """只读查询 batch_run；库/表不存在返回空列表（不建库、不写盘）。"""
    from paper.store import default_path

    path = Path(db_path) if db_path else default_path()
    if not path.is_file():
        return []
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='batch_run'"
        ).fetchone()
        if has is None:
            return []
        sql = f"SELECT {_COLS} FROM batch_run WHERE 1=1"
        args: list[Any] = []
        if trade_date:
            sql += " AND trade_date=?"
            args.append(trade_date)
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY trade_date DESC, CASE kind WHEN 'signal' THEN 1" \
               " WHEN 'alert' THEN 2 ELSE 3 END"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [_row(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


@dataclass
class Claim:
    """一次 claim 的结果：``should_run=False`` 表示已成功、本次安全跳过。"""

    run_id: str
    should_run: bool
    attempt: int
    record: dict[str, Any]
    skipped: bool = False
    reason: str = ""


class BatchStore:
    """业务库上的 ``batch_run`` 读写。调用方负责 close（或用 with）。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        from paper.store import connect

        self.conn = connect(db_path)
        self.conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "BatchStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get(self, trade_date: str, kind: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            f"SELECT {_COLS} FROM batch_run WHERE trade_date=? AND kind=?",
            (trade_date, kind),
        ).fetchone()
        return _row(row)

    def list(
        self,
        trade_date: str | None = None,
        kind: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = f"SELECT {_COLS} FROM batch_run WHERE 1=1"
        args: list[Any] = []
        if trade_date:
            sql += " AND trade_date=?"
            args.append(trade_date)
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY trade_date DESC, CASE kind WHEN 'signal' THEN 1" \
               " WHEN 'alert' THEN 2 ELSE 3 END"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [_row(r) for r in self.conn.execute(sql, args).fetchall()]

    def claim(self, trade_date: str, kind: str, force: bool = False) -> Claim:
        """原子领取一步；已成功且未 force 时返回 ``should_run=False``。"""
        if kind not in KINDS:
            raise ValueError(f"unknown batch kind: {kind!r}")
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute(
                f"SELECT {_COLS} FROM batch_run WHERE trade_date=? AND kind=?",
                (trade_date, kind),
            ).fetchone()
            current = _row(row)
            if current and current["status"] == SUCCESS and not force:
                self.conn.execute(
                    "UPDATE batch_run SET skip_count=skip_count+1, updated_at=?"
                    " WHERE trade_date=? AND kind=?",
                    (_now(), trade_date, kind),
                )
                current["skip_count"] = int(current.get("skip_count") or 0) + 1
                return Claim(
                    run_id=current["run_id"],
                    should_run=False,
                    attempt=int(current["attempt"]),
                    record=current,
                    skipped=True,
                    reason="already success",
                )
            attempt = int(current["attempt"]) + 1 if current else 1
            run_id = current["run_id"] if current else (
                f"batch_{trade_date}_{kind}_{uuid.uuid4().hex[:8]}"
            )
            now = _now()
            self.conn.execute(
                "INSERT INTO batch_run(run_id, kind, trade_date, status, started_at,"
                " finished_at, error, attempt, forced, skip_count, detail_json, updated_at)"
                " VALUES(?,?,?,?,?,NULL,NULL,?,?,?,NULL,?)"
                " ON CONFLICT(trade_date, kind) DO UPDATE SET"
                " status=excluded.status, started_at=excluded.started_at,"
                " finished_at=NULL, error=NULL, attempt=excluded.attempt,"
                " forced=excluded.forced, detail_json=NULL, updated_at=excluded.updated_at",
                (
                    run_id,
                    kind,
                    trade_date,
                    RUNNING,
                    now,
                    attempt,
                    1 if force else 0,
                    int(current.get("skip_count") or 0) if current else 0,
                    now,
                ),
            )
        record = self.get(trade_date, kind)
        assert record is not None
        return Claim(run_id=run_id, should_run=True, attempt=attempt, record=record)

    def mark_success(self, run_id: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        now = _now()
        with self.conn:
            self.conn.execute(
                "UPDATE batch_run SET status=?, finished_at=?, error=NULL,"
                " detail_json=?, updated_at=? WHERE run_id=?",
                (SUCCESS, now, json.dumps(detail, ensure_ascii=False) if detail else None,
                 now, run_id),
            )
        return self._by_id(run_id)

    def mark_failed(self, run_id: str, error: str) -> dict[str, Any]:
        now = _now()
        with self.conn:
            self.conn.execute(
                "UPDATE batch_run SET status=?, finished_at=?, error=?, updated_at=?"
                " WHERE run_id=?",
                (FAILED, now, (error or "unknown error")[:4000], now, run_id),
            )
        return self._by_id(run_id)

    def mark_skipped(self, run_id: str, reason: str = "") -> dict[str, Any]:
        """只用于从未执行过、且设计上无需执行的步骤（保留显式语义）。"""
        now = _now()
        with self.conn:
            self.conn.execute(
                "UPDATE batch_run SET status=?, finished_at=?, error=?,"
                " skip_count=skip_count+1, updated_at=? WHERE run_id=?",
                (SKIPPED, now, reason or None, now, run_id),
            )
        return self._by_id(run_id)

    def _by_id(self, run_id: str) -> dict[str, Any]:
        row = self.conn.execute(
            f"SELECT {_COLS} FROM batch_run WHERE run_id=?", (run_id,)
        ).fetchone()
        record = _row(row)
        if record is None:
            raise KeyError(run_id)
        return record


__all__ = [
    "BatchStore",
    "Claim",
    "FAILED",
    "KINDS",
    "RUNNING",
    "SKIPPED",
    "STATUSES",
    "SUCCESS",
    "read_runs",
]
