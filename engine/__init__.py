"""T6 回测撮合内核（B3）。

模块边界（见 ARCHITECTURE.md）：
- 本包只做「撮合 + 绩效 + walkforward + 防前视」，**不定义信号**。
- 信号输入统一为 `(code, trade_date, direction, score)` 表。
- 回测与模拟盘共用 `matcher.Matcher` / `portfolio.Portfolio` / `matcher.FeeModel`。

防前视三道闸：
1. `data.DataStore` 载入时校验每行 `as_of` 日期不得晚于 `trade_date`；
2. `data.DataAccess` 带 `as_of` 上界，读取晚于决策日的数据直接抛 `FutureDataError`；
3. `signals.validate_signal_rows` 拒绝信号里晚于决策日的行。
"""
from engine.data import Bar, DataAccess, DataStore, FutureDataError
from engine.matcher import FeeModel, Fill, Matcher, Order, RejectedError
from engine.portfolio import Portfolio, Position
from engine.calendar import TradingCalendar

__all__ = [
    "Bar", "DataAccess", "DataStore", "FutureDataError",
    "FeeModel", "Fill", "Matcher", "Order", "RejectedError",
    "Portfolio", "Position", "TradingCalendar",
]
