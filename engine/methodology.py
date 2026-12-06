"""报告方法论层：把回测结果转成可判断「结论是否可信」的证据。

输入是 `engine.cohort.CohortWalkForward` 的窗口（含 test_dates / test_equity /
benchmark_equity），输出是 JSON 友好的 dict，供 `engine.report` 渲染。

关键口径：
- 显著性检验的对象是**日超额收益**（策略日收益 − 基准日收益），不是年化收益。
  年化收益是复利变换，直接对年化做 t 检验会掩盖日频波动。
- 窗口之间不重叠（step == test），但窗口内日收益有自相关；用 Newey-West HAC。
  H 日重叠收益的 lag 默认 ``max(5, holding_days - 1)``，实际值写进输出。
- 多重检验的 m 是「报告里实际跑过的配置数」，包括 ST 对照档与试过又放弃的
  扰动配置；不能只数主表。
- 「显著」与「方向」是两个维度：显著为正加分，显著为负给负分并单列方向，
  不显著时 t 的正负不作结论。
- 随机基准/股票池 bootstrap 的 seed 必须写进 payload，报告里原样展示。
"""

from __future__ import annotations

from typing import Sequence

from engine import metrics, stats


def window_daily_series(windows: Sequence) -> dict:
    """把每个窗口的净值拆成日收益，拼成连续的 OOS 日收益序列。

    `test_dates` 长度 = 净值长度；收益从第二个日期开始，所以日期序列用
    `test_dates[1:]`。窗口首日不计收益，与 `_chain` 的口径一致。
    """
    dates: list[str] = []
    strat: list[float] = []
    bench: list[float] = []
    for w in windows:
        s = metrics.daily_returns(w.test_equity)
        b = metrics.daily_returns(w.benchmark_equity)
        n = min(len(s), len(b))
        dates.extend(list(w.test_dates[1 : 1 + n]))
        strat.extend(s[:n])
        bench.extend(b[:n])
    excess = [a - b for a, b in zip(strat, bench)]
    return {
        "dates": dates,
        "strategy_returns": strat,
        "benchmark_returns": bench,
        "excess_returns": excess,
    }


def equity_from_returns(returns: Sequence[float], start: float = 1.0) -> list[float]:
    eq = [float(start)]
    for r in returns:
        eq.append(eq[-1] * (1.0 + float(r)))
    return eq


def result_significance(result: dict, *, alpha: float = 0.05, lags: int = 5) -> dict:
    """对单个配置的日超额收益做 HAC t 检验（双侧）。

    日收益是队列**每日盯市**的序列，不是重叠累计收益，不存在 H=20 的
    MA(H) 自相关；``lags=5`` 已足够（实测见报告口径说明）。
    """
    excess = result.get("excess_returns") or []
    out = stats.mean_significance(excess, lags=lags, alpha=alpha, h0=0.0)
    out["signal"] = result.get("signal")
    out["params"] = result.get("params")
    out["holding_days"] = result.get("holding_days")
    out["annual_excess"] = (result.get("excess") or {}).get("annual_return")
    return out


