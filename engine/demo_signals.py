"""验收用确定性假信号（**不是信号定义**，B2 的信号在 signals/ 仓）。

用途：给撮合内核与 walkforward 提供可复现的输入，验证 T+1 / 涨跌停 / 费用 / 滑点。
所有信号只用 `DataAccess`（as_of 绑定决策日），因此天然无未来函数。

- `demo_rotation`：按截至 T 日的 N 日动量给全市场打分，取多头方向。
  轮换频率由引擎的 `rebalance_every` 控制（默认 20 日）。
- `demo_equal`：固定持有代码表里前 N 只（按代码升序），用于纯费用/滑点测试。
"""
from __future__ import annotations

from engine.data import DataAccess
from engine.signals import SignalRow


class DemoRotationSignal:
    """N 日动量打分（只用 T 日及以前）。score 归一到 0..1，方向恒为 1。"""

    def __init__(self, lookback: int = 20, min_history: int = 20):
        self.lookback = lookback
        self.min_history = min_history

    def generate(self, access: DataAccess, date: str) -> list[SignalRow]:
        rows: list[SignalRow] = []
        raw: list[tuple[str, float]] = []
        need = max(self.lookback, self.min_history) + 1
        for code in access.visible_codes(date):
            hist = access.history(code, date, need)
            if len(hist) < need:
                continue
            first, last = hist[0].close, hist[-1].close
            if first <= 0:
                continue
            raw.append((code, last / first - 1.0))
        if not raw:
            return rows
        raw.sort(key=lambda x: (-x[1], x[0]))
        n = len(raw)
        for rank, (code, _) in enumerate(raw):
            score = 1.0 if n == 1 else (n - 1 - rank) / (n - 1)
            rows.append(SignalRow(code=code, trade_date=date, direction=1,
                                  score=round(score, 8)))
        return rows


class DemoEqualSignal:
    """固定持有给定代码表（按代码升序取前 N）。"""

    def __init__(self, codes: list[str], top_n: int = 5):
        self.codes = sorted(codes)
        self.top_n = top_n

    def generate(self, access: DataAccess, date: str) -> list[SignalRow]:
        out = []
        for code in self.codes:
            if len(out) >= self.top_n:
                break
            if access.get(code, date) is None:
                continue
            out.append(SignalRow(code=code, trade_date=date, direction=1,
                                 score=1.0 - len(out) * 1e-3))
        return out
