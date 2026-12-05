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

Two modes, and the difference is the point:

* default (``exploratory``) -- the frozen train/test windows.  These were
  already looked at during development on 2026-12-05, so their p-values are
  not evidence.  The run keeps the numbers but labels them ``exploratory``.
* ``--confirmatory`` -- only trading days strictly after
  :data:`PLAN_FROZEN_ON` (2026-12-06).  This window must be unread before the
  run; if it is, ``tested_pass`` / ``tested_fail`` / ``insufficient_sample``
  become meaningful again.

Run when the backfill is done::

    python -m research.pool_h1 --db ~/orca/quant-data/quant.db

and once enough forward days have accumulated::

    python -m research.pool_h1 --db ~/orca/quant-data/quant.db --confirmatory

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
from research.data import snapshot_info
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

#: Minimum number of fillable entries before a confirmatory verdict is allowed.
#: Below this the t distribution's tails are too thick for a single test to say
#: anything: at n=30 the 5% critical value is about 2.05 versus 1.96 for the
#: normal, so a small sample mostly buys noise with a real chance of a
#: spurious ``tested_pass``.  The number is a gate, not a target.
MIN_SAMPLE_N = 30

#: The date this plan was frozen.  Anything at or before it has been looked at
#: during development, so results on it are ``exploratory`` by construction.
#: Only trading days strictly after this date can carry a confirmatory p-value,
#: and only if nobody looks at them before the run.
PLAN_FROZEN_ON = "2026-12-06"

#: Conclusion vocabulary for a pre-registered test.  It is deliberately *not*
#: used for the in-sample windows below, because those have been seen.
CONFIRMATORY_LABELS = ("tested_pass", "tested_fail", "insufficient_sample")

#: Vocabulary for a window that has already been observed.  No p-value in this
#: mode is evidence of anything; it is a description of what the subset did.
EXPLORATORY_LABEL = "exploratory"

#: Marker written the first time the confirmatory window is consumed.  Its
#: presence demotes every later run to ``exploratory``: "run once" kept only in
#: prose is not a constraint, and an error message invites a workaround, while
#: a silent demotion cannot be routed around.
RUN_LEDGER = Path(__file__).resolve().parent / "docs" / ".h1_confirmatory_run"


def _read_ledger() -> dict[str, str] | None:
    """First-run record, or ``None`` if the window is still unspent."""
    if not RUN_LEDGER.is_file():
        return None
    text = RUN_LEDGER.read_text(encoding="utf-8")
    record: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip():
            record[key.strip()] = value.strip()
    return record


def _write_ledger(*, window: tuple[str, str], sha256: str, n: int) -> None:
    RUN_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    RUN_LEDGER.write_text(
        "\n".join(
            [
                f"first_run_at={datetime.now().isoformat(timespec='seconds')}",
                f"window={window[0]}..{window[1]}",
                f"snapshot_sha256={sha256}",
                f"n={n}",
                "",
            ]
        ),
        encoding="utf-8",
    )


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


def _confirmatory_window(data: PoolData, cfg: H1Config) -> tuple[str, str] | None:
    """The first confirmatory window: trading days strictly after the freeze date."""
    frozen = pd.Timestamp(PLAN_FROZEN_ON)
    after = data.calendar[data.calendar > frozen]
    if len(after) < cfg.hold_days + 2:
        return None
    return str(after[0].date()), str(after[-1].date())


def _snapshot_sha(db: str | Path) -> str:
    """Content hash of the database the run read, for the ledger.

    The canonical database is a live SQLite file with a WAL, so this hash does
    not pin the visible content the way an exported snapshot's does.  It is
    recorded as "which file was read", not as a reproducible anchor.
    """
    path = Path(db)
    if not path.is_file():
        return "unavailable"
    return snapshot_info(path).sha256