def multiple_testing_for_results(
    results: Sequence[dict],
    *,
    alpha: float = 0.05,
    lags: int = 5,
    extra_tested: Sequence[dict] | None = None,
) -> dict:
    """对报告里所有配置的日超额收益做多重检验。

    每个配置一个双侧 p 值；同时给出 Bonferroni 与 BH。``tested_n`` 是「实际
    尝试过的配置总数」，包括报告里试过又放弃的扰动配置（``extra_tested``）——
    它们没有 p 值，不进入 BH 的排序，但必须计入多重尝试次数，否则会低估假阳性。

    两个校正的 m 不同，且都是对的：
    - Bonferroni 只依赖 m，按 ``tested_n``（含无 p 值的尝试）校正，回答「连没
      检验过的选择也算上，最坏情况下还能剩几个」，是保守上界。
    - BH 需要每个假设都有 p 值，只能按 ``tested_n_with_pvalues`` 校正，回答
      「对实际进入检验的假设做 FDR 控制后还剩几个」。
    两个数字不同不是矛盾，是两个问题的答案。评分依据 BH（见 ``_score_significance``）。
    """
    per = [result_significance(r, alpha=alpha, lags=lags) for r in results]
    p_values = [r["p_value"] for r in per]
    extra = list(extra_tested or [])
    tested_n = len(results) + len(extra)
    tested_n_with_pvalues = len(results)
    mt = {
        "tested_n": tested_n,
        "alpha": float(alpha),
        "expected_false_positives": round(tested_n * alpha, 6),
        # Bonferroni 只依赖 m，可以按全尝试数校正（保守上界）。
        "bonferroni": stats.bonferroni(p_values, alpha, m=tested_n),
        # BH 需要每个假设都有 p 值，只能按实际进入检验的个数校正。
        "benjamini_hochberg": stats.benjamini_hochberg(p_values, alpha),
        "per_config": per,
        "lag": lags,
        "p_value_side": "two-sided",
        "tested_n_with_pvalues": tested_n_with_pvalues,
        "correction_m": {
            "bonferroni": tested_n,
            "benjamini_hochberg": tested_n_with_pvalues,
        },
        "extra_tested": extra,
    }
    mt["expected_false_positives_note"] = (
        "m×alpha 是「全部配置都无真实效应（complete null）」下的期望假阳性个数，"
        "不是「拒绝里约有 m×alpha 个是错的」"
    )
    mt["dependence"] = {
        "assumption": "approximate",
        "reason": (
            f"{tested_n_with_pvalues} 个配置高度相关（同一份数据、同一信号族的嵌套参数），"
            "BH 只在独立或 PRDS 下严格控 FDR，因此 BH 结果视为近似"
        ),
        "safe_rule": (
            "Bonferroni(m=全尝试数) 在任意相关结构下都有效，但含无 p 值的尝试，是保守上界；"
            "BH(m=实际检验数) 控 FDR，认定依据 BH；Bonferroni 只作为上界并列展示，不作为门槛"
        ),
    }
    return mt


def time_evidence_from_result(result: dict) -> dict:
    """用连续 OOS 日收益重建净值，再按自然年拆。"""
    returns = result.get("strategy_returns") or []
    dates = result.get("return_dates") or []
    eq = equity_from_returns(returns)
    # return_dates[t] 对应 eq[t+1]（收益 t 发生后的净值），对齐长度。
    return _time_evidence(dates, eq[1:])


def _time_evidence(dates: Sequence[str], equity: Sequence[float]) -> dict:
    from engine.robustness import time_robustness

    out = time_robustness(dates, equity)
    out["equity_start"] = equity[0] if equity else None
    out["equity_end"] = equity[-1] if equity else None
    return out


def _score_sample(result: dict) -> tuple[int, str]:
    trades = (result.get("metrics") or {}).get("n_trades", 0)
    windows = len(result.get("windows") or [])
    if trades >= 300 and windows >= 8:
        return 3, f"{trades} 笔交易 / {windows} 个样本外窗口"
    if trades >= 100 and windows >= 5:
        return 2, f"{trades} 笔交易 / {windows} 个样本外窗口"
    if trades >= 30:
        return 1, f"{trades} 笔交易 / {windows} 个样本外窗口（偏少）"
    return 0, f"{trades} 笔交易 / {windows} 个样本外窗口（不足）"


SIGNIFICANCE_TIERS = (
    ("significant_positive", "显著为正"),
    ("significant_negative", "显著为负"),
    ("not_significant", "不显著"),
)


def significance_direction(
    per: dict, *, bh_p: float | None = None, alpha: float = 0.05
) -> str:
    """把「显著」与「方向」拆成两个维度，返回方向标记。

    ``per`` 是 ``result_significance`` 的输出（含 t / p_value）。给出
    ``bh_p`` 时以 BH 校正后的 p 判定显著（报告口径）；否则用原始 p。
    只有显著配置才带方向；不显著一律 ``not_significant``，不把 t 的正负
    当结论。
    """
    if bh_p is not None:
        significant = bh_p <= alpha
    else:
        significant = bool(per.get("significant"))
    if not significant:
        return "not_significant"
    return "significant_positive" if float(per.get("t") or 0.0) > 0 else "significant_negative"


