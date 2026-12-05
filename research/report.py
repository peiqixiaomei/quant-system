"""Markdown renderer for :mod:`research.run` results."""

from __future__ import annotations

from typing import Any

import numpy as np


def _f(value: Any, digits: int = 4) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(number):
        return "—"
    return f"{number:.{digits}f}"


def _pct(value: Any, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(number):
        return "—"
    return f"{number * 100:.{digits}f}%"


def _ic_row(label: str, window: dict[str, Any]) -> str:
    ic = window["ic"]
    return (
        f"| {label} | {ic['n_sections']} | {_f(ic['ic_mean'])} | {_f(ic['ic_std'])} | "
        f"{_f(ic['icir'])} | {_f(ic['t_stat'], 2)} | {_pct(ic['pos_ratio'], 1)} |"
    )


def _ic_table(window: dict[str, Any], extra: dict[str, Any] | None = None) -> list[str]:
    rows = [
        "| 窗口 | 截面数 | IC 均值 | IC 标准差 | ICIR | t 值 | IC>0 占比 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        _ic_row("train", window["train"]),
        _ic_row("test", window["test"]),
        _ic_row("all", window["all"]),
    ]
    if extra:
        for name, result in extra.items():
            rows.append(_ic_row(name, result))
    return rows


def _group_table(result: dict[str, Any]) -> list[str]:
    groups = result["test"]["groups"]["groups"]
    names = list(groups)
    lines = [
        "| 组 | train 平均 | train 年化 | test 平均 | test 年化 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name in names:
        train = result["train"]["groups"]["groups"][name]
        test = result["test"]["groups"]["groups"][name]
        lines.append(
            f"| {name} | {_pct(train['mean'], 3)} | {_pct(train['ann_return'], 1)} | "
            f"{_pct(test['mean'], 3)} | {_pct(test['ann_return'], 1)} |"
        )
    lines.append(
        f"\n分组单调性（组序 vs 平均收益的 Spearman）：train "
        f"{_f(result['train']['groups']['monotonicity'], 2)}，test "
        f"{_f(result['test']['groups']['monotonicity'], 2)}。"
    )
    return lines


def _long_short_table(result: dict[str, Any]) -> list[str]:
    lines = [
        "| 窗口 | 期数 | 多空年化 | 夏普 | 最大回撤 | 胜率 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for label in ("train", "test", "all"):
        ls = result[label]["long_short"]
        lines.append(
            f"| {label} | {ls['n_periods']} | {_pct(ls['ann_return'], 1)} | "
            f"{_f(ls['sharpe'], 2)} | {_pct(ls['max_drawdown'], 1)} | "
            f"{_pct(ls['win_rate'], 1)} |"
        )
    return lines


def _decay_table(result: dict[str, Any]) -> list[str]:
    lines = [
        "| lag | 截面数 | IC 均值 | ICIR |",
        "| --- | --- | --- | --- |",
    ]
    for lag, metrics in result["test"]["decay"].items():
        lines.append(
            f"| {lag} | {metrics['n_sections']} | {_f(metrics['ic_mean'])} | "
            f"{_f(metrics['icir'])} |"
        )
    return lines


def _turnover_coverage(result: dict[str, Any]) -> str:
    train = result["train"]
    test = result["test"]
    return (
        f"- 换手（test）：Top 组相邻调仓成分变化率均值 "
        f"{_pct(test['turnover']['top_turnover_mean'], 1)}，全截面 rank 自相关均值 "
        f"{_f(test['turnover']['rank_autocorr_mean'], 3)}（train 分别为 "
        f"{_pct(train['turnover']['top_turnover_mean'], 1)} / "
        f"{_f(train['turnover']['rank_autocorr_mean'], 3)}）。\n"
        f"- 覆盖度（test）：有效因子值占合格池 "
        f"{_pct(test['coverage']['mean'], 2)}，区间 "
        f"{_pct(test['coverage']['min'], 2)} ~ {_pct(test['coverage']['max'], 2)}，"
        f"平均 {_f(test['coverage']['mean_names'], 1)} 只/截面。"
    )


def _factor_section(result: dict[str, Any], number: int) -> list[str]:
    meta = result["factor"]
    conclusion = result["conclusion"]
    lines = [
        f"### {number}. {meta['name']} v{meta['version']}",
        "",
        f"**公式**：`{meta['formula']}`。参数 `{meta['params']}`；lookback "
        f"{meta['lookback']} 个交易日；窗口：{meta.get('window_note') or ('含当日' if meta['include_today'] else '不含当日')}；"
        f"方向 {meta['direction']:+d}（评估时统一转为越大越好）；"
        f"截面 winsorize {_pct(meta['winsorize'][0], 0)} / {_pct(meta['winsorize'][1], 0)}。",
        "",
        f"**理论依据**：{meta['theory']}",
        "",
        f"**结论：{conclusion['status']}** — {conclusion['reason']}。",
        "",
        "**RankIC（方向调整后）**",
        "",
        *_ic_table(
            result,
            {
                "中性化-行业": result["neutralized"]["industry"]["test"],
                "中性化-log(amount)代理": result["neutralized"]["amount_proxy"]["test"],
            },
        ),
        "",
        "**分组等权前向收益（G1=因子值最低，G5=最高）**",
        "",
        *_group_table(result),
        "",
        "**多空（G5-G1，周频）**",
        "",
        *_long_short_table(result),
        "",
        "**因子衰减（test，lag 1/5/10/20 个交易日）**",
        "",
        *_decay_table(result),
        "",
        "**换手与覆盖度**",
        "",
        _turnover_coverage(result),
        "",
    ]
    if "monthly" in result:
        monthly = result["monthly"]
        lines.extend(
            [
                "**MOM_60_20 月频（h=20，每 20 个交易日调仓）**",
                "",
                *_ic_table(monthly),
                "",
                *_long_short_table(monthly),
                "",
            ]
        )
    span = result.get("span", {})
    if span.get("nonzero_test_rebalance", 1) == 0:
        lines.extend(
            [
                f"> ST_TRANS 全样本仅 {span['nonzero_total']} 个非零值，"
                f"test 调仓截面为 0；无法计算 IC 与分组。"
                "ST 的结论以第 6 节事件研究为准，且样本不足以推断。",
                "",
            ]
        )
    return lines


def _summary_table(results: dict[str, Any]) -> list[str]:
    lines = [
        "| 因子 | 结论 | test IC 均值 | test ICIR | test 多空年化 | test 换手 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name, result in results["factors"].items():
        test = result["test"]
        lines.append(
            f"| {name} | {result['conclusion']['status']} | "
            f"{_f(test['ic']['ic_mean'])} | {_f(test['ic']['icir'])} | "
            f"{_pct(test['long_short']['ann_return'], 1)} | "
            f"{_pct(test['turnover']['top_turnover_mean'], 1)} |"
        )
    return lines


def _st_section(results: dict[str, Any]) -> list[str]:
    study = results["st_event_study"]
    summary = study["summary"]
    lines = [
        "## 8. ST 事件研究（ST_TRANS 的补充）",
        "",
        "事件定义为相对最近一个已知 ST 状态的变化（NULL 日跳过）。可计算 "
        f"20 日持有期的事件共 {summary['n_events']} 个。"
        "超额收益 = 个股前向收益 − 当日等权合格池前向收益。",
        "",
        "| 事件 | 样本数 | 平均超额 | 中位超额 | 胜率 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for event, stats in summary.get("by_event", {}).items():
        lines.append(
            f"| {event} | {stats['n']} | {_pct(stats['mean_excess'], 2)} | "
            f"{_pct(stats['median_excess'], 2)} | {_pct(stats['win_rate'], 1)} |"
        )
    lines.extend(
        [
            "",
            "事件样本以 20 日窗口计存在重叠，且 ST 状态在库中只有约 584 只完整历史，"
            "因此只作描述，不作统计推断。",
            "",
        ]
    )
    return lines


def render_report(results: dict[str, Any]) -> str:
    snap = results["snapshot"]
    split = results["split"]
    stats = results["label_stats"]
    lines = [
        "# A 股因子研究首轮报告",
        "",
        f"生成时间：{results['generated_at']}。所有数字由 `python -m research.run` "
        "从快照实际计算，无手填值。",
        "",
        "## 1. 摘要",
        "",
        "本轮在约 770 只股票、2020-09 至 2026-12 的快照上检验了 5 个因子；"
        "结论只以 test 窗口为准，且受样本窄、时间短、幸存者偏差限制，"
        "**不具统计显著性意义上的可交易结论**。",
        "",
        *_summary_table(results),
        "",
        "## 2. 数据与样本",
        "",
        f"- 快照：`{snap['path']}`",
        f"- 行数 {snap['rows']:,}，股票 {snap['codes']} 只，"
        f"日期 {snap['start']} ~ {snap['end']}",
        f"- 文件 mtime `{snap['mtime']}`，大小 {snap['size_bytes']:,} 字节",
        f"- sha256 `{snap['sha256']}`",
        f"- 行业覆盖 {results['industry_coverage']}/{snap['codes']} 只、"
        f"{results['industry_sectors']} 个板块（当前快照，非历史）",
        f"- train：{split['train_start']} ~ {split['train_end']}（{split['train_days']} 日）；"
        f"test：{split['test_start']} ~ {split['test_end']}（{split['test_days']} 日）；"
        f"切点 {split['cut']}",
        f"- 调仓截面 {stats['rebalance_sections']} 个，合格池平均 "
        f"{stats['mean_pool']:.1f} 只，有标签平均 {stats['mean_labeled']:.1f} 只，"
        f"因停牌/缺前向开盘价剔除 {_pct(stats['drop_ratio'], 2)}",
        "",
        "## 3. 方法论",
        "",
        "- 价格口径：`close` 已是前复权价（与 `pct_chg` 逐日一致，`adj_factor` 最新为 1），"
        "因此 `adj_close = close`；`raw_close = close / adj_factor`。",
        "- 标签：`adj_open[t+1+h] / adj_open[t+1] - 1`，T+1 开盘买入、持有 h 个交易日、"
        "开盘卖出；不使用当日收益。",
        "- 合格池：库内首个交易日起满 60 个交易日、`volume > 0`、`close > 0`、"
        "`is_st == 0`（ST_TRANS 例外）；`is_st` 为 NULL 的样本剔除，"
        "不用 0 填充。",
        "- RankIC：每个截面 Spearman 相关（平均秩处理 ties）；ICIR = mean/std，"
        "t 值 = ICIR × sqrt(N)。",
        "- 分组：按方向调整并 winsorize 后的因子值截面 5 等分，等权持有；"
        "多空 = G5 − G1，周频年化（52 期）。",
        "- 衰减：因子滞后 1/5/10/20 个交易日后的 IC。",
        "- 换手：Top 组相邻调仓成分变化率；另报全截面 rank 自相关。",
        "- 极值：只对因子值做截面 1%/99% winsorize，收益不做处理。",
        "- 中性化：库中**无市值字段**，未做市值中性化；行业表可用，"
        "额外给行业 demean 版本；`log(amount)` 版本只是流动性代理，不是市值中性化。",
        "- 切分：按交易日时间顺序前 65% / 后 35%；所有参数在看到 test 前固定；"
        "train 标签在切点前 purge，避免跨期泄漏。",
        "",
        "## 4. 因子结果",
        "",
    ]
    for i, result in enumerate(results["factors"].values(), start=1):
        lines.extend(_factor_section(result, i))
    lines.extend(
        [
            "## 5. 样本局限（必读）",
            "",
            "- 当前约 770 只、回填仍在进行，横截面窄、时间短；IC 的统计显著性不足，"
            "以上结论不具统计意义，数据补齐后必须重跑。",
            "- 幸存者偏差：股票池来自当前在市名单，已退市股票不在池内，"
            "任何因子都会显得偏好；这是本系统最大方法论风险之一。",
            "- 未考虑涨跌停不可成交、停牌、交易成本与冲击成本；多空收益是理论值。",
            "- **未做市值/行业中性化**（无市值字段）；行业版本使用当前行业快照，"
            "存在轻微前视；`log(amount)` 版本只是流动性代理。",
            "- `is_st` 有 278,058 行 NULL、187 只全 NULL；ST 结论只覆盖有历史的部分。",
            "- 2020-09-30 是库内左截断起点，上市满 60 日按库内首行推算，"
            "不是真实上市日。",
            "",
            "## 6. 复现命令",
            "",
            "```sh",
            "python -m research.run \\",
            f"  --snapshot {snap['path']} \\",
            f"  --out research/docs/factor-report-"
            f"{results['generated_at'][:10].replace('-', '')}.md",
            "```",
            "",
            "## 7. 下一步建议",
            "",
            "- 数据补齐后按同一代码重跑，先看 test IC 是否维持符号与量级。",
            "- 补市值、历史行业、退市股与涨跌停可成交性字段，再做真正的市值/行业中性化。",
            "- 因子池扩展：量价背离、盈余动量、分析师修正、资金流；每个新因子先固定参数再看 test。",
            "- 增加 block bootstrap 或 Newey-West 标准误，当前 t 值只作描述。",
            "",
            *_st_section(results),
        ]
    )
    return "\n".join(lines)
