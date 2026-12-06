"""信号注册表。

用法::

    from signals.registry import get, all_signals, register
    sig = get("longtou_shouyin")
"""
from __future__ import annotations

from signals.base import Signal, SignalError
from signals.bottom_six import BottomSix
from signals.longtou_shouyin import LongtouShouyin
from signals.rotation_five import RotationFive
from signals.xunlong import Xunlong
from signals.yiyang_chuansixian import YiyangChuansixian

_REGISTRY: dict[str, Signal] = {}


def register(signal: Signal) -> Signal:
    """注册信号；重复 id 或声明非法直接报错（不静默覆盖）。"""
    signal.validate_declarations()
    if signal.id in _REGISTRY:
        raise SignalError(f"信号 id 重复: {signal.id}")
    _REGISTRY[signal.id] = signal
    return signal


def get(signal_id: str) -> Signal:
    if signal_id not in _REGISTRY:
        raise KeyError(
            f"未知信号 {signal_id!r}，可用: {sorted(_REGISTRY)}"
        )
    return _REGISTRY[signal_id]


def all_signals() -> dict[str, Signal]:
    return dict(_REGISTRY)


def describe_all() -> list[dict]:
    return [s.describe() for s in _REGISTRY.values()]


# 内置信号
register(LongtouShouyin())
register(BottomSix())
register(YiyangChuansixian())
register(Xunlong())
register(RotationFive())