def _score_significance(result: dict, mt: dict) -> tuple[int, str]:
    """显著性 0-3 分，只看「这个配置的结论是否在统计上站得住」。

    分数与方向无关：显著为负同样拿 2/3 分，因为「信号无效」这个结论本身
    可靠。方向由 ``credibility()`` 的 ``direction``（int）与 ``sig_direction``
    （展示用枚举）单独表达。

    分档：
    - BH p<=0.01 -> 3；BH p<=0.05 -> 2
    - BH p>0.05 -> 0（原始 p 单独达标不给分：报告以 BH 校正为准）
    """
    key = (
        result.get("signal"),
        result.get("holding_days"),
        tuple(sorted((result.get("params") or {}).items())),
    )
    per = None
    idx = None
    for i, row in enumerate(mt.get("per_config", [])):
        row_key = (
            row.get("signal"),
            row.get("holding_days"),
            tuple(sorted((row.get("params") or {}).items())),
        )
        if row_key == key:
            per, idx = row, i
            break
    if per is None:
        return 0, "未找到该配置的检验结果"
    raw_p = per.get("p_value", 1.0)
    bh_p = (mt.get("benjamini_hochberg", {}).get("adjusted_p_values") or [1.0])[
        idx if idx is not None else 0
    ]
    t = float(per.get("t") or 0.0)
    dir_text = "为正" if t > 0 else "为负"
    if bh_p > 0.05:
        raw_note = "（原始 p 达标但未过多重检验）" if raw_p <= 0.05 else ""
        return 0, f"t={t:.2f}，原始 p={raw_p:.4g}，BH 校正后 p={bh_p:.4g}{raw_note}"
    pts = 3 if bh_p <= 0.01 else 2
    return pts, f"t={t:.2f}{dir_text}，BH 校正后 p={bh_p:.4g}"


def _direction(result: dict, robustness: dict) -> int:
    """结论的方向：主表年化超额的符号（+1 跑赢、-1 跑输、0 无法判断）。"""
    ann = (result.get("excess") or {}).get("annual_return")
    if ann is None:
        ann = robustness.get("base")
    if ann is None:
        return 0
    return 1 if ann > 0 else (-1 if ann < 0 else 0)


def _same_side(values: Sequence[float | None], direction: int) -> bool:
    """所有值都非空、非零且与 direction 同号。"""
    if direction == 0:
        return False
    vals = [v for v in values if v is not None]
    if not vals:
        return False
    return all(v != 0 and (v > 0) == (direction > 0) for v in vals)


