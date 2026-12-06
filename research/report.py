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


def _boards(counts: dict[str, int]) -> str:
    names = {
        "SZ main": "深市主板",
        "SH main": "沪市主板",
        "ChiNext": "创业板",
        "STAR": "科创板",
    }
    return "、".join(
        f"{names.get(key, key)} {value} 只" for key, value in counts.items()
    )


# 全市场股票数约 5,300 只。回填按代码字典序推进，若存在板块性漏采，
# 快照总数会明显低于全市场规模，因此用「快照总数 >= 全市场 80%（约 4,240
# 只）」作为全量覆盖的第一判据：剩余缺口来自不合格/无数据的个股，而不是
# 还没回填到的板块。
FULL_MARKET_CODES = 5300
FULL_COVERAGE_MIN_TOTAL = int(FULL_MARKET_CODES * 0.8)
# 创业板 + 科创板合计约 1,900 只。再要求成长板只数达到该量级的 60%（约
# 1,140 只），避免「总数够大但成长板仍缺席」被误判为全量——这正是本 banner
# 要防的失败模式。
GROWTH_BOARD_UNIVERSE = 1900
FULL_COVERAGE_MIN_GROWTH = int(GROWTH_BOARD_UNIVERSE * 0.6)


def _is_full_coverage(total: int, growth: int) -> bool:
    """Whether the snapshot reaches full-market scale with growth boards present.

    判据只依赖 ``sample["boards"]`` 已有的板块计数，不引入新的数据源。
    """
    return total >= FULL_COVERAGE_MIN_TOTAL and growth >= FULL_COVERAGE_MIN_GROWTH


def _board_breakdown(counts: dict[str, int]) -> str:
    names = (
        ("SH main", "沪市主板"),
        ("SZ main", "深市主板"),
        ("ChiNext", "创业板"),
        ("STAR", "科创板"),
        ("other", "其他"),
    )
    return "、".join(
        f"{label} {counts[key]} 只" for key, label in names if counts.get(key)
    )


def _coverage_banner(results: dict[str, Any]) -> list[str]:
    """Top-of-report warning: what the snapshot does and does not cover."""
    sample = results["sample"]
    boards = sample["boards"]
    pool_boards = sample["pool_boards"]
    total = sum(boards.values())
    pool = sample["pool_codes"]
    main = boards.get("SZ main", 0) + boards.get("SH main", 0)
    growth = boards.get("ChiNext", 0) + boards.get("STAR", 0)
    pool_main = pool_boards.get("SZ main", 0) + pool_boards.get("SH main", 0)
    pool_growth = pool - pool_main

    def warnings(tail: str) -> list[str]:
        return [
            ">",
            "> 股票池取自**当前在市名单**，已退市股票不在池内，存在幸存者偏差；"
            f"`is_st` 有 {sample['all_null_st_codes']} 只全为 NULL 被剔除。"
            "**以下任何 IC、多空收益都不能当作已验证的因子结论**"
            f"{tail}",
        ]

    if _is_full_coverage(total, growth):
        return [
            "> **样本覆盖声明（先读这条）**",
            ">",
            f"> 本报告基于 {total} 只股票的**全量**快照，合格池 {pool} 只"
            f"（{_board_breakdown(pool_boards)}）。"
            f"全市场约 {FULL_MARKET_CODES:,} 只，快照总数已达全市场规模，"
            f"快照中创业板 {boards.get('ChiNext', 0)} 只、"
            f"科创板 {boards.get('STAR', 0)} 只，成长板块无系统性缺失。",
            *warnings("。"),
            "",
        ]
    if growth == 0 and pool_growth == 0:
        growth_note = "创业板/科创板完全缺席"
    elif growth <= 5 or pool_growth <= 5:
        growth_note = "科技/成长板块基本缺席"
    else:
        growth_note = "成长板块覆盖仍然有限"
    return [
        "> **样本覆盖声明（先读这条）**",
        ">",
        f"> 本报告基于 {total} 只股票的**部分回填**快照，合格池 {pool} 只"
        f"（主板 {pool_main} 只、创业板/科创板 "
        f"{pool_growth} 只）。"
        f"全市场约 {FULL_MARKET_CODES:,} 只，回填按代码字典序推进，"
        f"当前主板 {main} 只、创业板/科创板仅 {growth} 只，"
        f"因此**{growth_note}**。",
        *warnings("，回填完成后必须用同一代码重跑。"),
        "",
    ]


