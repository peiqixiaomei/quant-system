"""成本敏感性：滑点档位 × 佣金倍数，找出策略「死亡成本」。

``FeeModel`` 是 frozen dataclass，这里不修改它，而是按倍数构造新的费用模型：
- ``commission_bps`` 与 ``min_commission`` 同乘；
- 印花税/过户费保持不变（政策固定，不随券商佣金变化）。

策略回测由调用方注入 ``run`` 回调，便于单测用假数据、报告用真实 cohort。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable, Iterable

from engine.matcher import FeeModel, Matcher


def scale_fees(fees: FeeModel, multiplier: float) -> FeeModel:
    """按倍数放大佣金（含最低佣金），其余税/费不变。"""
    if multiplier <= 0:
        raise ValueError(f"multiplier 必须为正: {multiplier}")
    return replace(
        fees,
        commission_bps=fees.commission_bps * multiplier,
        min_commission=fees.min_commission * multiplier,
    )


def cost_scenarios(
    slippage_bps: Iterable[float] = (0, 5, 10, 20),
    commission_multiplier: Iterable[float] = (1, 2),
) -> list[dict]:
    """笛卡尔积，保持输入顺序，便于报告表格稳定。"""
    out = []
    for slip in slippage_bps:
        for mult in commission_multiplier:
            out.append(
                {
                    "slippage_bps": float(slip),
                    "commission_multiplier": float(mult),
                    "label": f"slip={float(slip):g}bps, comm×{float(mult):g}",
                }
            )
    return out


def cost_sensitivity(
    run: Callable[[Matcher], dict],
    *,
    fees: FeeModel | None = None,
    slippage_bps: Iterable[float] = (0, 5, 10, 20),
    commission_multiplier: Iterable[float] = (1, 2),
    base_slippage_bps: float = 5.0,
    base_commission_multiplier: float = 1.0,
    metric: str = "annual_return",
) -> dict:
    """逐档跑 ``run(matcher)``，返回成本表与死亡成本。

    ``run`` 必须返回至少含 ``metric`` 的 dict。死亡成本定义：从低到高第一档
    ``metric <= 0`` 的滑点；若都不为负则为 ``None``。

    成本基数不再写死：``base_slippage_bps`` / ``base_commission_multiplier``
    显式给出「基准档」，并原样回写到输出，报告据此标注。
    """
    fees = fees or FeeModel()
    rows = []
    for scenario in cost_scenarios(slippage_bps, commission_multiplier):
        matcher = Matcher(
            fees=scale_fees(fees, scenario["commission_multiplier"]),
            slippage_bps=scenario["slippage_bps"],
        )
        try:
            out = run(matcher)
            value = out.get(metric)
            error = None
        except Exception as exc:  # noqa: BLE001
            out, value, error = {}, None, f"{type(exc).__name__}: {exc}"
        rows.append({**scenario, "metric": value, "error": error, "result": out})
    base = next(
        (
            r
            for r in rows
            if r["slippage_bps"] == float(base_slippage_bps)
            and r["commission_multiplier"] == float(base_commission_multiplier)
        ),
        None,
    )
    base_value = base["metric"] if base else None
    worst = next(
        (r for r in rows if r["slippage_bps"] == 20.0 and r["commission_multiplier"] == 2.0),
        None,
    )
    worst_value = worst["metric"] if worst else None
    base_positive = base_value is not None and base_value > 0
    survives = bool(base_positive and worst_value is not None and worst_value > 0)
    death = None
    for row in sorted(rows, key=lambda r: (r["commission_multiplier"], r["slippage_bps"])):
        if row["metric"] is not None and base_value is not None and row["metric"] <= 0 < base_value:
            death = {
                "slippage_bps": row["slippage_bps"],
                "commission_multiplier": row["commission_multiplier"],
            }
            break
    return {
        "metric": metric,
        "fees": {
            "commission_bps": fees.commission_bps,
            "min_commission": fees.min_commission,
            "stamp_duty_bps": fees.stamp_duty_bps,
            "transfer_fee_bps": fees.transfer_fee_bps,
        },
        "base_scenario": {
            "slippage_bps": float(base_slippage_bps),
            "commission_multiplier": float(base_commission_multiplier),
            "label": (
                f"slip={float(base_slippage_bps):g}bps, "
                f"comm×{float(base_commission_multiplier):g}"
            ),
        },
        "rows": rows,
        "base": base_value,
        "base_positive": base_positive,
        "worst_case": {
            "slippage_bps": 20.0,
            "commission_multiplier": 2.0,
            "metric": worst_value,
        },
        # 成本门槛的口径：基准档为正，且最苛刻档（20bps、2x 佣金）仍为正。
        # 「全程为负、没有死亡点」不算通过成本检查。
        "survives": survives,
        "death": death,
        "max_drawdown_in_metric": (
            max(r["metric"] for r in rows if r["metric"] is not None)
            - min(r["metric"] for r in rows if r["metric"] is not None)
        )
        if any(r["metric"] is not None for r in rows)
        else None,
    }


__all__ = ["scale_fees", "cost_scenarios", "cost_sensitivity"]