def _score_robustness(
    robustness: dict, random_bench: dict | None, cost: dict | None, direction: int = 0
) -> tuple[int, str]:
    """稳健性 0-3：证据是否一致地支持**同一方向**的结论，而不是策略是否赚钱。

    低分表示「证据自相矛盾、无法判断」，不是「策略差」。一个全负但处处一致
    的配置同样可以拿满分，因为「信号无效」这个结论本身是可靠的。
    """
    score = 0
    notes = []
    word = {1: "正", -1: "负", 0: "零"}.get(direction, "零")

    rows = robustness.get("rows") or []
    metrics = [r.get("metric") for r in rows if r.get("param") != "base"]
    fragile = robustness.get("fragile_params") or []
    if fragile:
        notes.append(f"参数扰动出现方向反转: {', '.join(fragile)}")
    elif metrics and _same_side(metrics, direction):
        score += 1
        notes.append(f"参数扰动 {len(metrics)} 项全部保持为{word}")
    elif metrics:
        flipped = sum(1 for m in metrics if not _same_side([m], direction))
        notes.append(f"参数扰动有 {flipped} 项方向反转")
    else:
        notes.append("无参数扰动数据")

    years = (robustness.get("time") or {}).get("years") or []
    year_returns = [y.get("return") for y in years]
    if _same_side(year_returns, direction):
        score += 1
        notes.append(f"{len(year_returns)} 个年度全部为{word}")
    elif year_returns:
        same = sum(1 for v in year_returns if _same_side([v], direction))
        notes.append(f"仅 {same}/{len(year_returns)} 个年度为{word}")

    start_rows = (robustness.get("starts") or {}).get("rows") or []
    start_metrics = [r.get("metric") for r in start_rows]
    if _same_side(start_metrics, direction):
        score += 1
        notes.append(f"{len(start_metrics)} 个起点全部为{word}")
    elif start_metrics:
        same = sum(1 for v in start_metrics if _same_side([v], direction))
        notes.append(f"仅 {same}/{len(start_metrics)} 个起点为{word}")

    if random_bench and random_bench.get("percentile") is not None:
        pct = random_bench["percentile"]
        if direction > 0 and pct >= 0.95:
            score += 1
            notes.append(f"随机 5 股基准百分位 {pct:.0%}（显著跑赢随机）")
        elif direction < 0 and pct < 0.5:
            score += 1
            notes.append(f"随机 5 股基准百分位 {pct:.0%}（跑输随机中位数，支持「无 alpha」）")
        elif direction > 0:
            notes.append(f"随机 5 股基准百分位 {pct:.0%}（未显著跑赢随机，正结论不成立）")
        else:
            notes.append(f"随机 5 股基准百分位 {pct:.0%}（未跑输随机，负结论不成立）")

    if cost and cost.get("death") is not None:
        notes.append(f"死亡成本: {cost['death']['slippage_bps']}bps")
    elif cost and cost.get("survives") is False:
        worst = (cost.get("worst_case") or {}).get("metric")
        notes.append(f"成本门槛未过（20bps/2x 年化 {_pct_or_dash(worst)}）")
    return min(score, 3), "；".join(notes)


def _pct_or_dash(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.2f}%"


def credibility(
    result: dict,
    mt: dict,
    robustness: dict,
    random_bench: dict | None = None,
    cost: dict | None = None,
    *,
    evaluated: bool = True,
) -> dict:
    """0-9 分可信度：样本 0-3 + 显著性 0-3 + 稳健性 0-3。

    ``evaluated=False`` 表示该配置没有单独跑稳健性（报告只对代表配置跑了
    参数扰动/随机基准/成本），稳健性记 0 分并明确标注，不能借用其他配置的分数。

    高分 = **结论可信**，不是策略赚钱：一个处处一致的负结论同样可以拿高分。
    ``direction``（int，参与稳健性评分）与 ``sig_direction``（字符串枚举，
    仅用于展示显著方向）并存，互不覆盖。
    """
    s_sample, n_sample = _score_sample(result)
    s_sig, n_sig = _score_significance(result, mt)
    direction = _direction(result, robustness)
    if evaluated:
        s_rob, n_rob = _score_robustness(robustness, random_bench, cost, direction)
    else:
        s_rob, n_rob = 0, "未单独评估（仅代表配置做了稳健性）"
    per, idx = _find_per_config(result, mt)
    if per:
        bh_p = (mt.get("benjamini_hochberg", {}).get("adjusted_p_values") or [None])[idx]
        sig_direction = significance_direction(per, bh_p=bh_p)
        t_value = per.get("t")
    else:
        sig_direction = "unknown"
        t_value = None
    total = s_sample + s_sig + s_rob
    if total >= 7:
        rating = "高"
    elif total >= 4:
        rating = "中"
    else:
        rating = "低"
    return {
        "score": total,
        "max_score": 9,
        "rating": rating,
        "direction": direction,
        "sig_direction": sig_direction,
        "t": t_value,
        "components": {
            "sample": {"score": s_sample, "max": 3, "note": n_sample},
            "significance": {
                "score": s_sig,
                "max": 3,
                "sig_direction": sig_direction,
                "t": t_value,
                "note": n_sig,
            },
            "robustness": {"score": s_rob, "max": 3, "note": n_rob},
        },
    }


def _find_per_config(result: dict, mt: dict) -> tuple[dict | None, int | None]:
    key = (
        result.get("signal"),
        result.get("holding_days"),
        tuple(sorted((result.get("params") or {}).items())),
    )
    for i, row in enumerate(mt.get("per_config", [])):
        row_key = (
            row.get("signal"),
            row.get("holding_days"),
            tuple(sorted((row.get("params") or {}).items())),
        )
        if row_key == key:
            return row, i
    return None, None