def run_h1(
    db: str | Path, *, force: bool = False, confirmatory: bool = False
) -> dict[str, Any]:
    """Evaluate H1.

    Two modes, and the difference matters more than the numbers:

    * default -- ``exploratory``.  The frozen train/test windows have already
      been looked at during development, so a p-value computed on them is not
      evidence for or against H1.  It is a description of what that subset did.
    * ``confirmatory`` -- only trading days strictly after
      :data:`PLAN_FROZEN_ON`, labelled with the contract's
      ``tested_pass`` / ``tested_fail`` / ``insufficient_sample``.  This window
      must not be inspected before the run; if it has been, the run is
      exploratory again and must say so.
    """
    data = load_pool(db)
    cfg = H1Config()
    wide, daily = load_returns(db)
    coverage = code_coverage(data, daily)

    # ``--force`` means "study this subset anyway" and only makes sense for the
    # exploratory windows.  Combining it with ``--confirmatory`` would let a
    # 28%-covered sample burn the one confirmatory run, so the two are mutually
    # exclusive rather than one relaxing the other.
    if confirmatory and force:
        raise ValueError(
            "confirmatory mode does not accept a degraded sample: "
            f"pool code coverage is {coverage['code_coverage']:.1%} "
            f"(need {MIN_CODE_COVERAGE:.0%}) and --force is set. "
            "Wait for the backfill instead of spending the confirmatory window "
            "on a board-selected subset."
        )
    if coverage["code_coverage"] < MIN_CODE_COVERAGE and not force:
        raise SystemExit(
            "refusing to spend the test window: pool code coverage is "
            f"{coverage['code_coverage']:.1%} (need {MIN_CODE_COVERAGE:.0%}); "
            f"absent boards: {', '.join(coverage['missing_boards'])}. "
            "Re-run with --force only if you have decided the subset is the "
            "population you want to study."
        )

    fees = FeeModel()
    if confirmatory:
        spent = _read_ledger()
        window = _confirmatory_window(data, cfg)
        if window is None:
            return {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "mode": "confirmatory-deferred",
                "plan_frozen_on": PLAN_FROZEN_ON,
                "config": cfg.as_dict(),
                "coverage": coverage,
                "status": "insufficient_sample",
                "reason": f"no trading days after {PLAN_FROZEN_ON} with enough "
                f"forward bars to hold {cfg.hold_days} days",
                "window": None,
                "already_spent": spent,
                "min_sample_n": MIN_SAMPLE_N,
            }
        start, end = window
        sample, counts = build_h1_sample(data, wide, daily, cfg, start=start, end=end)
        # A second run on the same window is not confirmatory any more, and the
        # window does not grow: it is pinned to the freeze date, so re-reading
        # it later cannot become a fresh test either.
        label = EXPLORATORY_LABEL if spent else None
        result = h1_test(sample, fees, cfg, label=label)
        # Only a real verdict consumes the window.  An empty or too-thin sample
        # says nothing, so spending the window on it would waste the one run
        # that matters.
        verdict = result["status"] in {"tested_pass", "tested_fail"}
        too_thin = not spent and verdict and result["n"] < MIN_SAMPLE_N
        if too_thin:
            result = {
                "status": "insufficient_sample",
                "n": result["n"],
                "reason": f"only {result['n']} fillable entries; "
                f"a confirmatory verdict needs at least {MIN_SAMPLE_N}",
                "mean_excess": result["mean_excess"],
                "t": result["t"],
                "p_value": result["p_value"],
            }
        consumed = not spent and verdict and not too_thin
        if consumed:
            _write_ledger(window=window, sha256=_snapshot_sha(db), n=result["n"])
        if consumed:
            mode = "confirmatory"
        elif spent:
            mode = "exploratory"
        else:
            # The window is still unspent; this attempt simply produced no
            # verdict, so it must not read as either confirmation or demotion.
            mode = "confirmatory-deferred"
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "mode": mode,
            "plan_frozen_on": PLAN_FROZEN_ON,
            "config": cfg.as_dict(),
            "coverage": coverage,
            "window": [start, end],
            "test": result,
            "attrition": counts,
            "already_spent": spent,
            "spent_now": consumed,
            "min_sample_n": MIN_SAMPLE_N,
        }

    train, train_counts = build_h1_sample(
        data, wide, daily, cfg, start=cfg.train_start, end=cfg.train_end
    )
    test, test_counts = build_h1_sample(
        data, wide, daily, cfg, start=cfg.test_start, end=cfg.test_end
    )
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "exploratory",
        "plan_frozen_on": PLAN_FROZEN_ON,
        "config": cfg.as_dict(),
        "coverage": coverage,
        "train": h1_test(train, fees, cfg, label=EXPLORATORY_LABEL),
        "test": h1_test(test, fees, cfg, label=EXPLORATORY_LABEL),
        "train_attrition": train_counts,
        "test_attrition": test_counts,
    }