def _ic_row(label: str, window: dict[str, Any]) -> str:
    ic = window["ic"]
    return (
        f"| {label} | {ic['n_sections']} | {_f(ic['ic_mean'])} | {_f(ic['ic_std'])} | "
        f"{_f(ic['icir'])} | {_f(ic['t_stat'], 2)} | {_pct(ic['pos_ratio'], 1)} |"
    )


def _ic_table(
    window: dict[str, Any], extra: dict[str, Any] | None = None
) -> list[str]:
    rows = [
        "| 窗口 | 截面数 | IC 均值 | IC 标准差 | ICIR | t 值 | IC>0 占比 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        _ic_row("train", window["train"]),
        _ic_row("test", window["test"]),
        _ic_row("all", window["all"]),
    ]
    if extra:
        for name, result in extra.items():
            rows.append(_neutral_row(name, result))
    return rows


def _neutral_row(label: str, result: dict[str, Any], min_sections: int = 30) -> str:
    ic = result["ic"]
    if ic["n_sections"] < min_sections:
        return (
            f"| {label} | {ic['n_sections']} | —（样本不足） | — | — | — | — |"
        )
    return _ic_row(label, result)


def _group_table(result: dict[str, Any]) -> list[str]:
    groups = result["test"]["groups"]["groups"]
    names = list(groups)
    lines = [
        "| 组 | train 平均 | train 年化 | test 平均 | test 年化 |",
        "| --- | --- | --- | --- | --- |",
    ]
    if not names:
        lines.append("| — | — | — | — | — |")
        lines.append("\n该因子在调仓截面无法形成 5 个不同取值，分组无定义。")
        return lines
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


def _cost_by_bps(result: dict[str, Any]) -> dict[float, dict[str, float]]:
    cost = (result.get("test") or {}).get("cost") or {}
    return {float(row["bps"]): row for row in cost.get("rows", [])}