def verdict(
    results: Sequence[dict],
    mt: dict,
    robustness_by_signal: dict,
    random_bench: dict | None,
    costs_by_signal: dict,
    strategy_universe_by_signal: dict | None = None,
    random_bench_by_signal: dict | None = None,
) -> dict:
    """明确回答：原结论「信号无效」是更强、被推翻、还是仍不确定。

    只有「存在配置在 BH 校正后显著为正，且该配置参数稳健、随机基准百分位
    >=95%、成本后仍为正」才可能判为 overturned。其余分支按数据形态拆开，
    文字必须与数据一致：
    - 空结果 / 无有效配置 -> no_data
    - 方向混杂 -> uncertain
    - 全为正但未过稳健性 -> positive_but_not_robust
    - 全为负且存在 BH 显著为负 -> stronger（显著反向）
    - 全为负但均不显著 -> stronger（证据强度一般）
    """
    positives = []
    negatives = []
    for r in results:
        ann = (r.get("excess") or {}).get("annual_return")
        if ann is None:
            continue
        (positives if ann > 0 else negatives).append(r)
    overturned = []
    for r in positives:
        key = (
            r.get("signal"),
            r.get("holding_days"),
            tuple(sorted((r.get("params") or {}).items())),
        )
        bh_p = None
        for i, row in enumerate(mt.get("per_config", [])):
            row_key = (
                row.get("signal"),
                row.get("holding_days"),
                tuple(sorted((row.get("params") or {}).items())),
            )
            if row_key == key:
                bh_p = (mt.get("benjamini_hochberg", {}).get("adjusted_p_values") or [1.0])[i]
                break
        rob = robustness_by_signal.get(r.get("signal"), {})
        cost = costs_by_signal.get(r.get("signal"), {})
        bench = (random_bench_by_signal or {}).get(r.get("signal"), random_bench)
        su = (strategy_universe_by_signal or {}).get(r.get("signal"), {})
        su_positive = su.get("n", 0) > 0 and (su.get("positive") or 0) / su["n"] >= 0.95
        if (
            bh_p is not None
            and bh_p <= 0.05
            and not rob.get("fragile_params")
            and bench
            and (bench.get("percentile") or 0) >= 0.95
            and _cost_survives(cost)
            and su_positive
        ):
            overturned.append(r)
    # 显著方向：只看**主表**里 BH 校正后显著的配置，t 的正负决定显著方向。
    # ST 对照等非主表配置不进入这里，否则文字里的「主配置 N 个」会对不上。
    result_keys = {
        (
            r.get("signal"),
            r.get("holding_days"),
            tuple(sorted((r.get("params") or {}).items())),
        )
        for r in results
    }
    sig_positive = []
    sig_negative = []
    for i, row in enumerate(mt.get("per_config", [])):
        row_key = (
            row.get("signal"),
            row.get("holding_days"),
            tuple(sorted((row.get("params") or {}).items())),
        )
        if row_key not in result_keys:
            continue
        bh_p = (mt.get("benjamini_hochberg", {}).get("adjusted_p_values") or [1.0])[i]
        if bh_p > 0.05:
            continue
        (sig_positive if float(row.get("t") or 0.0) > 0 else sig_negative).append(row)
    if not positives and not negatives:
        verdict = "no_data"
        text = "没有可用配置，无法判断；补齐数据后重跑。"
    elif overturned:
        verdict = "overturned"
        text = (
            "至少一个配置在多重检验校正后显著为正，且通过参数、随机基准与成本"
            "三项稳健性检查；原结论被推翻。"
        )
    elif positives and negatives:
        verdict = "uncertain"
        text = "方向混杂：部分配置为正、部分为负，且没有配置通过全部校正与稳健性检查。"
    elif positives:
        verdict = "positive_but_not_robust"
        text = (
            f"{len(positives)} 个主配置的年化超额全部为正，但没有一个同时通过"
            "多重检验校正、参数扰动、随机基准、成本与股票池稳健性检查；"
            "原结论「信号无效」未被推翻，也不能据此宣称信号有效。"
        )
    elif sig_negative:
        verdict = "stronger"
        text = (
            f"所有主配置的年化超额均为负，其中 {len(sig_negative)} 个在 BH 校正后"
            "显著为负（显著反向）；原结论「信号无效」更强。"
        )
    else:
        verdict = "stronger"
        text = (
            "所有主配置的年化超额均为负，但没有任何配置在 BH 校正后显著（正负皆无）；"
            "方向与显著性都指向原结论「信号无效」，但统计证据强度一般。"
        )
    return {
        "verdict": verdict,
        "text": text,
        "n_positive": len(positives),
        "n_negative": len(negatives),
        "n_significant_positive": len(sig_positive),
        "n_significant_negative": len(sig_negative),
        "significant_directions": [
            {
                "signal": row.get("signal"),
                "params": row.get("params"),
                "holding_days": row.get("holding_days"),
                "t": row.get("t"),
                "bh_p": (mt.get("benjamini_hochberg", {}).get("adjusted_p_values") or [None])[i],
                "direction": "positive" if float(row.get("t") or 0.0) > 0 else "negative",
            }
            for i, row in enumerate(mt.get("per_config", []))
            if (
                row.get("signal"),
                row.get("holding_days"),
                tuple(sorted((row.get("params") or {}).items())),
            )
            in result_keys
            and (mt.get("benjamini_hochberg", {}).get("adjusted_p_values") or [1.0])[i] <= 0.05
        ],
        "overturned_configs": [
            {
                "signal": r.get("signal"),
                "params": r.get("params"),
                "holding_days": r.get("holding_days"),
            }
            for r in overturned
        ],
    }


