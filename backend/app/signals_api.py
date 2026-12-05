"""信号接口适配层（T10）：读 `signals.registry`，复用 `signals.runner` 同一实现。

- 列表：直接取注册表 `describe()`，不硬编码清单。
- 运行：`signals.view.open_view` + `Signal.run`，与 CLI runner 完全同源。
- 取数：只读 canonical SQLite（`QUANT_SOURCE_DB`）；DuckDB 目标库不参与信号计算，
  因为 `signals.view` 只接受 sqlite3 连接。
- 只返回事实字段与 disclaimer，不做任何「可执行」包装。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # backend 不是包，signals 在仓库根
    sys.path.insert(0, str(ROOT))

from signals.base import SignalError  # noqa: E402
from signals.registry import describe_all, get  # noqa: E402
from signals.view import open_view  # noqa: E402

DISCLAIMER = "研究参考 · 不可执行 · 未回测"

# 契约 Signal 必填字段；describe() 另含 inputs/params/as_of_rule/output/sample_gate。
_LIST_FIELDS = ("id", "name", "status", "version", "params", "disclaimer")


def list_signals() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for desc in describe_all():
        item = {k: desc[k] for k in _LIST_FIELDS}
        item["disclaimer"] = DISCLAIMER  # 契约固定文案，不随注册表漂移
        out.append(item)
    return out


class UnknownSignal(KeyError):
    pass


def run_signal(
    signal_id: str,
    trade_date: str,
    overrides: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
    aux_db: str | Path | None = None,
) -> dict[str, Any]:
    """运行单个信号，返回 `RunResult.to_dict()`。

    库内无所需数据（如 `limit_up_pool` 为空）由信号自身返回 `status=no_data`
    与 `meta.reason`，此处原样透传，不抛 500。
    """
    try:
        sig = get(signal_id)
    except KeyError as exc:
        raise UnknownSignal(signal_id) from exc

    view = open_view(db_path, trade_date, aux_db=aux_db)
    try:
        run = sig.run(view, trade_date, overrides)
    finally:
        try:
            view.conn.close()
        except Exception:
            pass

    data = run.to_dict()
    data["disclaimer"] = DISCLAIMER
    return data


__all__ = ["DISCLAIMER", "SignalError", "UnknownSignal", "list_signals", "run_signal"]
