"""模拟盘账本内核（B4 / M3）。

- `paper.ledger`：按 `contracts/db-schema.sql` 的 paper_account / paper_order /
  paper_position 三表读写，不私建表。
- `paper.broker`：把待成交委托交给 `engine.matcher.Matcher` 撮合，不复制撮合逻辑。
- `paper.verify`：账本自洽校验（现金/持仓/成交/P·L）。

口径见 `docs/paper-ledger.md`。
"""
from paper.broker import Broker, SettleResult
from paper.ledger import Ledger, LedgerError
from paper.store import connect, default_path

__all__ = ["Broker", "Ledger", "LedgerError", "SettleResult", "connect", "default_path"]
