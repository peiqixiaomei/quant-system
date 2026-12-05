"""账本自洽校验。

三条硬校验：

1. 现金 + 持仓市值 = 总资产（误差 < 0.01）。
2. 每笔已成交委托都能对上持仓变动（重放成交 → 期末持仓 = 表内持仓）。
3. 持仓数量与所有成交净额一致（逐票买量 - 卖量 = 表内数量）。

另做：
4. 现金重放：`初始资金 + Σ(卖出净额) - Σ(买入总额) = 当前现金`（需要初始资金）。
5. 每笔成交费用按 FeeModel 重算，成交额为正、方向合法、无超卖。

契约 `paper_account` 没有 `initial_cash` 列，因此第 4 条只有在调用方传入
`initial_cash` 时才校验；否则跳过并在报告里标注 `skipped`。

用法::

    python -m paper.verify --db data/paper.db --account acc_xxx --as-of 2026-12-04
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from paper.ledger import Ledger, fee_total
from paper.store import connect

TOL = 0.01


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class Report:
    account_id: str
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def add(self, name: str, ok: bool, detail: str) -> None:
        self.checks.append(Check(name, ok, detail))

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id,
            "ok": self.ok,
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail}
                       for c in self.checks],
        }

    def render(self) -> str:
        lines = [f"账本校验 account={self.account_id}  {'PASS' if self.ok else 'FAIL'}"]
        for c in self.checks:
            lines.append(f"  [{'ok' if c.ok else 'FAIL'}] {c.name}: {c.detail}")
        return "\n".join(lines)


def verify_account(ledger: Ledger, account_id: str, as_of_date: str,
                   closes: dict[str, float],
                   initial_cash: float | None = None) -> Report:
    rep = Report(account_id=account_id)
    acc = ledger.account(account_id)
    if acc is None:
        rep.add("账户存在", False, f"账户不存在: {account_id}")
        return rep
    rep.add("账户存在", True, f"name={acc['name']} cash={acc['cash']:.2f}")

    orders = ledger.orders(account_id)
    filled = [o for o in orders if o["status"] == "filled"]
    positions = {p["code"]: p for p in ledger.positions(account_id)}

    # ---- 1. 总资产恒等式
    pnl = ledger.pnl(account_id, as_of_date, closes)
    diff = abs(pnl["cash"] + pnl["market_value"] - pnl["total_assets"])
    rep.add("现金 + 市值 = 总资产", diff < TOL,
            f"{pnl['cash']:.2f} + {pnl['market_value']:.2f} = "
            f"{pnl['total_assets']:.2f}（差 {diff:.4f}）")
    if pnl["missing_closes"]:
        rep.add("收盘价齐全", False,
                f"缺收盘价按成本估值: {pnl['missing_closes']}")

    # ---- 2/3. 重放成交 → 期末持仓
    replay: dict[str, int] = {}
    oversold: list[str] = []
    for o in filled:
        code, qty = o["code"], int(o["qty"])
        delta = qty if o["side"] == "buy" else -qty
        replay[code] = replay.get(code, 0) + delta
        if o["side"] == "sell" and replay[code] < 0:
            oversold.append(f"{code}@{o['trade_date']}({o['order_id']})")
    replay = {c: q for c, q in replay.items() if q != 0}

    mismatch = []
    for code in sorted(set(replay) | set(positions)):
        want = replay.get(code, 0)
        got = int(positions[code]["qty"]) if code in positions else 0
        if want != got:
            mismatch.append(f"{code}: 成交净额={want} 表内={got}")
    rep.add("持仓 = 成交净额", not mismatch,
            "一致" if not mismatch else "; ".join(mismatch))

    # ---- 4. 每笔已成交委托对得上持仓变动（逐票累计口径）
    per_order_ok = not oversold
    rep.add("每笔成交可对上持仓变动", per_order_ok,
            f"{len(filled)} 笔已成交" if per_order_ok
            else f"卖超: {'; '.join(oversold)}")

    # ---- 5. 成交字段合法 + 费用可重算
    bad: list[str] = []
    for o in filled:
        if int(o["qty"]) <= 0 or float(o["price"]) <= 0:
            bad.append(f"{o['order_id']}: qty={o['qty']} price={o['price']}")
            continue
        if o["side"] not in ("buy", "sell"):
            bad.append(f"{o['order_id']}: side={o['side']}")
        if fee_total(o["side"], int(o["qty"]), float(o["price"])) < 0:
            bad.append(f"{o['order_id']}: 费用为负")
    rep.add("成交字段合法", not bad, "全部合法" if not bad else "; ".join(bad))

    # ---- 6. 现金重放（需初始资金）
    if initial_cash is None:
        rep.add("现金重放", True, "skipped（未提供初始资金；契约无 initial_cash 列）")
    else:
        cash = float(initial_cash)
        for o in filled:
            qty, price = int(o["qty"]), float(o["price"])
            notional = round(qty * price + 0.0, 2)   # 与 ledger 同一取整口径
            fee = fee_total(o["side"], qty, price)
            if o["side"] == "buy":
                cash -= notional + fee
            else:
                cash += notional - fee
        d = abs(round(cash, 2) - float(acc["cash"]))
        rep.add("现金重放", d < TOL,
                f"重放={round(cash, 2):.2f} 账本={float(acc['cash']):.2f}（差 {d:.4f}）")

    return rep


def _closes_from_db(store_db: str, codes: list[str], date: str) -> dict[str, float]:
    import sqlite3
    conn = sqlite3.connect(f"file:{Path(store_db).as_posix()}?mode=ro", uri=True)
    try:
        out: dict[str, float] = {}
        for code in codes:
            row = conn.execute(
                "SELECT close FROM stock_daily WHERE code=? AND trade_date<=?"
                " AND close IS NOT NULL ORDER BY trade_date DESC LIMIT 1",
                (code, date),
            ).fetchone()
            if row is not None:
                out[code] = float(row[0])
        return out
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="paper.verify", description="模拟盘账本自洽校验")
    p.add_argument("--db", default=None, help="业务库路径，默认 data/paper.db")
    p.add_argument("--account", required=True)
    p.add_argument("--as-of", dest="as_of", required=True)
    p.add_argument("--market-db", default=None, help="行情库，用于取收盘价")
    p.add_argument("--initial-cash", type=float, default=None)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    conn = connect(args.db)
    try:
        ledger = Ledger(conn)
        codes = [x["code"] for x in ledger.positions(args.account)]
        closes: dict[str, float] = {}
        if args.market_db:
            closes = _closes_from_db(args.market_db, codes, args.as_of)
        rep = verify_account(ledger, args.account, args.as_of, closes,
                             initial_cash=args.initial_cash)
    finally:
        conn.close()

    if args.json:
        print(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(rep.render())
    return 0 if rep.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
