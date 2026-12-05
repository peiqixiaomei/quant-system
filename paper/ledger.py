"""模拟盘账本：按契约三表读写账户/委托/持仓。

契约表（`contracts/db-schema.sql`）：

- `paper_account(account_id, name, cash, created_at)`
- `paper_order(order_id, account_id, code, side, qty, price, status,
  order_date, fill_date, created_at)`
- `paper_position(account_id, code, qty, avg_cost)`

契约没有「成交价/成交量/成交日/费用/拒单原因」等列，因此本模块的口径是：

- `paper_order.order_date`：**决策日**（下单日），永不改写。
- `paper_order.fill_date`：**成交日**；`pending`/`rejected` 时为 NULL。
- `paper_order.price`：`pending` 时是**委托价**；成交后改写为**成交价**。
- `paper_order.qty`：成交后改写为**实际成交量**（撮合可能因现金/成交量约束缩量）。
- 费用不落库：按 `engine.matcher.FeeModel` 从成交额**确定性重算**（同一份费用规则，
  不复制）。
- 拒单原因不落库（契约无字段），由 `paper.broker` 的返回值携带。
- `paper_account.cash` 只存**当前现金**，契约无 `initial_cash` 列；完整重放校验需
  调用方传入初始资金（见 `paper.verify`）。

金额一律按分（2 位小数）取整，与 `engine.portfolio` 保持一致。
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime

from engine.matcher import FeeModel

ROUND_TOL = 0.01


class LedgerError(ValueError):
    """账本操作违反约束（余额不足、可卖不足、状态非法等）。"""


def _round2(x: float) -> float:
    return round(x + 0.0, 2)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def fee_total(side: str, qty: int, price: float, fees: FeeModel | None = None) -> float:
    """按撮合同一份 FeeModel 重算单笔费用总额。"""
    notional = _round2(qty * price)
    return (fees or FeeModel()).total(side, notional)


class Ledger:
    """一个业务库连接上的账本读写。调用方负责事务与连接生命周期。"""

    def __init__(self, conn: sqlite3.Connection, fees: FeeModel | None = None):
        self.conn = conn
        self.fees = fees or FeeModel()

    # ------------------------------------------------------------ 账户
    def create_account(self, name: str, cash: float) -> str:
        if cash < 0:
            raise LedgerError(f"初始资金不能为负: {cash}")
        account_id = _new_id("acc")
        self.conn.execute(
            "INSERT INTO paper_account(account_id, name, cash, created_at)"
            " VALUES(?,?,?,?)",
            (account_id, name, _round2(float(cash)), _now()),
        )
        self.conn.commit()
        return account_id

    def account(self, account_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT account_id, name, cash, created_at FROM paper_account"
            " WHERE account_id=?",
            (account_id,),
        ).fetchone()
        return dict(row) if row else None

    def cash(self, account_id: str) -> float:
        acc = self.account(account_id)
        if acc is None:
            raise LedgerError(f"账户不存在: {account_id}")
        return float(acc["cash"])

    # ------------------------------------------------------------ 委托
    def submit_order(self, account_id: str, code: str, side: str, qty: int,
                     price: float, trade_date: str) -> str:
        if self.account(account_id) is None:
            raise LedgerError(f"账户不存在: {account_id}")
        if side not in ("buy", "sell"):
            raise LedgerError(f"非法方向: {side}")
        if int(qty) <= 0:
            raise LedgerError(f"数量必须为正: {qty}")
        if price < 0:
            raise LedgerError(f"价格不能为负: {price}")
        order_id = _new_id("ord")
        self.conn.execute(
            "INSERT INTO paper_order(order_id, account_id, code, side, qty, price,"
            " status, order_date, fill_date, created_at) VALUES(?,?,?,?,?,?,?,?,NULL,?)",
            (order_id, account_id, code, side, int(qty), float(price), "pending",
             str(trade_date)[:10], _now()),
        )
        self.conn.commit()
        return order_id

    def order(self, order_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT order_id, account_id, code, side, qty, price, status,"
            " order_date, fill_date, created_at FROM paper_order WHERE order_id=?",
            (order_id,),
        ).fetchone()
        return dict(row) if row else None

    def pending_orders(self, account_id: str, exec_date: str) -> list[dict]:
        """委托日严格早于 exec_date 的待成交委托（T+1）。"""
        rows = self.conn.execute(
            "SELECT order_id, account_id, code, side, qty, price, status,"
            " order_date, fill_date, created_at FROM paper_order"
            " WHERE account_id=? AND status='pending' AND order_date < ?"
            " ORDER BY created_at, rowid",
            (account_id, str(exec_date)[:10]),
        ).fetchall()
        return [dict(r) for r in rows]

    def orders(self, account_id: str, status: str | None = None) -> list[dict]:
        sql = ("SELECT order_id, account_id, code, side, qty, price, status,"
               " order_date, fill_date, created_at FROM paper_order WHERE account_id=?")
        args: list = [account_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY created_at, rowid"
        return [dict(r) for r in self.conn.execute(sql, tuple(args)).fetchall()]

    # ------------------------------------------------------------ 成交
    def fill_order(self, order_id: str, fill_price: float, fill_date: str,
                   fees: dict | float | None = None, qty: int | None = None) -> dict:
        """把一笔 pending 委托置为 filled，并同步持仓与现金。

        `qty` 缺省用委托数量；撮合缩量时由 broker 传入实际成交量。
        `fees` 可传 matcher 的 breakdown dict 或总额；缺省按 FeeModel 重算。
        """
        order = self.order(order_id)
        if order is None:
            raise LedgerError(f"委托不存在: {order_id}")
        if order["status"] != "pending":
            raise LedgerError(f"委托状态非 pending: {order['status']}")
        if fill_price <= 0:
            raise LedgerError(f"成交价必须为正: {fill_price}")
        fill_qty = int(order["qty"] if qty is None else qty)
        if fill_qty <= 0:
            raise LedgerError(f"成交量必须为正: {fill_qty}")
        if fill_qty > int(order["qty"]):
            raise LedgerError(f"成交量超过委托量: {fill_qty}>{order['qty']}")

        account_id = order["account_id"]
        code = order["code"]
        side = order["side"]
        fill_date = str(fill_date)[:10]
        fee = self._fee_amount(side, fill_qty, fill_price, fees)
        notional = _round2(fill_qty * fill_price)

        if side == "buy":
            total = _round2(notional + fee)
            cash = self.cash(account_id)
            if total > cash + 1e-6:
                raise LedgerError(f"现金不足: need={total} cash={cash}")
            self.conn.execute(
                "UPDATE paper_account SET cash=? WHERE account_id=?",
                (_round2(cash - total), account_id),
            )
            pos = self._position_row(account_id, code)
            old_qty = int(pos["qty"]) if pos else 0
            old_cost = float(pos["avg_cost"]) if pos else 0.0
            new_qty = old_qty + fill_qty
            new_cost = (old_cost * old_qty + total) / new_qty
            self._upsert_position(account_id, code, new_qty, new_cost)
        else:
            available = self.available_to_sell(account_id, code, fill_date,
                                               exclude_order_id=order_id)
            if fill_qty > available:
                raise LedgerError(
                    f"可卖不足（T+1）: {code} sell={fill_qty} available={available}")
            proceeds = _round2(notional - fee)
            cash = self.cash(account_id)
            self.conn.execute(
                "UPDATE paper_account SET cash=? WHERE account_id=?",
                (_round2(cash + proceeds), account_id),
            )
            pos = self._position_row(account_id, code)
            new_qty = int(pos["qty"]) - fill_qty
            if new_qty < 0:
                raise LedgerError(f"持仓不足: {code} qty={pos['qty']} sell={fill_qty}")
            if new_qty == 0:
                self.conn.execute(
                    "DELETE FROM paper_position WHERE account_id=? AND code=?",
                    (account_id, code),
                )
            else:
                self.conn.execute(
                    "UPDATE paper_position SET qty=? WHERE account_id=? AND code=?",
                    (new_qty, account_id, code),
                )

        # 成交价存全精度：滑点后的价（如 10.48524）四舍五入到分会让现金重放对不上。
        self.conn.execute(
            "UPDATE paper_order SET status='filled', qty=?, price=?, fill_date=?"
            " WHERE order_id=?",
            (fill_qty, float(fill_price), fill_date, order_id),
        )
        self.conn.commit()
        return {
            "order_id": order_id, "account_id": account_id, "code": code,
            "side": side, "qty": fill_qty, "price": round(float(fill_price), 4),
            "order_date": order["order_date"], "fill_date": fill_date,
            "notional": notional, "fees": fee,
            "cash": self.cash(account_id),
        }

    def reject_order(self, order_id: str, reason: str = "") -> None:
        order = self.order(order_id)
        if order is None:
            raise LedgerError(f"委托不存在: {order_id}")
        if order["status"] != "pending":
            raise LedgerError(f"委托状态非 pending: {order['status']}")
        self.conn.execute(
            "UPDATE paper_order SET status='rejected' WHERE order_id=?", (order_id,)
        )
        self.conn.commit()

    # ------------------------------------------------------------ 持仓
    def _position_row(self, account_id: str, code: str) -> dict | None:
        row = self.conn.execute(
            "SELECT account_id, code, qty, avg_cost FROM paper_position"
            " WHERE account_id=? AND code=?",
            (account_id, code),
        ).fetchone()
        return dict(row) if row else None

    def _upsert_position(self, account_id: str, code: str, qty: int,
                         avg_cost: float) -> None:
        self.conn.execute(
            "INSERT INTO paper_position(account_id, code, qty, avg_cost)"
            " VALUES(?,?,?,?) ON CONFLICT(account_id, code)"
            " DO UPDATE SET qty=excluded.qty, avg_cost=excluded.avg_cost",
            (account_id, code, int(qty), float(avg_cost)),
        )

    def positions(self, account_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT account_id, code, qty, avg_cost FROM paper_position"
            " WHERE account_id=? ORDER BY code",
            (account_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def bought_on(self, account_id: str, code: str, date: str) -> int:
        """某日已成交买入量（用于 T+1 可卖判定）。"""
        row = self.conn.execute(
            "SELECT COALESCE(SUM(qty), 0) AS q FROM paper_order"
            " WHERE account_id=? AND code=? AND side='buy' AND status='filled'"
            " AND fill_date=?",
            (account_id, code, str(date)[:10]),
        ).fetchone()
        return int(row["q"] or 0)

    def available_to_sell(self, account_id: str, code: str, date: str,
                          exclude_order_id: str | None = None) -> int:
        """T+1 可卖量 = 持仓 - 当日已买入。"""
        pos = self._position_row(account_id, code)
        held = int(pos["qty"]) if pos else 0
        bought = self.bought_on(account_id, code, date)
        if exclude_order_id:  # 当前这笔卖单自身不算买入，仅作语义清晰
            pass
        return max(0, held - bought)

    # ------------------------------------------------------------ P·L
    def pnl(self, account_id: str, as_of_date: str, closes: dict[str, float]) -> dict:
        """按 as_of_date 收盘价计算 P·L。

        - 持仓市值 = Σ 数量 × 当日收盘（前复权）。
        - 浮动盈亏 = Σ (收盘 - 成本) × 数量，成本为 `paper_position.avg_cost`（含买入费用）。
        - 已实现盈亏按**先进先出**，从已成交委托重放；费用按 FeeModel 重算。
        - 总资产 = 现金 + 持仓市值。
        缺收盘价的持仓退回收盘=成本（不臆造行情），并在 `missing_closes` 中列出。
        """
        acc = self.account(account_id)
        if acc is None:
            raise LedgerError(f"账户不存在: {account_id}")
        as_of = str(as_of_date)[:10]
        cash = float(acc["cash"])
        rows = self.positions(account_id)
        missing: list[str] = []
        market_value = 0.0
        unrealized = 0.0
        detail = []
        for p in rows:
            code = p["code"]
            qty = int(p["qty"])
            cost = float(p["avg_cost"])
            close = closes.get(code)
            if close is None:
                missing.append(code)
                close = cost
            close = float(close)
            mv = _round2(qty * close)
            up = _round2((close - cost) * qty)
            market_value = _round2(market_value + mv)
            unrealized = _round2(unrealized + up)
            detail.append({
                "code": code, "qty": qty, "avg_cost": round(cost, 4),
                "close": round(close, 4), "market_value": mv,
                "unrealized_pnl": up,
            })
        realized = self.fifo_realized(account_id, as_of)
        total_assets = _round2(cash + market_value)
        return {
            "account_id": account_id, "as_of": as_of,
            "cash": _round2(cash),
            "market_value": market_value,
            "total_assets": total_assets,
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "total_pnl": _round2(realized + unrealized),
            "positions": detail,
            "missing_closes": missing,
        }

    def fifo_realized(self, account_id: str, as_of_date: str | None = None) -> float:
        """先进先出已实现盈亏（含费用）。按成交日 + 插入顺序重放。"""
        sql = ("SELECT order_id, code, side, qty, price, fill_date FROM paper_order"
               " WHERE account_id=? AND status='filled'")
        args: list = [account_id]
        if as_of_date:
            sql += " AND fill_date<=?"
            args.append(str(as_of_date)[:10])
        sql += " ORDER BY fill_date, created_at, rowid"
        rows = self.conn.execute(sql, tuple(args)).fetchall()
        lots: dict[str, list[list[float]]] = {}
        realized = 0.0
        for r in rows:
            code, side, qty, price = r["code"], r["side"], int(r["qty"]), float(r["price"])
            notional = _round2(qty * price)
            fee = self._fee_amount(side, qty, price, None)
            if side == "buy":
                unit = (notional + fee) / qty
                lots.setdefault(code, []).append([qty, unit])
                continue
            remaining = qty
            cost = 0.0
            queue = lots.get(code, [])
            while remaining > 0 and queue:
                lot = queue[0]
                take = min(remaining, lot[0])
                cost += take * lot[1]
                lot[0] -= take
                remaining -= take
                if lot[0] <= 0:
                    queue.pop(0)
            if remaining > 0:
                # 历史成交不自洽（卖超）；按剩余按成本 0 计，交由 verify 报错
                cost += 0.0
            proceeds = qty * price - fee
            realized += proceeds - cost
        return _round2(realized)

    # ------------------------------------------------------------ 内部
    def _fee_amount(self, side: str, qty: int, price: float,
                    fees: dict | float | None) -> float:
        if fees is None:
            return fee_total(side, qty, price, self.fees)
        if isinstance(fees, dict):
            return _round2(float(fees.get("total", 0.0)))
        return _round2(float(fees))
