"""paper_order 日期拆分迁移：trade_date -> order_date + fill_date。

旧 schema 只有 `trade_date` 一列，且语义随状态变化：pending 时是决策日，
filled 后被改写为成交日。本迁移重建 `paper_order`，规则如下：

- filled：`fill_date = trade_date`；`order_date` 取 `created_at` 的日期。
  `created_at` 是委托落库时刻，是旧库唯一能近似决策日的字段；它必须不晚于
  `fill_date`，否则视为推不出，置 NULL（不臆造信号日）。
- pending / rejected：`order_date = trade_date`（原委托日），`fill_date = NULL`。
- 已有 `order_date` / `fill_date` 的部分迁移库：保留已有值，只补空值。

迁移幂等；`paper.store.connect()` 会自动调用，也可单独执行::

    python -m paper.migrations --db data/paper.db
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

_NEW_COLUMNS = (
    "order_id", "account_id", "code", "side", "qty", "price", "status",
    "order_date", "fill_date", "created_at",
)

_CREATE_NEW = """
CREATE TABLE paper_order_new (
  order_id TEXT PRIMARY KEY, account_id TEXT, code TEXT, side TEXT,
  qty INTEGER, price REAL, status TEXT, order_date DATE, fill_date DATE,
  created_at TIMESTAMP
)
"""


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info('{table}')")}


def _derived_order_date(has_order_date: bool, has_fill_date: bool) -> str:
    # filled 行：已有 order_date 优先；否则用 created_at 日期，且不得晚于成交日。
    derived = (
        "CASE WHEN date(created_at) IS NOT NULL AND date(created_at) <= trade_date"
        " THEN date(created_at) ELSE NULL END"
    )
    if not has_order_date:
        return f"CASE WHEN status='filled' THEN {derived} ELSE trade_date END"
    return (
        "COALESCE(order_date, CASE WHEN status='filled'"
        f" THEN {derived} ELSE trade_date END)"
    )


def _derived_fill_date(has_fill_date: bool) -> str:
    derived = "CASE WHEN status='filled' THEN trade_date ELSE NULL END"
    return f"COALESCE(fill_date, {derived})" if has_fill_date else derived


def migrate_order_dates(conn: sqlite3.Connection) -> bool:
    """就地迁移 paper_order。返回是否发生了重建。

    旧 schema（只有 trade_date）重建为 order_date/fill_date；
    新 schema 若还带 trade_date（契约与实现过渡期），只补列后丢弃旧列。
    """
    if not _columns(conn, "paper_order"):
        return False
    cols = _columns(conn, "paper_order")
    if "trade_date" not in cols:
        if "order_date" not in cols or "fill_date" not in cols:
            raise RuntimeError("paper_order 缺 order_date/fill_date 且无 trade_date 可迁移")
        return False

    has_order_date = "order_date" in cols
    has_fill_date = "fill_date" in cols
    order_expr = _derived_order_date(has_order_date, has_fill_date)
    fill_expr = _derived_fill_date(has_fill_date)
    select_cols = ", ".join(
        c if c not in ("order_date", "fill_date")
        else (order_expr if c == "order_date" else fill_expr)
        for c in _NEW_COLUMNS
    )

    conn.execute("DROP TABLE IF EXISTS paper_order_new")
    conn.execute(_CREATE_NEW)
    conn.execute(
        f"INSERT INTO paper_order_new({','.join(_NEW_COLUMNS)})"
        f" SELECT {select_cols} FROM paper_order"
    )
    conn.execute("DROP TABLE paper_order")
    conn.execute("ALTER TABLE paper_order_new RENAME TO paper_order")
    return True


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="paper.migrations", description="paper_order 日期迁移")
    p.add_argument("--db", required=True, help="业务库路径")
    args = p.parse_args(argv)
    path = Path(args.db)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        changed = migrate_order_dates(conn)
        conn.commit()
    finally:
        conn.close()
    print("migrated" if changed else "already current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
