"""端到端演示：建账户 → 下单 → 撮合 → 成交 → 持仓 → 卖出 → P·L → 校验。

用真实行情库（只读）取 T+1 开盘价与收盘价，业务库写临时文件，不落任何 .db 到仓库。

    python -m paper.demo --market-db <quant.db> --business-db <tmp/paper-demo.db>
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from paper.broker import Broker
from paper.ledger import Ledger
from paper.store import connect
from paper.verify import verify_account

CODE = "600000.SH"


def _closes(db: str, code: str, date: str) -> dict[str, float]:
    """code -> date 当日或之前最近收盘价（前复权），供 P·L 估值。"""
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT close FROM stock_daily WHERE code=? AND trade_date<=?"
            " AND close IS NOT NULL ORDER BY trade_date DESC LIMIT 1",
            (code, date),
        ).fetchone()
        return {code: float(row[0])} if row else {}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="paper.demo", description="模拟盘账本端到端演示")
    p.add_argument("--market-db", required=True)
    p.add_argument("--business-db", required=True)
    p.add_argument("--signal-date", default="2026-11-27", help="买入决策日（收盘后）")
    p.add_argument("--sell-signal-date", default="2026-12-02", help="卖出决策日")
    p.add_argument("--cash", type=float, default=100_000.0)
    args = p.parse_args(argv)

    path = Path(args.business_db)
    if path.exists():
        path.unlink()
    store = DataStore.from_db(args.market_db)
    dates = list(store.dates_by_code[CODE])
    i_buy = dates.index(args.signal_date)
    exec_buy = dates[i_buy + 1]
    i_sell = dates.index(args.sell_signal_date)
    exec_sell = dates[i_sell + 1]

    conn = connect(path)
    try:
        ledger = Ledger(conn)
        broker = Broker(ledger, Matcher(fees=FeeModel(), slippage_bps=5.0))
        acc = ledger.create_account("演示账户", args.cash)
        print(f"# 账户 {acc} 初始现金 {args.cash:.2f}")

        # ---- 1. T 日收盘后下买单，T+1 开盘成交
        buy_id = ledger.submit_order(acc, CODE, "buy", 1000,
                                     store.bar(CODE, args.signal_date).close,
                                     args.signal_date)
        r1 = broker.settle(acc, exec_buy, store.access(exec_buy))
        print(f"\n# 买入委托 {buy_id}（决策日 {args.signal_date}，"
              f"决策日收盘 {store.bar(CODE, args.signal_date).close:.4f}）")
        print(f"# T+1 撮合日 {exec_buy}，开盘 {store.bar(CODE, exec_buy).open:.4f}")
        print(json.dumps(r1.to_dict(), ensure_ascii=False, indent=2))

        # ---- 2. 持仓 + 收盘估值（浮动盈亏）
        print(f"\n# 持仓（{exec_buy} 收盘估值）")
        print(json.dumps(ledger.positions(acc), ensure_ascii=False, indent=2))
        pnl_hold = ledger.pnl(acc, exec_buy, _closes(args.market_db, CODE, exec_buy))
        print(json.dumps(pnl_hold, ensure_ascii=False, indent=2))

        # ---- 3. 卖出
        sell_id = ledger.submit_order(acc, CODE, "sell", 1000,
                                      store.bar(CODE, args.sell_signal_date).close,
                                      args.sell_signal_date)
        r2 = broker.settle(acc, exec_sell, store.access(exec_sell))
        print(f"\n# 卖出委托 {sell_id}（决策日 {args.sell_signal_date}）")
        print(json.dumps(r2.to_dict(), ensure_ascii=False, indent=2))

        # ---- 4. P·L（卖出后，持仓为空）
        pnl = ledger.pnl(acc, exec_sell, _closes(args.market_db, CODE, exec_sell))
        print("\n# P·L（卖出后）")
        print(json.dumps(pnl, ensure_ascii=False, indent=2))
        print(f"\n# 卖出后账户现金 {ledger.cash(acc):.2f}")

        # ---- 5. 自洽校验
        rep = verify_account(ledger, acc, exec_sell,
                             _closes(args.market_db, CODE, exec_sell),
                             initial_cash=args.cash)
        print("\n" + rep.render())
        return 0 if rep.ok else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