def render(result: dict[str, Any]) -> str:
    cov = result["coverage"]
    mode = result["mode"]
    lines = [
        f"# H1 执行结果（{mode}）",
        "",
        f"生成时间：{result['generated_at']}",
        f"方案冻结日：{result['plan_frozen_on']}",
        "",
        f"- 池内代码 {cov['pool_codes']} 只，有行情 {cov['covered_codes']} 只"
        f"（{cov['code_coverage']:.1%}）；行级 join 率 {cov['row_join_rate']:.1%}。",
        "",
        "| 前缀 | join 率 | 行数 |",
        "| --- | --- | --- |",
    ]
    for prefix, block in cov["by_prefix"].items():
        lines.append(f"| {prefix} | {block['rate']:.1%} | {block['rows']} |")
    # A confirmatory run always carries a ``window`` key (``None`` when there is
    # no forward data yet).  A repeated run keeps that shape but is demoted.
    if "window" in result:
        lines += _render_confirmatory(result)
        return "\n".join(lines)

    lines += [
        "",
        "**模式：exploratory。** 这两个窗口在开发阶段已经被看过，"
        "因此下面每个 p 值都不是 H1 的证据，只是「这个子集上观察到了什么」的描述。"
        "确认性检验只能用冻结日之后新增的交易日，见 "
        f"`--confirmatory`（冻结日 {result['plan_frozen_on']}）。",
        "",
        "| 窗口 | n | 净超额 | t | p | 结论 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for label in ("train", "test"):
        block = result[label]
        if block["n"] == 0:
            lines.append(f"| {label} | 0 | — | — | — | {block['status']} |")
        else:
            lines.append(
                f"| {label} | {block['n']} | {block['mean_excess']:.2%} | "
                f"{block['t']:.2f} | {block['p_value']:.2e} | {block['status']} |"
            )
    lines += [
        "",
        "结论语汇：`exploratory`（本报告）/ `tested_pass` / `tested_fail` / "
        "`insufficient_sample`（仅确认性模式）。",
        "",
        "## 为什么是 exploratory 而不是 tested_pass",
        "",
        "本假设的完整流程在开发阶段（2026-12-05，约 1,200 只的深市主板样本）"
        "被跑通过两次，因此 test 窗口的 p 值与效应量在正式执行前已被看到。"
        "**看过数据之后，同一个假设就不再是预注册的**——这是统计问题，不是道德问题："
        "后续任何稳健性检查都可能被无意识地朝已知结果调。",
        "",
        "因此：",
        "",
        "1. 上面两个窗口的数字只能叫 `exploratory`，句式是「在这个子集上观察到 X」，"
        "不是「H1 成立/不成立」。",
        "2. 按年分段的符号一致性与剔除 2026-11 极端行情仍然要做，"
        "它们的用途是排除「一个极端月份驱动全部结论」，但做了也仍然是 exploratory。",
        "3. 真正的确认性检验只能是前向的："
        f"{result['plan_frozen_on']} 之后新增的交易日，执行前不得查看。",
        "",
    ]
    return "\n".join(lines)


def _render_confirmatory(result: dict[str, Any]) -> list[str]:
    floor = result.get("min_sample_n")
    if result.get("window") is None:
        lines = [
            "",
            f"**结论：`insufficient_sample`。** {result['reason']}",
            "",
            "这不代表 H1 被否定，只代表前向窗口还没攒够样本。**窗口未被消耗**，"
            "等交易日累积后可以再跑。",
            "",
        ]
        spent = result.get("already_spent")
        if spent:
            lines += [
                f"注意：确认性窗口已于 {spent.get('first_run_at', '未知时间')} 被消耗"
                f"（{spent.get('window', '?')}）。再攒到样本也只能记 `exploratory`。",
                "",
            ]
        return lines
    block = result["test"]
    lines = [
        "",
        f"前向窗口：{result['window'][0]} ~ {result['window'][1]}。",
    ]
    if block["status"] == "insufficient_sample":
        lines += [
            f"**结论：`insufficient_sample`。** {block.get('reason', '')}",
            "",
            f"**窗口未被消耗。** 确认性判定要求至少 {floor} 个可成交样本，"
            "少于这个数时 t 分布尾部太厚，单次检验没有说服力；"
            "这次不写记录，攒够后可以再跑。",
            "",
        ]
        return lines
    spent = result.get("already_spent")
    if spent:
        lines += [
            f"**确认性窗口已于 {spent.get('first_run_at', '未知时间')} 消耗"
            f"（{spent.get('window', '?')}，n={spent.get('n', '?')}）。** "
            "本次是同一窗口的第二次读取，因此结论降级为 `exploratory`："
            "p 值保留，但不再算证据。",
            "",
        ]
    else:
        lines += [
            "**这个窗口在本次执行前没有被查看过，所以下面的 p 值才是证据。** "
            "本次执行已写入首次执行记录，之后的任何重跑都会自动降级为 `exploratory`。",
            "",
        ]
    lines += [
        "| n | 净超额 | t | p | 95% CI | 结论 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    if block["n"] == 0:
        lines.append(f"| 0 | — | — | — | — | {block['status']} |")
    else:
        lines.append(
            f"| {block['n']} | {block['mean_excess']:.2%} | {block['t']:.2f} | "
            f"{block['p_value']:.2e} | [{block['ci_low']:.2%}, {block['ci_high']:.2%}] | "
            f"{block['status']} |"
        )
    lines += [
        "",
        "`tested_pass` 只表示数据与「负超额」一致，不表示这个策略可以交易。"
        if block["status"] == "tested_pass"
        else "本表结论按上表标签读；`exploratory` 不是验证结论。",
        "",
    ]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--force",
        action="store_true",
        help="run even when board coverage is incomplete (results are subset-only)",
    )
    parser.add_argument(
        "--confirmatory",
        action="store_true",
        help=f"evaluate only trading days after {PLAN_FROZEN_ON} and label the "
        "result with the contract vocabulary; requires that window to be unread",
    )
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass

    result = run_h1(args.db, force=args.force, confirmatory=args.confirmatory)
    stamp = datetime.now().strftime("%Y%m%d")
    suffix = "confirmatory" if args.confirmatory else "exploratory"
    out = args.out or (
        Path(__file__).resolve().parent / "docs" / f"pool-event-study-h1-{suffix}-{stamp}.md"
    )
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