def _cost_table(results: dict[str, Any]) -> list[str]:
    lines = [
        "| 因子 | 毛年化 | Top 换手 | Bottom 换手 | 5bp 净 | 10bp 净 | 20bp 净 | 30bp 净 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    order = ("ABTURN", "REV_5", "LOWVOL_20", "MOM_60_20", "ST_TRANS")
    for name in order:
        result = results["factors"].get(name)
        cost = (result or {}).get("test", {}).get("cost")
        if not cost or not cost.get("n_periods"):
            lines.append(f"| {name} | — | — | — | — | — | — | — |")
            continue
        rows = _cost_by_bps(result)
        cells = " | ".join(
            _pct(rows[bps]["net_ann_return"], 1) if bps in rows else "—"
            for bps in (5, 10, 20, 30)
        )
        lines.append(
            f"| {name} | {_pct(cost['gross_ann_return'], 1)} | "
            f"{_pct(cost['top_turnover'], 1)} | {_pct(cost['bottom_turnover'], 1)} | "
            f"{cells} |"
        )
    return lines


def _cost_comment(results: dict[str, Any]) -> str:
    def net(name: str, bps: float) -> float:
        result = results["factors"].get(name)
        if not result:
            return float("nan")
        row = _cost_by_bps(result).get(bps)
        return float(row["net_ann_return"]) if row else float("nan")

    parts: list[str] = []
    abturn = results["factors"].get("ABTURN")
    if abturn and abturn["test"].get("cost", {}).get("n_periods"):
        n10, n20, n30 = net("ABTURN", 10), net("ABTURN", 20), net("ABTURN", 30)
        tail = "30bp 转负" if np.isfinite(n30) and n30 < 0 else "30bp 仍为正"
        parts.append(
            f"按 10bp/边计算 ABTURN 净年化约 {_pct(n10, 1)}，20bp 约 {_pct(n20, 1)}，{tail}"
        )
    rev20 = net("REV_5", 20)
    if np.isfinite(rev20):
        near = "已接近 0" if abs(rev20) < 0.05 else "仍有正收益"
        parts.append(f"REV_5 在 20bp {near}（{_pct(rev20, 1)}）")
    low30 = net("LOWVOL_20", 30)
    low_gross = (results["factors"].get("LOWVOL_20") or {}).get("test", {}).get(
        "cost", {}
    ).get("gross_ann_return", float("nan"))
    ab30 = net("ABTURN", 30)
    ab_gross = (abturn or {}).get("test", {}).get("cost", {}).get("gross_ann_return", float("nan"))
    if np.isfinite(low30) and np.isfinite(low_gross) and np.isfinite(ab_gross):
        low_drag = low_gross - low30
        ab_drag = ab_gross - ab30
        cheaper = (
            "LOWVOL_20 对成本最不敏感"
            if low_drag <= ab_drag else "LOWVOL_20 成本拖累高于 ABTURN"
        )
        parts.append(
            f"{cheaper}（30bp 下年化成本 {_pct(low_drag, 1)}，"
            f"ABTURN 为 {_pct(ab_drag, 1)}）"
        )
    parts.append("MOM_60_20 毛收益已为负，成本只会使其更差；ST_TRANS 分组无定义，不计算成本")
    return "；".join(parts) + "。"


def _factor_section(result: dict[str, Any], number: int) -> list[str]:
    meta = result["factor"]
    conclusion = result["conclusion"]
    lines = [
        f"### {number}. {meta['name']} v{meta['version']}",
        "",
        f"**公式**：`{meta['formula']}`。参数 `{meta['params']}`；lookback "
        f"{meta['lookback']} 个交易日；窗口："
        f"{meta.get('window_note') or ('含当日' if meta['include_today'] else '不含当日')}；"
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
                "中性化-规模(推导流通市值)": result["neutralized"]["size"]["test"],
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
    if meta["name"] == "ABTURN":
        lines.extend(
            [
                "> 注：ABTURN 的规模中性化版本不能解读为“规模解释了收益”。"
                "推导流通市值 `float_mcap = volume * raw_close * 100 / turnover`，"
                "所以 `log(float_mcap)` 含 `-log(turnover)`，而 ABTURN 本身就是换手率"
                "的变换，二者机械相关，属于自中性化；对 ABTURN 只有行业中性化和 "
                "`log(amount)` 代理可作独立稳健性检验。REV_5 / LOWVOL_20 / MOM 不受此影响。",
                "",
            ]
        )
    span = result.get("span", {})
    if span.get("nonzero_test_rebalance", 1) == 0:
        lines.extend(
            [
                f"> ST_TRANS 全样本仅 {span['nonzero_total']} 个非零值，"
                f"test 调仓截面为 0；无法计算 IC 与分组。"
                "ST 的结论以第 8 节事件研究为准，且样本不足以推断。",
                "",
            ]
        )
    return lines


def _summary_table(results: dict[str, Any]) -> list[str]:
    lines = [
        "| 因子 | 结论 | test IC 均值 | test ICIR | test 多空年化(毛) | test 10bp 净 | test 换手 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, result in results["factors"].items():
        test = result["test"]
        net10 = _cost_by_bps(result).get(10.0, {}).get("net_ann_return")
        lines.append(
            f"| {name} | {result['conclusion']['status']} | "
            f"{_f(test['ic']['ic_mean'])} | {_f(test['ic']['icir'])} | "
            f"{_pct(test['long_short']['ann_return'], 1)} | "
            f"{_pct(net10, 1)} | "
            f"{_pct(test['turnover']['top_turnover_mean'], 1)} |"
        )
    return lines


def _summary_cost_note(results: dict[str, Any]) -> str:
    def net(name: str) -> float:
        result = results["factors"].get(name)
        if not result:
            return float("nan")
        row = _cost_by_bps(result).get(10.0)
        return float(row["net_ann_return"]) if row else float("nan")

    quoted = "、".join(
        f"{name} {_pct(net(name), 1)}"
        for name in ("ABTURN", "REV_5", "LOWVOL_20")
        if np.isfinite(net(name))
    )
    mom = net("MOM_60_20")
    mom_text = (
        f"MOM 仍为负（{_pct(mom, 1)}）"
        if np.isfinite(mom) and mom < 0
        else f"MOM 为 {_pct(mom, 1)}"
        if np.isfinite(mom)
        else "MOM 无成本估计"
    )
    return (
        f"毛收益未扣成本；10bp 单边假设下 {quoted}，{mom_text}，"
        "ST_TRANS 分组无定义、不计成本；成本敏感性见第 4 节末表。"
    )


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
        "| 事件 | 样本数 | 平均超额 | 中位超额 | 5%/95% 截尾均值 | 胜率 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for event, stats in summary.get("by_event", {}).items():
        trimmed = stats.get("trimmed_mean_excess", float("nan"))
        lines.append(
            f"| {event} | {stats['n']} | {_pct(stats['mean_excess'], 2)} | "
            f"{_pct(stats['median_excess'], 2)} | {_pct(trimmed, 2)} | "
            f"{_pct(stats['win_rate'], 1)} |"
        )
    if "removal" in summary.get("by_event", {}):
        removal = summary["by_event"]["removal"]
        lines.extend(
            [
                "",
                f"摘帽事件均值 {_pct(removal['mean_excess'], 2)} 但中位数 "
                f"{_pct(removal['median_excess'], 2)}，说明均值被少数极端值拉高"
                f"（最大 {_pct(removal.get('max_excess'), 1)}）；"
                f"5%/95% 截尾均值 {_pct(removal.get('trimmed_mean_excess'), 2)} "
                "更接近典型事件，只报均值会误导。",
            ]
        )
    lines.extend(
        [
            "",
            f"事件样本以 20 日窗口计存在重叠，且 {_st_coverage_clause(results)}，"
            "因此只作描述，不作统计推断。",
            "",
        ]
    )
    return lines


def _canonical_codes(snap: dict[str, Any], sample: dict[str, Any]) -> int:
    """Mapping-folded code count for every user-facing number in the report.

    ``snap["codes"]`` is the raw library count and still contains the alias
    ``300114.SZ`` next to ``302132.SZ``; ``codes_canonical`` folds them.  Old
    result files predate the field, so fall back to the board mix, which is
    already built from ``MarketData.codes`` (mapped).
    """
    value = snap.get("codes_canonical")
    if value:
        return int(value)
    return int(sum(sample.get("boards", {}).values()))


def _st_coverage_clause(results: dict[str, Any]) -> str:
    """Describe ``is_st`` coverage from the snapshot, never from a fixed count."""
    sample = results.get("sample", {})
    ever = sample.get("st_ever_codes")
    total = _canonical_codes(results.get("snapshot", {}), sample)
    if ever is None or not total:
        return "ST 状态为全库逐日标记"
    return f"ST 状态为全库逐日标记（{total} 只中 {ever} 只曾为 ST）"


def _board_coverage_bullet(results: dict[str, Any]) -> str:
    """Section-5 board bullet, built from the snapshot instead of fixed claims."""
    sample = results["sample"]
    boards = sample["boards"]
    pool_boards = sample["pool_boards"]
    total = sum(boards.values())
    growth = boards.get("ChiNext", 0) + boards.get("STAR", 0)
    pool_growth = pool_boards.get("ChiNext", 0) + pool_boards.get("STAR", 0)
    other = boards.get("other", 0)
    pool_other = pool_boards.get("other", 0)

    head = (
        f"- **板块覆盖**：快照 {total} 只中，深市主板 "
        f"{boards.get('SZ main', 0)} 只、沪市主板 "
        f"{boards.get('SH main', 0)} 只、创业板 "
        f"{boards.get('ChiNext', 0)} 只、科创板 "
        f"{boards.get('STAR', 0)} 只"
    )
    if other:
        head += f"，另有 {other} 只代码无法识别板块"
    head += (
        f"；合格池 {sample['pool_codes']} 只中，成长板块"
        f"（创业板 + 科创板）{pool_growth} 只"
    )
    if pool_other:
        head += f"、无法识别板块 {pool_other} 只"
    head += "。"

    if sample["all_null_st_codes"] == 0:
        st_clause = "`is_st` 全库无 NULL，ST 结论覆盖全部样本"
    else:
        st_clause = (
            f"`is_st` 有 {sample['all_null_st_codes']} 只全空"
            f"（{_boards(sample['all_null_st_boards'])}），ST 结论只覆盖有历史的部分"
        )

    if _is_full_coverage(total, growth) and growth:
        tail = "成长板块无系统性缺失，但结论仍受幸存者偏差与样本期限制，不能外推到快照之外的股票。"
    else:
        tail = "成长板块覆盖不足，结论不能外推到全 A 股，尤其不能代表成长/科技板块。"
    return f"{head}{st_clause}。{tail}"


def _sample_limitation_bullet(results: dict[str, Any]) -> str:
    """Section-5 short-window bullet; the rerun trigger depends on coverage."""
    snap = results["snapshot"]
    sample = results["sample"]
    boards = sample["boards"]
    total = sum(boards.values())
    growth = boards.get("ChiNext", 0) + boards.get("STAR", 0)
    period = f"样本期 {snap['start'][:7]} 至 {snap['end'][:7]}"
    if _is_full_coverage(total, growth) and growth:
        return (
            f"- 当前合格池 {sample['pool_codes']} 只，{period}、test 窗口仍短；"
            "IC 的统计显著性不足，以上结论不具统计意义，样本期延长后需重跑。"
        )
    return (
        f"- 当前合格池只有 {sample['pool_codes']} 只、回填仍在进行，横截面窄、时间短；"
        "IC 的统计显著性不足，以上结论不具统计意义，数据补齐后必须重跑。"
    )


def _rerun_advice_bullet(results: dict[str, Any]) -> str:
    """Section-7 rerun advice; full coverage has no backfill left to wait for."""
    boards = results["sample"]["boards"]
    total = sum(boards.values())
    growth = boards.get("ChiNext", 0) + boards.get("STAR", 0)
    if _is_full_coverage(total, growth) and growth:
        return (
            "- 字段补齐、样本期延长后按同一代码重跑，先看 test IC 是否维持符号与量级。"
        )
    return "- 数据补齐后按同一代码重跑，先看 test IC 是否维持符号与量级。"


def render_report(results: dict[str, Any]) -> str:
    snap = results["snapshot"]
    split = results["split"]
    stats = results["label_stats"]
    sample = results["sample"]
    # 全报告统一用映射口径（换代码去重）；库级原始计数只在第 2 节 provenance
    # 单列一行，并明确标注「含换代码前的旧代码」，避免同一段里 5326/5327 混用。
    codes_canonical = _canonical_codes(snap, sample)
    rows_canonical = snap.get("rows_canonical")
    lines = [
        "# A 股因子研究首轮报告",
        "",
        f"生成时间：{results['generated_at']}。所有数字由 `python -m research.run` "
        "从快照实际计算，无手填值。",
        "",
        *_coverage_banner(results),
        "## 1. 摘要",
        "",
        f"本轮在快照 {codes_canonical} 只（合格池 {sample['pool_codes']} 只，"
        f"{_boards(sample['pool_boards'])}）、"
        f"{snap['start'][:7]} 至 {snap['end'][:7]} 上检验了 "
        f"{len(results['factors'])} 个因子；"
        "结论只以 test 窗口为准，且受样本窄、时间短、幸存者偏差限制，"
        "**不具统计显著性意义上的可交易结论**。",
        "",
        *_summary_table(results),
        "",
        _summary_cost_note(results),
        "",
        "## 2. 数据与样本",
        "",
        f"- 快照：`{snap['path']}`",
        (
            f"- 行数 {rows_canonical:,}，股票 {codes_canonical} 只"
            if rows_canonical is not None
            else f"- 行数 {snap['rows']:,}，股票 {codes_canonical} 只"
        )
        + f"，日期 {snap['start']} ~ {snap['end']}",
        f"- 文件 mtime `{snap['mtime']}`，大小 {snap['size_bytes']:,} 字节",
        f"- sha256 `{snap['sha256']}`",
        (
            f"- 库级原始计数（provenance）：行 {snap['rows']:,}、代码 {snap['codes']} 只，"
            "含换代码前的旧代码（300114.SZ 与 302132.SZ 各算一行），"
            "因此比上面的映射口径多 1 只；本报告其余数字一律用映射口径。"
            if snap["codes"] != codes_canonical
            else f"- 库级原始计数（provenance）：行 {snap['rows']:,}、代码 {snap['codes']} 只。"
        ),
        f"- 板块构成：深市主板 {sample['boards'].get('SZ main', 0)} 只、"
        f"沪市主板 {sample['boards'].get('SH main', 0)} 只、"
        f"创业板 {sample['boards'].get('ChiNext', 0)} 只、"
        f"科创板 {sample['boards'].get('STAR', 0)} 只",
        f"- 合格池（全样本至少一天合格）{sample['pool_codes']} 只："
        f"{_boards(sample['pool_boards'])}",
        *(
            [
                f"- `is_st` 全 NULL 被排除 {sample['all_null_st_codes']} 只，板块构成 "
                f"{_boards(sample['all_null_st_boards'])}"
            ]
            if sample["all_null_st_codes"]
            else []
        ),
        f"- 数据在 {snap['end']} 前中断 {sample['ended_early']} 只，"
        f"最后观测 ST 状态：ST {sample['ended_last_st']['st']} 只、"
        f"正常 {sample['ended_last_st']['normal']} 只、"
        f"NULL {sample['ended_last_st']['unknown']} 只",
        f"- 行业覆盖 {results['industry_coverage']}/{codes_canonical} 只、"
        f"{results['industry_sectors']} 个板块（当前快照，非历史）",
        f"- train：{split['train_start']} ~ {split['train_end']}（{split['train_days']} 日）；"
        f"test：{split['test_start']} ~ {split['test_end']}（{split['test_days']} 日）；"
        f"切点 {split['cut']}",
        f"- 调仓日 {stats['rebalance_dates_total']} 个，其中 "
        f"{stats['rebalance_sections']} 个有合格池（其余为空或全被过滤），合格池平均 "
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
        "- 交易成本敏感性：每期成本 = `2 × (bps/1e4) × (Top 换手 + Bottom 换手)`，"
        "多空两条腿都按单边 bps 计、双边收费；年化成本 = 每期成本均值 × 52；"
        "净年化 = 毛年化 − 年化成本。",
        "- 极值：只对因子值做截面 1%/99% winsorize，收益不做处理。",
        "- 中性化：契约无市值字段，但可由 `float_shares = volume / (turnover/100)`、"
        "`raw_close = close / adj_factor` 推导流通市值，`log(float_mcap)` 截面回归取残差"
        "作为正式规模中性化版本；这是推导值、有噪声（增发/解禁会跳变），不是库内字段。"
        "行业版本用当前行业快照、存在前视；`log(amount)` 只是流动性代理。"
        "**注意**：推导市值含 `-log(turnover)`，因此对 ABTURN 做规模中性化属于"
        "机械自中性化，不能解读为“规模解释了收益”；ABTURN 只看行业与 amount 代理。"
        "中性化行在 test 截面数 < 30 时显示「—（样本不足）」，不展示具体数字。",
        "- 结论判定：test IC 均值 > 0、ICIR >= 0.15、多空年化 > 0、分组单调性 >= 0.4"
        "（容差 1e-9），且额外要求 G5 >= G4（顶部组不反转）才记为“有效”；"
        "任一不满足按原因记为“无效”或“待定”。",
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
            "### 交易成本敏感性（test，周频）",
            "",
            "每期成本 = `2 × (bps/1e4) × (Top 换手 + Bottom 换手)`，多空两条腿都按单边 "
            "bps 计、双边收费；年化成本 = 每期成本均值 × 52；净年化 = 毛年化 − 年化成本。",
            "",
            *_cost_table(results),
            "",
            _cost_comment(results),
            "",
            "## 5. 样本局限（必读）",
            "",
            _board_coverage_bullet(results),
            "- **幸存者偏差**：股票名单仍取自当前在市列表，已退市股票不在池内，"
            "任何因子都会显得偏好；面板并非纯存活样本"
            f"（{sample['ended_early']} 只在快照结束前中断，其中 "
            f"{sample['ended_last_st']['st']} 只最后观测为 ST，"
            "与退市/长期停牌一致），但名单层面的偏差依然存在。",
            _sample_limitation_bullet(results),
            "- 未考虑涨跌停不可成交、停牌与冲击成本；交易成本只做了按换手线性计费的"
            "敏感性表（5/10/20/30bp 单边），未建模冲击成本、借券费用与滑点，"
            "毛收益仍是理论值。",
            f"- 标签要求 `t+1` 与 `t+1+h` 都有开盘价，信号日后立即停牌的股票被整体剔除"
            f"（{_pct(stats['drop_ratio'], 2)}）。这种剔除不是随机的：停牌常与坏消息相关，"
            "会让空头端看起来更好，多空收益存在向上的方向性偏差。",
            "- 规模中性化使用**推导的流通市值**（`volume/(turnover/100) * close/adj_factor`），"
            "推导值有噪声、增发/解禁会跳变；行业版本使用当前行业快照，存在前视；"
            "`log(amount)` 版本只是流动性代理。",
            *(
                [
                    f"- `is_st` 有 {sample['st_null_rows']:,} 行 NULL、"
                    f"{sample['all_null_st_codes']} 只全 NULL；"
                    "ST 结论只覆盖有历史的部分。"
                ]
                if sample["st_null_rows"] or sample["all_null_st_codes"]
                else []
            ),
            f"- {snap['start']} 是库内左截断起点，上市满 60 日按库内首行推算，"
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
            _rerun_advice_bullet(results),
            "- 补市值、历史行业、退市股与涨跌停可成交性字段，再做真正的市值/行业中性化。",
            "- 因子池扩展：量价背离、盈余动量、分析师修正、资金流；每个新因子先固定参数再看 test。",
            "- 增加 block bootstrap 或 Newey-West 标准误，当前 t 值只作描述。",
            "",
            *_st_section(results),
        ]
    )
    return "\n".join(lines)
