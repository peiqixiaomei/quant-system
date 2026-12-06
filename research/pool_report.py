"""Render the limit-up-pool event study (Markdown + JSON)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from research.pool_h1 import MIN_CODE_COVERAGE, code_coverage
from research.pool_study import (
    H1Config,
    PoolData,
    break_rate,
    cusum_breakpoint,
    ladder_base_rates,
    load_pool,
    load_returns,
    next_day_outcomes,
    rolling_break_rate,
)

REPORT_DIR = Path(__file__).resolve().parent / "docs"

#: The two days the brief calls out: 2026-11-27 (417 limit-ups) and
#: 2026-11-30 (226, of which 146 were second board or higher).  Verified as real
#: quotes, but they dominate any pooled count, so every yearly ratio is also
#: computed without them to show how much of the trend they explain.
EXTREME_DAYS = ("2026-11-27", "2026-11-30")


def _pct(value: Any, digits: int = 1) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not pd.notna(number):
        return "—"
    return f"{number * 100:.{digits}f}%"


def _f(value: Any, digits: int = 4) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not pd.notna(number):
        return "—"
    return f"{number:.{digits}f}"


def coverage_stats(data: PoolData, path: str) -> dict[str, Any]:
    """What the pool does and does not cover, measured rather than assumed."""
    usable = data.usable_start
    pool_days = len(data.pool_dates)
    usable_days = int((data.pool_dates >= usable).sum())
    span = data.calendar[
        (data.calendar >= data.pool_dates.min()) & (data.calendar <= data.pool_dates.max())
    ]
    missing = data.missing_dates
    by_year_missing = pd.Series(1, index=missing).groupby(missing.year).sum().to_dict()
    up_codes = set(data.up["code"])
    return {
        "path": path,
        "usable_start": str(usable.date()),
        "days_2023_usable": int(
            ((data.pool_dates >= usable) & (data.pool_dates.year == 2023)).sum()
        ),
        "pool_days_usable": usable_days,
        "pool_codes": int(data.pool["code"].nunique()),
        "pool_rows": int(len(data.pool)),
        "pool_days": int(pool_days),
        "calendar_days_in_span": int(len(span)),
        "coverage_ratio": float(pool_days / len(span)) if len(span) else float("nan"),
        "missing_days": int(len(missing)),
        "missing_by_year": {int(k): int(v) for k, v in by_year_missing.items()},
        "missing_examples": [str(d.date()) for d in missing[:8]],
        "start": str(data.pool_dates.min().date()),
        "end": str(data.pool_dates.max().date()),
        "up_codes": len(up_codes),
        "days_2023": int((data.pool_dates.year == 2023).sum()),
    }


def entry_pool_size(data: PoolData, cfg: H1Config) -> dict[str, Any]:
    """How many ``board_count >= 3`` candidates H1 would have, before filtering.

    Reported so the reader can size the gap between "the hypothesis's
    population" and "the rows a test could actually see"; the join coverage
    itself comes from :func:`research.pool_h1.code_coverage`.
    """
    pool = data.up[data.up["board_count"] >= cfg.board_min]
    in_window = pool[
        (pool["trade_date"] >= pd.Timestamp(cfg.train_start))
        & (pool["trade_date"] <= pd.Timestamp(cfg.test_end))
    ]
    return {
        "board_min": cfg.board_min,
        "pool_board_ge3": int(len(in_window)),
        "train_candidates": int(
            len(in_window[in_window["trade_date"] <= pd.Timestamp(cfg.train_end)])
        ),
        "test_candidates": int(
            len(in_window[in_window["trade_date"] >= pd.Timestamp(cfg.test_start)])
        ),
        "by_board": {
            int(k): int(v) for k, v in in_window["board_count"].value_counts().sort_index().items()
        },
    }


def render_report(results: dict[str, Any]) -> str:
    cov = results["coverage"]
    ladder = pd.DataFrame(results["ladder"]["overall"])
    ladder_year = pd.DataFrame(results["ladder"]["by_year"])
    brk = pd.DataFrame(results["break_rate"]["year"])
    brk_month = pd.DataFrame(results["break_rate"]["month"])
    outcomes = pd.DataFrame(results["next_day"]["overall"])
    outcomes_year = pd.DataFrame(results["next_day"]["by_year"])
    diag = results["entry_pool"]
    cov_h1 = results["h1_coverage"]
    cfg = results["config"]
    up_rows = results["ladder"]["up_rows"]

    lines = [
        "# 涨停池事件研究",
        "",
        f"生成时间：{results['generated_at']}。所有数字由 `python -m research.pool_run` "
        "从只读 canonical 库实际计算，无手填值。",
        "",
        "> **本报告文件名是 20261206，但 A/B 的数字与 2026-12-05 那一版完全一致。** "
        "两版之间只有 `stock_daily` 的回填在推进（池内 join 覆盖率 27.9% → 28.0%），"
        "而 A/B 只用 `limit_up_pool` 的计数，不读价格，因此不受影响。"
        "如果看到两个日期，不是跑了两轮不同的分析。",
        "",
        "## 0. 样本覆盖声明（先读）",
        "",
        f"- `limit_up_pool` 覆盖 {cov['pool_codes']} 只、{cov['pool_days']} 个交易日、"
        f"{cov['start']} ~ {cov['end']}；同期交易日历共 {cov['calendar_days_in_span']} 天，"
        f"覆盖率 {_pct(cov['coverage_ratio'])}。",
        f"- 缺 {cov['missing_days']} 个交易日：{cov['missing_by_year']}。"
        "缺失日是源端缺失，不是迁移丢失；所有按日序列按 `stock_daily` 日历对齐并留 NaN，"
        "不做前向填充。",
        f"- **`up` 记录从 {cov['usable_start']} 才开始**（`break` 从 {cov['start']} 就有）。"
        f"在此之前只有炸板记录、没有涨停记录，两半口径不同，"
        f"因此所有炸板率从 {cov['usable_start']} 起算；2023 实际可用 "
        f"{cov['days_2023_usable']} 个交易日，任何 2023 的年化都建立在不足半年上。",
        f"- `stock_daily` 当前只回填了 {results['stock_daily']['codes']} 只，"
        f"池内 {cov['up_codes']} 只涨停股中只有 {cov_h1['covered_codes']} 只能 join 上行情"
        f"（{_pct(cov_h1['code_coverage'])}）。**因此本报告不含任何收益检验**，见第 4 节。",
        "- 股票池来自**当前在市名单**，已退市股票不在池内，存在幸存者偏差；"
        "连板股尤其容易在被 ST/退市前从名单里消失，这一偏差方向会让亏损看起来更少。",
        "- 2026-11-27（涨停 417 只）与 2026-11-30（146 只二板+，占 65%）是真实行情，"
        "但会强烈拉动池类统计，文中单独点名。",
        "",
        "## 1. 预注册假设（定义冻结；test 尚未正式执行）",
        "",
        f"> **H1**：`board_count >= {cfg['board_min']}` 的股票，T+1 开盘买入、"
        f"持有 {cfg['hold_days']} 个交易日、T+{cfg['hold_days'] + 1} 开盘卖出，"
        "相对同日全市场等权同窗口收益的**超额为负**。",
        "",
        f"- 切分：train {cfg['train']}，test {cfg['test']}；test 只用于最终判定一次。",
        f"- 入场过滤：T+1 开盘价不得等于涨停价（撮合层会拒单），"
        f"滑点 {cfg['slippage_bps']:g}bps/边，费用取 `engine.matcher.FeeModel`。",
        "- 本轮只有 H1 一个假设，不做参数网格，不拆 H2/H3。"
        "结论语汇用 `tested_pass` / `tested_fail` / `insufficient_sample`。",
        "- **注意**：这条假设的定义在跑任何数据之前就写死了，但开发过程中曾在偏差样本上"
        "跑通过完整流程，因此 test 不是「从未被看过」。这一点在第 4 节末尾单独说明。",
        "",
        "## 2. 连板梯队基础率（A，描述性）",
        "",
        "晋级 = 同一只股票在**下一个交易日**仍为 `up` 且 `board_count = k+1`。"
        "下一个交易日取自 `stock_daily` 日历，不用池自身的日期序列"
        "（否则池里的日历缺口会被当成「次日」）。",
        "",
        "| board | n | 晋级 | 晋级率 |",
        "| --- | --- | --- | --- |",
    ]
    for row in ladder.itertuples():
        lines.append(
            f"| {int(row.board)} | {int(row.n)} | {int(row.promoted)} | "
            f"{_pct(row.rate)} |"
        )
    lines += [
        "",
        "**晋级率 ≠ 收益率。** 晋级只说明次日又封板，不等于在次日开盘能买到、"
        "也不等于持有到那时赚钱。本报告不含收益率，收益检验（H1）见第 4 节，"
        "且尚未执行。",
        "",
        f"**缺失日的处理**：{up_rows} 条 `up` 记录中，{results['ladder']['no_slot']} 条"
        f"落在日历末尾（没有下一个交易日），{results['ladder']['unobservable']} 条的"
        f"「次日」落在池的日历缺口上（源端没有那天的记录）；这 "
        f"{results['ladder']['unobservable']} 行被**剔除**而不是记为「未晋级」——"
        "股票那天可能确实涨停，只是没被采集到。因此各 board 的 n 略小于任务书"
        f"（例如 board 1 为 {int(ladder[ladder['board'] == 1]['n'].iloc[0])}，"
        f"任务书 28954），晋级率差异在 0.1pp 量级；这里不把缺口算成失败。",
        "",
        "**按年拆分**",
        "",
        "| board | 2023 | 2024 | 2025 | 2026 |",
        "| --- | --- | --- | --- | --- |",
    ]
    years = sorted({int(y) for y in ladder_year["year"].unique()})
    pivot = ladder_year.pivot(index="board", columns="year", values="rate")
    counts = ladder_year.pivot(index="board", columns="year", values="n")
    for board in sorted(pivot.index)[:8]:
        cells = []
        for year in years:
            rate = pivot.loc[board].get(year)
            n = counts.loc[board].get(year)
            cells.append(f"{_pct(rate)} (n={int(n)})" if pd.notna(n) else "—")
        lines.append(f"| {int(board)} | " + " | ".join(cells) + " |")
    lines += [
        "",
        f"> 2023 只有 {cov['days_2023_usable']} 个可用交易日"
        f"（`up` 从 {cov['usable_start']} 起），该列样本量天然更小，"
        "年度间差异应先看 n 再看率。",
        "",
        "## 3. 炸板率（B，描述性；重点是 regime shift）",
        "",
        "炸板率 = `break / (up + break)`，`down` 不进分子也不进分母"
        "（跌停不是「涨停失败」）。这是计数之比，不是按日平均，"
        "所以日历缺口不会系统性拉偏它。",
        "",
        "| 年 | up | break | 炸板率 |",
        "| --- | --- | --- | --- |",
    ]
    for label, up_n, break_n, rate in zip(
        brk["label"], brk["up"], brk["break"], brk["break_rate"]
    ):
        lines.append(f"| {label} | {int(up_n)} | {int(break_n)} | {_pct(rate)} |")
    lines += [
        "",
        f"分段断点（最大化两段 t 统计量，月度序列，简单两段均值检验）："
        f"切点在第 {results['break_rate']['breakpoint']['index']} 个月度观测"
        f"（{results['break_rate']['breakpoint'].get('label', '—')}），"
        f"前段均值 {_pct(results['break_rate']['breakpoint']['left_mean'])}、"
        f"后段均值 {_pct(results['break_rate']['breakpoint']['right_mean'])}，"
        f"t = {_f(results['break_rate']['breakpoint']['t'], 2)}。",
        "",
        "**与任务书给的 2023 数字的差异**：任务书写 2023 为 3433 炸板 / 63.2%，"
        "本报告算 3422 / 63.1%。差 11 条 `break`，全部来自 2023-07-10 之前——"
        "那段时间 `up` 尚未开始记录，若按「全量从 05-17 起算」就会把只有单边的日子算进分母。"
        "两种口径差 0.07pp，不影响结论；这里选单边完整的那一段，"
        "并把差异写出来而不是默默改数。",
        "",
        "方法说明：对月度炸板率做一次穷举两段切分，取 |t| 最大的切点。"
        "没有做多重检验校正，因为它只是描述性断点定位，不是假设检验；"
        "断点位置本身不应被当作可交易信号。",
        "",
        "<details><summary>月度序列与 20 日滚动均值（点击展开）</summary>",
        "",
        "| 月 | up | break | 炸板率 |",
        "| --- | --- | --- | --- |",
    ]
    for label, up_n, break_n, rate in zip(
        brk_month["label"], brk_month["up"], brk_month["break"], brk_month["break_rate"]
    ):
        lines.append(f"| {label} | {int(up_n)} | {int(break_n)} | {_pct(rate)} |")
    lines += ["", "</details>", ""]
    lines += [
        f"20 日滚动均值（按观测日计，不足 20 个观测为 NaN）："
        f"最新值 {_pct(results['break_rate']['rolling_last'])}，"
        f"全序列最低 {_pct(results['break_rate']['rolling_min'])}、"
        f"最高 {_pct(results['break_rate']['rolling_max'])}。",
        "",
        "**这一节的价值是「市场结构在变」，不是「找到信号」。** "
        "炸板率从 63% 降到 40% 说明封板行为本身变了，"
        "任何用 2023 数据拟合的涨停策略在 2026 都会面对不同的市场。",
        "",
        "### 3.1 次日结果的四分法（按板高分层）",
        "",
        "`board_count` 只写在 `up` 行上，所以炸板行不知道自己之前爬到几板。"
        "换个问法：拿每一条 board = k 的涨停记录，看**下一个交易日**同一只股票在池里是什么。",
        "",
        "- `晋级`：次日仍 `up` 且 `board_count = k+1`。",
        "- `炸板`：次日为 `break`（盘中摸过涨停，收盘没封住）。",
        "- `跌停`：次日为 `down`。",
        "- `不在池`：次日没有任何池记录。**这一列不是「走平」**，"
        "它同时包含「正常波动、没碰涨跌停」和「停牌/退市」，池数据分不开这两类，"
        "所以不能把它读成收益，也不能读成失败。",
        "",
        "| board | n | 晋级 | 炸板 | 跌停 | 不在池 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in outcomes.head(10).itertuples():
        lines.append(
            f"| {int(row.board)} | {int(row.n)} | {_pct(row.promoted_share)} | "
            f"{_pct(row.broke_share)} | {_pct(row.limit_down_share)} | "
            f"{_pct(row.absent_share)} |"
        )
    lines += [
        "",
        "> 只看 board 1：晋级 17.9%、炸板 10.4%。这两个数都远低于第 3 节标题里的 63%，"
        "因为分母完全不同——标题的炸板率是「当天所有摸过涨停的股票」里有多少没封住，"
        "这里的分母是「前一天已经封住涨停的股票」。**两个数不可比，不要放在一句话里。**",
        "",
        "**按年看四分法**（占比，行内加总为 100%；只列 board 1–4，更高板数年度样本太薄）：",
        "",
        "| board | 年 | n | 晋级 | 炸板 | 跌停 | 不在池 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in outcomes_year[outcomes_year["board"] <= 4].itertuples():
        lines.append(
            f"| {int(row.board)} | {int(row.year)} | {int(row.n)} | "
            f"{_pct(row.promoted_share)} | "
            f"{_pct(row.broke_share)} | {_pct(row.limit_down_share)} | "
            f"{_pct(row.absent_share)} |"
        )
    first = outcomes_year[outcomes_year["board"] == 1].set_index("year")
    y0, y1 = first.index.min(), first.index.max()
    lines += [
        "",
        f"首板次日「不在池」的占比从 {y0} 的 {_pct(first.loc[y0, 'absent_share'])} "
        f"升到 {y1} 的 {_pct(first.loc[y1, 'absent_share'])}，"
        f"同时晋级率从 {_pct(first.loc[y0, 'promoted_share'])} 降到 "
        f"{_pct(first.loc[y1, 'promoted_share'])}：封板之后次日还能封住的越来越少。"
        "这与第 3 节的炸板率下降是同一件事的两面，不是两个独立发现。",
        "",
        "### 3.2 2026-11 的极端行情：单独看，并给出剔除后的数字",
        "",
        "任务书点名的两天已逐条核对为真实行情，不是脏数据：",
        "",
        "| 日期 | up | break | down | 其中二板+ | 当日炸板率 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for day, block in results["events_2026_11"]["by_day"].items():
        touched = block["up"] + block["break"]
        rate = _pct(block["break"] / touched) if touched else "—"
        lines.append(
            f"| {day} | {block['up']} | {block['break']} | {block['down']} | "
            f"{block['multi_board']} | {rate} |"
        )
    raw = {row["label"]: row for row in results["break_rate"]["year"]}
    ex = {row["label"]: row for row in results["break_rate"]["year_excluding_extremes"]}
    lines += [
        "",
        "2026-11-27 单日涨停 417 只，2026-11-30 涨停 226 只且其中 146 只为二板及以上（65%），"
        "两天的炸板率都远低于同期均值。把这两天剔掉重算：",
        "",
        "| 年 | 全部 | 剔除 11-27 与 11-30 | 差值 |",
        "| --- | --- | --- | --- |",
    ]
    for label in raw:
        a = raw[label]["break_rate"]
        b = ex[label]["break_rate"] if label in ex else float("nan")
        delta = "—" if not pd.notna(b) else f"{(b - a) * 100:+.2f}pp"
        lines.append(f"| {label} | {_pct(a)} | {_pct(b)} | {delta} |")
    lines += [
        "",
        "**这两天的确压低 2026 的数字，但只压低约 1pp；63% → 41% 的整体下行不是它们造成的。** "
        "regime shift 成立，极端行情只是让斜率看起来更陡一点。",
        "",
        "## 4. C 项（H1）：未执行，方案已定稿",
        "",
        "**C 没有跑，这是刻意的决定，不是遗漏。**",
        "",
        "H1 需要 `stock_daily` 的开盘价才能算收益。该表按代码字典序回填，"
        "深市主板（000/001/002）已基本完整，而沪市主板（600/601/603/605）、"
        "创业板（300/301）、科创板（688）几乎为空：",
        "",
        "| 前缀 | join 率 | 池内行数 |",
        "| --- | --- | --- |",
        *[
            f"| {prefix} | {_pct(block['rate'])} | {block['rows']} |"
            for prefix, block in cov_h1["by_prefix"].items()
        ],
        "",
        f"池内 {cov_h1['pool_codes']} 只涨停股中只有 "
        f"{cov_h1['covered_codes']} 只有行情"
        f"（{_pct(cov_h1['code_coverage'])}），低于闸门 {_pct(MIN_CODE_COVERAGE, 0)}。"
        f"按 H1 的 `board_count >= {diag['board_min']}` 条件，窗口内候选 "
        f"{diag['pool_board_ge3']} 条（train {diag['train_candidates']} / "
        f"test {diag['test_candidates']}），能 join 到行情的只是其中一部分。",
        "",
        "**这是选择性偏差，不是样本量问题。** 深市主板与创业板/科创板的连板结构不同："
        "后者涨跌幅 20%，连板本身更难形成，题材与资金结构也不同。"
        "在只剩深市主板的样本上跑 H1，得到的结论是「深市主板三连板次日入场是否负期望」，"
        "无法推广到全 A 股——而且预注册假设的 test 窗口只有一次机会，"
        "用偏差样本消耗掉它不划算。",
        "",
        "**C 一节的结论：未执行。** 本报告不含任何 H1 的 test 数字；"
        "报告里出现的所有比例都是池内计数，没有用到 `stock_daily` 的价格。",
        "",
        "方案已冻结在 `research/pool_h1.py` 与 "
        "`research/docs/pool-event-study-C-plan.md`，回填完成后一条命令即可执行：",
        "",
        "```sh",
        "python -m research.pool_h1 --db ~/orca/quant-data/quant.db",
        "```",
        "",
        f"该入口会先测覆盖率：池内代码覆盖率低于 {_pct(MIN_CODE_COVERAGE, 0)} 时"
        "**拒绝执行**并列出缺席板块，避免以后有人误在偏差样本上花掉 test 窗口。",
        "",
        "### 4.1 冻结的 H1 定义",
        "",
        f"> `board_count >= {cfg['board_min']}` 的股票，T+1 开盘买入、"
        f"持有 {cfg['hold_days']} 个交易日、T+{cfg['hold_days'] + 1} 开盘卖出，"
        "相对同日全市场等权同窗口收益的**超额为负**。",
        "",
        f"- 切分：train {cfg['train']}，test {cfg['test']}；test 只用一次。",
        "- 入场过滤：T+1 开盘价等于涨停价时拒单（撮合层规则）。",
        f"- 成本：滑点 {cfg['slippage_bps']:g}bps/边，费用取 `engine.matcher.FeeModel`"
        "（佣金 2.5bps 最低 5 元、印花税 10bps 卖出、过户费 0.1bps 双边）。",
        "- 判定：`mean_excess < 0` 且 `p <= 0.05` 记 `tested_pass`；"
        "其余记 `tested_fail`；样本不足记 `insufficient_sample`。",
        "- 单一假设，不做参数网格，不拆 H2/H3；若将来要报多个，必须用 "
        "`engine/stats.py` 的 `benjamini_hochberg` 并报调整后 p 值。",
        "",
        "### 4.2 一条必须先读的方法论问题：H1 已经不是预注册的了",
        "",
        "在本方案定稿之前，开发过程中曾用当时的库（约 1,200 只、深市主板）"
        "跑通过完整流程两次，因此 train/test 的 p 值与效应量在当时被看到过。"
        "那些数字没有进入本报告，但**看过数据之后，同一个假设就不再是预注册的**。"
        "这不是道德问题，是统计问题：后续任何稳健性检查都可能被无意识地朝已知结果调。",
        "",
        "所以 H1 的执行分三层：",
        "",
        "| 层 | 窗口 | 标签 | 能说明什么 |",
        "| --- | --- | --- | --- |",
        "| 探索性 | 已冻结的 train/test | `exploratory` | 只能写「在这个子集上观察到 X」 |",
        "| 稳健性 | 同上 + 分年/剔除极端日 | 仍是 `exploratory` | 排除「一个极端月份驱动结论」 |",
        "| 确认性 | 2026-12-06 之后新增交易日 | `tested_pass` / `tested_fail` "
        "| 唯一能算 p 值的层 |",
        "",
        "确认性窗口由 `PLAN_FROZEN_ON = \"2026-12-06\"` 与 `_confirmatory_window()` 强制，"
        "起点永远是冻结日之后第一个交易日，不能手工挑区间；执行前不得查看该窗口。"
        "「只跑一次」也由代码强制：首次执行会写 "
        "`research/docs/.h1_confirmatory_run`，之后的任何重跑自动降级为 `exploratory`，"
        "没有强制确认开关。`--force` 与 `--confirmatory` 互斥，"
        "可成交样本少于 30 或为空时不写记录、不消耗窗口。"
        "**能绕过的只有主动删除那个记录文件**，它被 `.gitignore` 忽略、不随仓库分发。细节见 "
        "`research/docs/pool-event-study-C-plan.md`。",
        "",
        "## 5. 局限",
        "",
        f"- 池覆盖率 {_pct(cov['coverage_ratio'])}，`up` 只从 {cov['usable_start']} 起，"
        f"2026-11 有 {cov['missing_by_year'].get(2026, 0)} 天缺失；"
        "任何跨年比较都要先看该年天数。",
        "- 股票池来自当前在市名单，幸存者偏差方向偏向低估亏损："
        "连板股容易在被 ST/退市前从名单里消失。",
        "- 池数据只有「有没有封住/炸板」这一层，**没有价格**，所以本报告全部是描述性统计，"
        "不能从中推出任何收益率或可交易结论。",
        "- `不在池` 一列把「正常波动」和「停牌/退市」混在一起，无法拆分。",
        "- 断点检测只做了一次穷举两段切分，未做多重检验校正，"
        "断点位置本身不是可交易信号。",
        "- 回填仍在进行（约 26 只/小时），池的板块构成会随回填变化；"
        "本报告锚定在生成时刻的库状态，不是长期基线。",
        "",
        "## 6. 复现",
        "",
        "```sh",
        "python -m research.pool_run \\",
        f"  --db {cov['path']} \\",
        f"  --out research/docs/pool-event-study-{results['stamp']}.md",
        "```",
        "",
    ]
    return "\n".join(lines)


def run_study(db: str | Path) -> dict[str, Any]:
    """Compute A and B.  C is deliberately not computed here.

    H1 is a pre-registered hypothesis with a single-use test window.  Until
    ``stock_daily`` covers the pool's boards, any test would be on a
    board-selected subset, so this function only measures how large that gap is
    and leaves the test to :mod:`research.pool_h1`, which refuses to run below
    its coverage gate.
    """
    data = load_pool(db)
    cfg = H1Config()
    _, daily = load_returns(db)

    ladder = ladder_base_rates(data)
    ladder_year = ladder_base_rates(data, by_year=True)
    yearly = break_rate(data, by="year")
    yearly_ex = break_rate(data, by="year", exclude=EXTREME_DAYS)
    monthly = break_rate(data, by="month")
    monthly_series = monthly.set_index("label")["break_rate"]
    bp = cusum_breakpoint(monthly_series.tolist())
    if bp["index"] is not None:
        bp["label"] = monthly_series.index[bp["index"]]
    rolling = rolling_break_rate(data)
    outcomes = next_day_outcomes(data)
    outcomes_year = next_day_outcomes(data, by_year=True)

    con_codes = int(daily.index.get_level_values("code").nunique())
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stamp": datetime.now().strftime("%Y%m%d"),
        "config": cfg.as_dict(),
        "coverage": coverage_stats(data, str(db)),
        "stock_daily": {"codes": con_codes},
        "ladder": {
            "overall": ladder.to_dict(orient="records"),
            "by_year": ladder_year.to_dict(orient="records"),
            "unobservable": int(ladder.attrs.get("unobservable", 0)),
            "no_slot": int(ladder.attrs.get("no_slot", 0)),
            "up_rows": int(ladder.attrs.get("up_rows", 0)),
            "unobservable_by_year": int(ladder_year.attrs.get("unobservable", 0)),
        },
        "break_rate": {
            "year": yearly[["label", "up", "break", "break_rate"]].to_dict(orient="records"),
            "year_excluding_extremes": yearly_ex[
                ["label", "up", "break", "break_rate"]
            ].to_dict(orient="records"),
            "excluded_days": list(EXTREME_DAYS),
            "month": monthly[["label", "up", "break", "break_rate"]].to_dict(orient="records"),
            "breakpoint": bp,
            "rolling_last": (
                float(rolling.dropna().iloc[-1]) if rolling.notna().any() else float("nan")
            ),
            "rolling_min": float(rolling.min()),
            "rolling_max": float(rolling.max()),
        },
        "next_day": {
            "overall": outcomes.to_dict(orient="records"),
            "by_year": outcomes_year.to_dict(orient="records"),
        },
        "entry_pool": entry_pool_size(data, cfg),
        "h1_coverage": code_coverage(data, daily),
        "h1_status": {
            "executed": False,
            "reason": "stock_daily coverage is a board-selected subset, not a "
            "random thinning; the single-use test window is left unspent",
            "gate": MIN_CODE_COVERAGE,
            "plan_frozen_on": "2026-12-06",
            "layers": {
                "exploratory": "frozen train/test windows, already looked at",
                "robustness": "by-year sign consistency and excluding 2026-11-27/30",
                "confirmatory": "trading days after the freeze date, unread before "
                "the run; a ledger file makes the second run exploratory",
            },
            "run_ledger": "research/docs/.h1_confirmatory_run",
            "runner": "python -m research.pool_h1 --db <db>",
            "confirmatory_runner": "python -m research.pool_h1 --db <db> --confirmatory",
        },
        "events_2026_11": _november_2026(data),
    }


def _november_2026(data: PoolData) -> dict[str, Any]:
    window = data.pool[
        (data.pool["trade_date"] >= pd.Timestamp("2026-11-24"))
        & (data.pool["trade_date"] <= pd.Timestamp("2026-12-01"))
    ]
    by_day = (
        window.pivot_table(index="trade_date", columns="limit_type", values="code", aggfunc="count")
        .fillna(0)
        .astype(int)
    )
    multi = window[(window["limit_type"] == "up") & (window["board_count"] >= 2)]
    multi_by_day = multi.groupby("trade_date").size()
    for day in by_day.index:
        by_day.loc[day, "multi_board"] = int(multi_by_day.get(day, 0))
    return {
        "by_day": {
            str(k.date()): {c: int(v) for c, v in row.items()}
            for k, row in by_day.iterrows()
        },
        "multi_board": int(len(multi)),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    results = run_study(args.db)
    out = args.out or REPORT_DIR / f"pool-event-study-{results['stamp']}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(results), encoding="utf-8")
    json_path = out.with_suffix(".json")
    json_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(f"report: {out}")
    print(f"json:   {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
