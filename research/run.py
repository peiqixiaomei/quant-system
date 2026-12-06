"""Run the full factor study and render the Markdown report.

Example::

    python -m research.export \
        --src ~/orca/quant-data/quant.db \
        --dst /tmp/snapshot-20261206.db
    python -m research.run \
        --snapshot /tmp/snapshot-20261206.db \
        --out research/docs/factor-report-20261205.md

Every number in the report comes from this run; nothing is typed by hand.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from research.data import MarketData, load_snapshot
from research.evaluate import (
    EvalConfig,
    evaluate_factor,
    evaluate_scores,
    oriented_panel,
    rebalance_dates,
    time_split,
)
from research.factors import all_factors, st_event_study
from research.neutralize import (
    amount_proxy_residual,
    industry_demean,
    load_industry,
    size_residual,
)

REPORT_DIR = Path(__file__).resolve().parent / "docs"


def _conclusion(result: dict[str, object], min_sections: int = 30) -> dict[str, str]:
    test = result["test"]
    ic = test["ic"]
    ls = test["long_short"]
    mono = test["groups"]["monotonicity"]
    groups = test["groups"]["groups"]
    g4 = groups["G4"]["mean"] if "G4" in groups else float("nan")
    g5 = groups["G5"]["mean"] if "G5" in groups else float("nan")
    top_reversed = np.isfinite(g4) and np.isfinite(g5) and g5 < g4
    span = result.get("span", {})
    raw_distinct = span.get("raw_distinct_values")
    raw_count = span.get("raw_distinct_count", len(raw_distinct or []))
    if span.get("nonzero_total", 0) == 0:
        return {"status": "无效", "reason": "全样本因子恒为 0，没有可用信号", "top_reversed": False}
    if raw_count <= 3:
        values = ", ".join(f"{v:g}" for v in raw_distinct or [])
        return {
            "status": "待定",
            "reason": (
                f"因子只取 {raw_count} 个值"
                f"{f'（{values}）' if values else ''}，"
                f"{span.get('n_groups', 5)} 分组无定义；test 调仓截面仅 "
                f"{span.get('nonzero_test_dates', 0)} 个截面有非零（合计 "
                f"{span.get('nonzero_test_rebalance', 0)} 个），IC 只能在 "
                f"{span.get('nonzero_test_dates', 0)} 个截面上算，样本不足"
            ),
            "top_reversed": False,
        }
    if span.get("nonzero_test_rebalance", 0) == 0:
        return {
            "status": "待定",
            "reason": (
                f"test 调仓截面无状态迁移（test 全窗口仅 "
                f"{span.get('nonzero_test', 0)} 个非零值），样本不足"
            ),
        }
    if ic["n_sections"] < min_sections:
        return {"status": "待定", "reason": f"test 截面仅 {ic['n_sections']} 个，样本不足"}
    if not np.isfinite(ic["ic_mean"]) or ic["ic_mean"] <= 0:
        return {"status": "无效", "reason": "test 方向调整后 IC 均值不为正"}
    if not np.isfinite(ic["icir"]) or ic["icir"] < 0.15:
        return {"status": "无效", "reason": "test ICIR < 0.15，信噪比不足"}
    if not np.isfinite(ls["ann_return"]) or ls["ann_return"] <= 0:
        return {"status": "无效", "reason": "test 多空年化为负"}
    if not np.isfinite(mono) or mono < 0.4 - 1e-9:
        return {
            "status": "待定",
            "reason": "test 分组单调性弱（< 0.4）",
            "top_reversed": top_reversed,
        }
    if top_reversed:
        return {
            "status": "待定",
            "reason": "G5 < G4，顶部组不单调；多空收益主要来自 G1 空头端，多头端不稳",
            "top_reversed": True,
        }
    strength = "较强" if ic["icir"] >= 0.3 else "较弱"
    return {
        "status": "有效",
        "reason": f"test ICIR={ic['icir']:.2f}（{strength}），G5 >= G4",
        "top_reversed": False,
    }


def _label_stats(market: MarketData, config: EvalConfig) -> dict[str, float]:
    eligible = market.eligible_universe()
    fwd = market.forward_return(config.horizon)
    schedule = rebalance_dates(market, config.rebalance)
    pool = eligible.loc[schedule].sum(axis=1)
    labeled = (eligible & fwd.notna()).loc[schedule].sum(axis=1)
    valid = pool > 0
    return {
        "rebalance_dates_total": int(len(schedule)),
        "rebalance_sections": int(valid.sum()),
        "mean_pool": float(pool[valid].mean()),
        "mean_labeled": float(labeled[valid].mean()),
        "drop_ratio": float((1 - labeled[valid] / pool[valid]).mean()),
    }


def _board(code: str) -> str:
    """Classify a code by its exchange prefix.

    ChiNext uses the ``300``/``301``/``302`` prefixes (the 2020 registration
    reform added ``301`` and ``302``), not just ``300``.  The prefix rule is
    preferred over ``stock_meta.board`` because it needs no extra query and
    was verified to agree with that column on the 2026-12-06 snapshot
    (``300``/``301``/``302`` -> ``chinext``, ``688`` -> ``star``).
    """
    head = code[:6]
    if head.startswith(("000", "001", "002", "003")):
        return "SZ main"
    if head.startswith(("300", "301", "302")):
        return "ChiNext"
    if head.startswith(("600", "601", "603", "605")):
        return "SH main"
    if head.startswith("688"):
        return "STAR"
    return "other"


def _raw_distinct(panel: pd.DataFrame, limit: int = 10) -> dict[str, object]:
    """Summarize distinct factor values without serializing continuous columns."""
    values = pd.unique(panel.to_numpy().ravel())
    finite = sorted(float(v) for v in values if np.isfinite(v))
    out: dict[str, object] = {"raw_distinct_count": len(finite)}
    if len(finite) <= limit:
        out["raw_distinct_values"] = finite
    return out


def _sample_composition(market: MarketData) -> dict[str, object]:
    """Board mix and survivorship-related composition of the snapshot."""
    st = market.wide("is_st")
    close = market.wide("close")
    boards = pd.Series({code: _board(code) for code in market.codes})
    pool_ever = market.eligible_universe().any(axis=0)
    all_null = st.notna().sum(axis=0).eq(0)
    last_seen = close.apply(lambda col: col.last_valid_index())
    ended = last_seen < market.as_of
    last_state = st.apply(
        lambda col: col.dropna().iloc[-1] if col.notna().any() else np.nan
    )
    ended_state = last_state[ended.values]
    return {
        "boards": boards.value_counts().to_dict(),
        "pool_codes": int(pool_ever.sum()),
        "pool_boards": boards[pool_ever.values].value_counts().to_dict(),
        "st_null_rows": int(market.frame["is_st"].isna().sum()),
        "all_null_st_codes": int(all_null.sum()),
        "st_ever_codes": int(st.eq(1).any(axis=0).sum()),
        "all_null_st_boards": boards[all_null.values].value_counts().to_dict(),
        "ended_early": int(ended.sum()),
        "ended_last_st": {
            "st": int((ended_state == 1).sum()),
            "normal": int((ended_state == 0).sum()),
            "unknown": int(ended_state.isna().sum()),
        },
    }


def run_study(
    snapshot: str | Path,
    *,
    config: EvalConfig | None = None,
) -> dict[str, object]:
    cfg = config or EvalConfig()
    market, info = load_snapshot(snapshot)
    industry = load_industry(info.path)
    industry_in_daily = industry.reindex(market.codes).notna().sum()
    split = time_split(market.dates, cfg.train_frac)
    results: dict[str, object] = {}

    for factor in all_factors():
        result = evaluate_factor(factor, market, cfg)
        scores = oriented_panel(factor, market, cfg)
        meta = factor.meta.as_dict()
        industry_result = evaluate_scores(
            industry_demean(scores, industry), market, meta, cfg
        )
        amount_result = evaluate_scores(
            amount_proxy_residual(scores, market.wide("amount")), market, meta, cfg
        )
        result["neutralized"] = {
            "industry": industry_result,
            "size": evaluate_scores(
                size_residual(scores, market.float_market_cap()), market, meta, cfg
            ),
            "amount_proxy": amount_result,
        }
        result["span"] = {
            "nonzero_total": int((scores.fillna(0) != 0).sum().sum()),
            "nonzero_test": int(
                (scores.loc[split.test_dates].fillna(0) != 0).sum().sum()
            ),
            "nonzero_train": int(
                (scores.loc[split.train_dates].fillna(0) != 0).sum().sum()
            ),
            "nonzero_test_rebalance": int(
                (
                    scores.loc[
                        [d for d in rebalance_dates(market, cfg.rebalance) if d >= split.cut]
                    ].fillna(0)
                    != 0
                ).sum().sum()
            ),
            "nonzero_test_dates": int(
                sum(
                    1
                    for d in rebalance_dates(market, cfg.rebalance)
                    if d >= split.cut
                    and (scores.loc[d].fillna(0) != 0).sum() > 0
                )
            ),
            **_raw_distinct(factor.compute(market) * factor.meta.direction),
            "n_groups": cfg.n_groups,
        }
        result["conclusion"] = _conclusion(result)
        if factor.meta.name == "MOM_60_20":
            monthly = EvalConfig(
                horizon=20,
                rebalance=20,
                n_groups=cfg.n_groups,
                train_frac=cfg.train_frac,
                winsor=cfg.winsor,
                min_names=cfg.min_names,
                periods_per_year=12,
                decay_lags=cfg.decay_lags,
            )
            result["monthly"] = evaluate_factor(factor, market, monthly)
        results[factor.meta.name] = result

    st = st_event_study(market)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "snapshot": info.as_dict(),
        "market": market.snapshot_summary(),
        "config": cfg.as_dict(),
        "split": split.as_dict(),
        "label_stats": _label_stats(market, cfg),
        "sample": _sample_composition(market),
        "industry_coverage": int(industry_in_daily),
        "industry_sectors": int(industry.dropna().nunique()),
        "factors": results,
        "st_event_study": {
            "summary": st.summary,
            "events": st.events.assign(
                trade_date=st.events["trade_date"].dt.strftime("%Y-%m-%d")
            ).to_dict(orient="records")
            if len(st.events)
            else [],
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--snapshot",
        type=Path,
        required=True,
        help=(
            "immutable snapshot file that must already exist and is no longer "
            "written to (create it with `python -m research.export` or "
            "`export_snapshot`); do not point this at a live database"
        ),
    )
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    from research.report import render_report

    results = run_study(args.snapshot)
    stamp = pd.Timestamp(results["snapshot"]["end"]).strftime("%Y%m%d")
    out = args.out or REPORT_DIR / f"factor-report-{stamp}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(results), encoding="utf-8")
    json_path = args.json_out or out.with_suffix(".json")
    json_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(f"report: {out}")
    print(f"json:   {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
