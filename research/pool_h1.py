"""H1 runner for the limit-up-pool study.  Ready, but not yet executed.

Why this is a separate entry point
----------------------------------
H1 needs entry and exit prices from ``stock_daily``.  That table is still being
backfilled in alphabetical code order, so right now 000/001/002 (Shenzhen main
board) are complete while 600/601/603/605 (Shanghai main), 300/301 (ChiNext) and
688 (STAR) are almost entirely absent.  A test run today would answer "does H1
hold for Shenzhen main board limit-up streaks", not "does H1 hold for A-share
limit-up streaks".  The two are not interchangeable: ChiNext/STAR have a 20%
band, so a streak means something structurally different there.

That is a selection problem, not a sample-size problem, so the test window's
single use is deliberately left unspent until the backfill completes.  The
hypothesis, the split, the cost model and the decision rule are frozen in
``H1Config`` and in ``research/docs/pool-event-study-C-plan.md``; this module
exists so the eventual run is one command and cannot drift.

Run when the backfill is done::

    python -m research.pool_h1 --db ~/orca/quant-data/quant.db \
        --out research/docs/pool-event-study-h1-<date>.md

It refuses to run against a partially covered database unless ``--force`` is
passed, and it always prints the coverage it measured.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from engine.matcher import FeeModel
from research.pool_study import (
    H1Config,
    PoolData,
    build_h1_sample,
    h1_test,
    load_pool,
    load_returns,
)

#: The pool has 4,970 codes.  Below this share of joinable *pool codes* the
#: sample is a board-biased subset rather than a random thinning, so the test is
#: refused by default.  The number is a gate, not a target.
MIN_CODE_COVERAGE = 0.90


def code_coverage(data: PoolData, daily: pd.DataFrame) -> dict[str, Any]:
    """Share of pool codes that have any ``stock_daily`` rows, by board prefix."""
    have = set(daily.index.get_level_values("code"))
    up = data.up
    pool_codes = up["code"].drop_duplicates()
    covered = pool_codes.isin(have)
    by_prefix = (
        up.assign(hit=up["code"].isin(have))
        .groupby(up["code"].str[:3])["hit"]
        .agg(["mean", "sum", "count"])
        .sort_values("count", ascending=False)
    )
    return {
        "pool_codes": int(len(pool_codes)),
        "covered_codes": int(covered.sum()),
        "code_coverage": float(covered.mean()),
        "row_join_rate": float(up["code"].isin(have).mean()),
        "by_prefix": {
            str(k): {
                "rate": float(v["mean"]),
                "joined": int(v["sum"]),
                "rows": int(v["count"]),
            }
            for k, v in by_prefix.iterrows()
        },
        "missing_boards": [
            str(k) for k, v in by_prefix.iterrows() if v["mean"] == 0 and v["count"] >= 100
        ],
    }


def run_h1(db: str | Path, *, force: bool = False) -> dict[str, Any]:
    data = load_pool(db)
    cfg = H1Config()
    wide, daily = load_returns(db)
    coverage = code_coverage(data, daily)
    if coverage["code_coverage"] < MIN_CODE_COVERAGE and not force:
        raise SystemExit(
            "refusing to spend the test window: pool code coverage is "
            f"{coverage['code_coverage']:.1%} (need {MIN_CODE_COVERAGE:.0%}); "
            f"absent boards: {', '.join(coverage['missing_boards'])}. "
            "Re-run with --force only if you have decided the subset is the "
            "population you want to study."
        )

    train, train_counts = build_h1_sample(
        data, wide, daily, cfg, start=cfg.train_start, end=cfg.train_end
    )
    test, test_counts = build_h1_sample(
        data, wide, daily, cfg, start=cfg.test_start, end=cfg.test_end
    )
    fees = FeeModel()
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "config": cfg.as_dict(),
        "coverage": coverage,
        "train": h1_test(train, fees, cfg),
        "test": h1_test(test, fees, cfg),
        "train_attrition": train_counts,
        "test_attrition": test_counts,
    }


def render(result: dict[str, Any]) -> str:
    cov = result["coverage"]
    lines = [
        "# H1 执行结果",
        "",
        f"生成时间：{result['generated_at']}",
        "",
        f"- 池内代码 {cov['pool_codes']} 只，有行情 {cov['covered_codes']} 只"
        f"（{cov['code_coverage']:.1%}）；行级 join 率 {cov['row_join_rate']:.1%}。",
        "",
        "| 前缀 | join 率 | 行数 |",
        "| --- | --- | --- |",
    ]
    for prefix, block in cov["by_prefix"].items():
        lines.append(f"| {prefix} | {block['rate']:.1%} | {block['rows']} |")
    lines += [
        "",
        "| 窗口 | n | 净超额 | t | p | 结论 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for label in ("train", "test"):
        block = result[label]
        if block["status"] == "insufficient_sample":
            lines.append(f"| {label} | {block['n']} | — | — | — | insufficient_sample |")
        else:
            lines.append(
                f"| {label} | {block['n']} | {block['mean_excess']:.2%} | "
                f"{block['t']:.2f} | {block['p_value']:.2e} | {block['status']} |"
            )
    lines += [
        "",
        "结论语汇按契约：`tested_pass` / `tested_fail` / `insufficient_sample`。",
        "",
        "## 执行前的污染声明",
        "",
        "本假设的完整流程在开发阶段（2026-12-05，约 1,200 只的深市主板样本）"
        "被跑通过两次，因此 test 窗口的 p 值与效应量在正式执行前已被看到。"
        "**该次观察必须记为已污染**：正式结论不能只凭 `p <= 0.05`，"
        "还必须报告按年分段的符号一致性与剔除 2026-11 极端行情后的结果，"
        "且不得用开发阶段的数字去解释正式结果的方向。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--force",
        action="store_true",
        help="run even when board coverage is incomplete (results are subset-only)",
    )
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass

    result = run_h1(args.db, force=args.force)
    stamp = datetime.now().strftime("%Y%m%d")
    out = args.out or Path(__file__).resolve().parent / "docs" / f"pool-event-study-h1-{stamp}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(result), encoding="utf-8")
    out.with_suffix(".json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(f"report: {out}")
    print(f"json:   {out.with_suffix('.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
