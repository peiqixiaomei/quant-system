"""信号消费层（不定义信号，只校验与消费 B2 的输出）。

信号契约（contracts/signal-spec.md）：
    (code, trade_date, direction, score)
    direction: -1 空 / 0 中性 / 1 多；score: 0..1

本模块负责：
- `SignalRow` 数据类 + `validate_signal_rows` 防前视校验；
- `select_targets` 把信号转成等权目标持仓；
- `SignalSource` 协议，回测与模拟盘都只依赖它。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol, Sequence

from engine.data import DataAccess, FutureDataError


@dataclass(frozen=True)
class SignalRow:
    code: str
    trade_date: str
    direction: int
    score: float = 0.0

    def __post_init__(self) -> None:
        if self.direction not in (-1, 0, 1):
            raise ValueError(f"direction 必须是 -1/0/1: {self.direction}")


class SignalSource(Protocol):
    def generate(self, access: DataAccess, date: str) -> list[SignalRow]:
        """在 date 收盘后生成信号；access.as_of 必须等于 date。"""
        ...


def validate_signal_rows(rows: Iterable[SignalRow], as_of: str) -> list[SignalRow]:
    """拒绝任何 trade_date 晚于决策时点的信号（防未来函数第三道闸）。"""
    as_of = str(as_of)[:10]
    out: list[SignalRow] = []
    for row in rows:
        d = str(row.trade_date)[:10]
        if d > as_of:
            raise FutureDataError(
                f"信号 {row.code} trade_date={d} 晚于决策时点 {as_of}：信号偷看了未来"
            )
        if not 0.0 <= float(row.score) <= 1.0:
            raise ValueError(f"score 超出 [0,1]: {row.score} ({row.code} {d})")
        out.append(row)
    return out


def select_targets(rows: Sequence[SignalRow], top_n: int) -> list[str]:
    """direction==1 的按 score 降序取前 top_n；同分按代码升序，保证确定性。"""
    longs = [r for r in rows if r.direction == 1]
    longs.sort(key=lambda r: (-r.score, r.code))
    return [r.code for r in longs[:top_n]]


class StaticSignalSource:
    """固定信号表：{date: [SignalRow, ...]}。用于测试与确定性回放。"""

    def __init__(self, table: dict[str, list[SignalRow]]):
        self.table = {str(k)[:10]: list(v) for k, v in table.items()}

    def generate(self, access: DataAccess, date: str) -> list[SignalRow]:
        date = str(date)[:10]
        if date > access.as_of:
            raise FutureDataError(f"generate({date}) 晚于 as_of={access.as_of}")
        return validate_signal_rows(self.table.get(date, []), date)
