"""paper_order 日期拆分迁移：造旧 schema 库，验证 filled / pending 两类行。"""
from __future__ import annotations

import sqlite3

import pytest

from paper.migrations import migrate_order_dates
from paper.store import connect

_OLD_SCHEMA = """
CREATE TABLE paper_account (
  account_id TEXT PRIMARY KEY, name TEXT, cash REAL, created_at TIMESTAMP
);
CREATE TABLE paper_order (
  order_id TEXT PRIMARY KEY, account_id TEXT, code TEXT, side TEXT,
  qty INTEGER, price REAL, status TEXT, trade_date DATE, created_at TIMESTAMP
);
CREATE TABLE paper_position (
  account_id TEXT, code TEXT, qty INTEGER, avg_cost REAL,
  PRIMARY KEY (account_id, code)
);
"""


@pytest.fixture()
def legacy_db(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_SCHEMA)
    conn.execute(
        "INSERT INTO paper_account VALUES('acc_1','旧账户',100000.0,'2024-01-01T09:00:00')"
    )
    conn.executemany(
        "INSERT INTO paper_order VALUES(?,?,?,?,?,?,?,?,?)",
        [
            # filled：原 trade_date 是成交日；created_at 是委托时刻（决策日 01-02）
            ("ord_filled", "acc_1", "600000.SH", "buy", 1000, 10.30, "filled",
             "2024-01-03", "2024-01-02T15:31:00"),
            # pending：原 trade_date 是委托日
            ("ord_pending", "acc_1", "600000.SH", "sell", 500, 10.40, "pending",
             "2024-01-04", "2024-01-04T15:31:00"),
            # filled 但 created_at 晚于成交日（时钟/补录异常）：order_date 必须 NULL
            ("ord_bad_created", "acc_1", "000001.SZ", "buy", 100, 10.0, "filled",
             "2024-01-05", "2024-01-08T09:00:00"),
            # rejected：没有成交，fill_date 必须 NULL
            ("ord_rejected", "acc_1", "000001.SZ", "buy", 100, 10.0, "rejected",
             "2024-01-08", "2024-01-08T09:01:00"),
        ],
    )
    conn.commit()
    conn.close()
    return path


def _rows(path) -> dict[str, dict]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return {r["order_id"]: dict(r) for r in conn.execute("SELECT * FROM paper_order")}
    finally:
        conn.close()


def test_migrate_filled_and_pending(legacy_db):
    conn = connect(legacy_db)
    conn.close()

    rows = _rows(legacy_db)
    filled = rows["ord_filled"]
    assert filled["order_date"] == "2024-01-02"
    assert filled["fill_date"] == "2024-01-03"
    assert "trade_date" not in filled

    pending = rows["ord_pending"]
    assert pending["order_date"] == "2024-01-04"
    assert pending["fill_date"] is None

    bad = rows["ord_bad_created"]
    assert bad["order_date"] is None
    assert bad["fill_date"] == "2024-01-05"

    rejected = rows["ord_rejected"]
    assert rejected["order_date"] == "2024-01-08"
    assert rejected["fill_date"] is None


def test_migrate_is_idempotent(legacy_db):
    conn = sqlite3.connect(legacy_db)
    try:
        assert migrate_order_dates(conn) is True
        conn.commit()
        assert migrate_order_dates(conn) is False
        conn.commit()
    finally:
        conn.close()
    rows = _rows(legacy_db)
    assert rows["ord_filled"]["order_date"] == "2024-01-02"
    assert rows["ord_filled"]["fill_date"] == "2024-01-03"


def test_migrate_keeps_existing_split_columns(legacy_db):
    """部分迁移库（trade_date + order_date/fill_date 并存）保留已有值。"""
    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute("ALTER TABLE paper_order ADD COLUMN order_date DATE")
        conn.execute("ALTER TABLE paper_order ADD COLUMN fill_date DATE")
        conn.execute(
            "UPDATE paper_order SET order_date='2024-01-02', fill_date='2024-01-03'"
            " WHERE order_id='ord_filled'"
        )
        conn.commit()
        assert migrate_order_dates(conn) is True
        conn.commit()
    finally:
        conn.close()
    rows = _rows(legacy_db)
    assert rows["ord_filled"]["order_date"] == "2024-01-02"
    assert rows["ord_filled"]["fill_date"] == "2024-01-03"
