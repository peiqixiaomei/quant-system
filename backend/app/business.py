"""业务库（SQLite）访问：paper_* / backtest_run。

行情库与业务库分离（见 ARCHITECTURE.md）：行情走 `db.py`（DuckDB/SQLite），
模拟盘账本与回测记录走 `contracts/db-schema.sql` 的 business 表，落在
`paper.store` 管理的 SQLite 库（`QUANT_BUSINESS_DB`，默认 `data/paper.db`）。

这里只做「后端路由 → paper 内核」的薄适配，账本逻辑全部在 `paper/`。
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paper.ledger import Ledger, fee_total  # noqa: E402
from paper.store import connect  # noqa: E402


class UnknownAccount(KeyError):
    pass


class RunNotFound(KeyError):
    pass


def _account_detail(conn, account_id: str) -> dict:
    ledger = Ledger(conn)
    acc = ledger.account(account_id)
    if acc is None:
        raise UnknownAccount(account_id)
    orders = ledger.orders(account_id)
    return {
        "account": acc,
        "orders": orders,
        "trades": [o for o in orders if o["status"] == "filled"],
        "positions": ledger.positions(account_id),
    }


def account_orders(account_id: str, db_path: str | Path | None = None) -> dict:
    conn = connect(db_path)
    try:
        return _account_detail(conn, account_id)
    finally:
        conn.close()


def account_codes(account_id: str, db_path: str | Path | None = None) -> list[str]:
    """账户持仓代码；未知账户抛 UnknownAccount。"""
    conn = connect(db_path)
    try:
        ledger = Ledger(conn)
        if ledger.account(account_id) is None:
            raise UnknownAccount(account_id)
        return [p["code"] for p in ledger.positions(account_id)]
    finally:
        conn.close()


def account_pnl(account_id: str, as_of_date: str, closes: dict[str, float],
                db_path: str | Path | None = None) -> dict:
    """按 paper_ledger 的成交/持仓 + 收盘价重算 P·L（不估算）。

    总收益率分母是账户投入本金：当前现金 + 全部买入净流出 - 全部卖出净流入，
    即按成交现金流反推的 initial cash（契约无 initial_cash 列）。
    已实现盈亏按 FIFO 从成交重放，与剩余持仓的 avg_cost 口径不同，故用
    总资产/本金-1 而非 total_pnl/本金，避免 FIFO 与移动加权平均混用。
    """
    conn = connect(db_path)
    try:
        ledger = Ledger(conn)
        if ledger.account(account_id) is None:
            raise UnknownAccount(account_id)
        pnl = ledger.pnl(account_id, as_of_date, closes)
        filled = [o for o in ledger.orders(account_id) if o["status"] == "filled"]
        initial_cash = float(pnl["cash"])
        for o in filled:
            qty, price = int(o["qty"]), float(o["price"])
            notional = round(qty * price, 2)
            fee = fee_total(o["side"], qty, price)
            initial_cash += notional + fee if o["side"] == "buy" else -(notional - fee)
        initial_cash = round(initial_cash, 2)
        total_assets = float(pnl["total_assets"])
        # FIFO 已实现与移动加权平均持仓成本是两套口径；总额统一按现金流重算，
        # 避免同一响应里 realized+unrealized 与 total_assets 对不上。
        # 用响应里已取整到 4 位的浮盈反推，保证前端拿到的字段自身能对上。
        realized = round(
            total_assets - initial_cash - float(pnl["unrealized_pnl"]), 2
        )
        pnl["initial_cash"] = initial_cash
        pnl["realized_pnl"] = realized
        pnl["total_pnl"] = round(realized + float(pnl["unrealized_pnl"]), 2)
        pnl["total_return"] = (
            round(total_assets / initial_cash - 1.0, 6) if initial_cash > 0 else 0.0
        )
        return pnl
    finally:
        conn.close()


def create_backtest_run(signal_id: str, params: dict, data_version: str,
                        metrics: dict, db_path: str | Path | None = None) -> dict:
    """把已算好的 metrics 落 `backtest_run`，不真正跑回测。

    metrics 的结构与 `engine.report` 的 run.json（`metrics` 字段）一致；本接口只
    做持久化与查询，回测在 CLI 跑（见 `engine/docs/backtest-report.md`）。
    """
    run_id = f"run_{uuid.uuid4().hex}"
    created_at = datetime.now().isoformat(timespec="seconds")
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO backtest_run(run_id, signal_id, params_json, data_version,"
            " metrics_json, created_at) VALUES(?,?,?,?,?,?)",
            (run_id, signal_id, json.dumps(params, ensure_ascii=False),
             data_version, json.dumps(metrics, ensure_ascii=False), created_at),
        )
        conn.commit()
        return get_backtest_run(run_id, db_path=db_path, _conn=conn)
    finally:
        conn.close()


def get_backtest_run(run_id: str, db_path: str | Path | None = None,
                     _conn=None) -> dict:
    conn = _conn or connect(db_path)
    try:
        row = conn.execute(
            "SELECT run_id, signal_id, params_json, data_version, metrics_json,"
            " created_at FROM backtest_run WHERE run_id=?",
            (run_id,),
        ).fetchone()
        if row is None:
            raise RunNotFound(run_id)
        return {
            "run_id": row["run_id"],
            "signal_id": row["signal_id"],
            "params": json.loads(row["params_json"]) if row["params_json"] else {},
            "data_version": row["data_version"],
            "metrics": json.loads(row["metrics_json"]) if row["metrics_json"] else {},
            "created_at": row["created_at"],
        }
    finally:
        if _conn is None:
            conn.close()