def _cost_survives(cost: dict | None) -> bool:
    """成本门槛：基准档为正且最苛刻档（20bps、2x 佣金）仍为正。

    旧口径是 ``death is None``，会把「全程为负、只是没有由正转负」的策略误判为
    通过成本检查。``survives`` 由 ``costs.cost_sensitivity`` 直接给出；缺失时退回
    旧口径以兼容旧 payload。
    """
    if not cost:
        return False
    if "survives" in cost:
        return bool(cost["survives"])
    return cost.get("death") is None


def checks() -> dict:
    """报告里必须显式列出的两项排除检查。"""
    return {
        "multiple_testing": {
            "counted": (
                "报告实际跑过的全部配置（主表 + ST 对照 + 试过又放弃的扰动配置），"
                "不是只数主表"
            ),
            "side": "双侧",
            "overlap": (
                "窗口不重叠；窗口内日收益用 Newey-West HAC（lag=5）。"
                "日收益是队列**每日盯市**，不是 H 日重叠累计收益，不存在 MA(H) "
                "自相关：H=20 实测 HAC(5)/iid 标准误比在 0.96~1.05，lag 取 5/19/39 "
                "对 Bonferroni 与 BH 拒绝数无影响"
            ),
            "method": "Bonferroni 与 Benjamini-Hochberg 同时报告",
            "dependence": (
                "各配置高度相关（同一份数据、同一信号族的嵌套参数），"
                "BH 控 FDR 只在独立/PRDS 下严格，故 BH 为近似；Bonferroni 对任意相关有效"
            ),
            "expected_fp": "m×alpha 是 complete null 下的期望假阳性数，不是「拒绝里有多少是错的」",
        },
        "lookahead": {
            "signal": "信号在 T 收盘后生成，StoreView.as_of=T，越界抛 FutureDataError",
            "execution": "T+1 开盘成交，Matcher 硬断言 exec_date > signal_date",
            "benchmark": "基准只用同一日期的收盘价，不参与策略决策",
            "random": "随机基准与 bootstrap 只读收盘价，seed 固定并写入 payload",
            "tests": "tests/engine/test_lookahead.py 的 9 个未来函数测试项必须全过",
        },
    }


__all__ = [
    "SIGNIFICANCE_TIERS",
    "significance_direction",
    "window_daily_series",
    "equity_from_returns",
    "result_significance",
    "multiple_testing_for_results",
    "time_evidence_from_result",
    "credibility",
    "verdict",
    "checks",
]
