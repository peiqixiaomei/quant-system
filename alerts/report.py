"""收盘复盘与研究报告生成（模板版：确定性模板 + 数据填充）。

硬约束：
- **不接外部大模型**：全部内容由固定模板与当日数据填充，无网络、无 API key。
- **可复现**：同输入同输出。所有集合按稳定键排序，正文不含任何时间戳；
  生成时间只作为落库/接口的独立字段 ``generated_at``，不参与内容哈希。
- **无未来函数**：取数一律走 ``MarketContext``（``as_of = trade_date``），
  调用方应把 ``Dataset`` 裁到 ``trade_date`` 及之前；越界访问抛 ``AsOfViolation``。
- **t 值口径**：只引用 ``alerts/replay.py``（PR #14）的按日聚类 ``t_cluster``，
  不引用 iid t；``t_cluster`` 原样读取，不在本模块重算。

两类报告：
- ``daily_review``：涨跌分布 11 档、涨停梯队、炸板率、预警摘要、风险提示；
- ``research``：当日触发规则的归因（标的数 + 历史回放超额与聚类 t）。
"""
from __future__ import annotations

import json
from typing import Any, Sequence

from alerts.base import DISCLAIMER, SEVERITIES
from alerts.context import (
    Bar,
    Dataset,
    MarketContext,
    sealed_down,
    sealed_up,
    touched_down,
    touched_up,
)
from alerts.engine import DayResult, run_day
from engine.report import FULL_MARKET_CODES, coverage_ratio, is_full_coverage

SCHEMA_VERSION = "1.0"
REPORT_TYPES = ("daily_review", "research")
T_RULE_ANCHOR = "研究参考 · 不可执行 · 未回测"

# 涨跌分布 11 档：与 backend/app/buckets.py 同口径（左闭右开，无重叠无空隙）。
# 两边一致性由 tests/backend/test_reports_api.py 守护。
BUCKETS: list[tuple[str, float | None, float | None]] = [
    ("<=-10", None, -10),
    ("-10~-7", -10, -7),
    ("-7~-5", -7, -5),
    ("-5~-3", -5, -3),
    ("-3~-1", -3, -1),
    ("-1~1", -1, 1),
    ("1~3", 1, 3),
    ("3~5", 3, 5),
    ("5~7", 5, 7),
    ("7~10", 7, 10),
    (">=10", 10, None),
]
BUCKET_SPEC = (
    "pct_chg 11 档：左闭右开 [lo, hi)；<=-10 为 (-inf, -10)，>=10 为 [10, +inf)；"
    "仅统计当日 pct_chg 非 NULL 的样本，NULL 单列计数，不进任何档。"
)
TIERS = (("首板", 1), ("二板", 2), ("三板+", 3))
TIER_SPEC = "首板=board_count 1；二板=2；三板+=board_count ≥3；board_count 缺失单列。"
BREAK_RATE_SPEC = (
    "分子=当日 limit_up_pool 中 limit_type='break'（炸板）家数；"
    "分母=limit_up_pool 中 limit_type 属于 ('up','break') 的家数（当日触板总数）。"
)
LADDER_SOURCE = "limit_up_pool（数据源涨停池；只覆盖部分股票）"
T_METHOD = {
    "name": "cluster_by_trade_date",
    "source": "alerts/replay.py（PR #14 合入的按日聚类口径）",
    "spec": (
        "se = sqrt(G/(G-1) * Σ_g (Σ_{i∈g}(x_i-mean))²) / N，G=触发交易日数；"
        "本报告只引用 t_cluster，不引用 iid t。"
    ),
}


def classify(value: float) -> str:
    for name, lo, hi in BUCKETS:
        if (lo is None or value >= lo) and (hi is None or value < hi):
            return name
    raise ValueError(f"pct_chg {value!r} 未落入任何档位")


def histogram(values: Sequence[float]) -> dict[str, int]:
    out = {name: 0 for name, _, _ in BUCKETS}
    for v in values:
        out[classify(v)] += 1
    return out


def _r(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(float(value), digits)


def _base(report_type: str, trade_date: str, has_data: bool, reason: str | None) -> dict[str, Any]:
    return {
        "report_type": report_type,
        "schema_version": SCHEMA_VERSION,
        "trade_date": trade_date,
        "data_as_of": trade_date,
        "disclaimer": DISCLAIMER,
        "has_data": has_data,
        "no_data_reason": reason,
    }


# ------------------------------------------------------------------ 区块
def _breadth_section(bars: Sequence[Bar]) -> dict[str, Any]:
    raw = [b.pct_chg for b in bars]
    vals = [v for v in raw if v is not None]
    counts = histogram(vals)
    total = sum(counts.values())
    up = sum(1 for v in vals if v > 0)
    down = sum(1 for v in vals if v < 0)
    flat = sum(1 for v in vals if v == 0)
    return {
        "spec": BUCKET_SPEC,
        "buckets": [{"name": name, "count": counts[name]} for name, _, _ in BUCKETS],
        "total": total,
        "sample": len(vals),
        "null_count": len(raw) - len(vals),
        "sum_matches_sample": total == len(vals),
        "up_count": up,
        "down_count": down,
        "flat_count": flat,
    }


def _price_limit_counts(bars: Sequence[Bar]) -> dict[str, int]:
    sealed_up_n = sum(1 for b in bars if sealed_up(b))
    touched_up_n = sum(1 for b in bars if touched_up(b))
    sealed_down_n = sum(1 for b in bars if sealed_down(b))
    touched_down_n = sum(1 for b in bars if touched_down(b))
    return {
        "sealed_up": sealed_up_n,
        "touched_up": touched_up_n,
        "sealed_down": sealed_down_n,
        "touched_down": touched_down_n,
    }


def _limit_ladder_section(
    pool_rows: Sequence[dict[str, Any]], bars: Sequence[Bar]
) -> dict[str, Any]:
    up_rows = [r for r in pool_rows if r.get("limit_type") == "up"]
    break_rows = [r for r in pool_rows if r.get("limit_type") == "break"]
    tier_counts = {name: 0 for name, _ in TIERS}
    unknown = 0
    board_counts: dict[int, int] = {}
    for row in up_rows:
        bc = row.get("board_count")
        if bc is None:
            unknown += 1
            continue
        bc = int(bc)
        board_counts[bc] = board_counts.get(bc, 0) + 1
        if bc == 1:
            tier_counts["首板"] += 1
        elif bc == 2:
            tier_counts["二板"] += 1
        else:
            tier_counts["三板+"] += 1
    numerator = len(break_rows)
    denominator = len(up_rows) + numerator
    price = _price_limit_counts(bars)
    return {
        "source": LADDER_SOURCE,
        "up_total": len(up_rows),
        "break_total": numerator,
        "tier_spec": TIER_SPEC,
        "tiers": [{"tier": name, "count": tier_counts[name]} for name, _ in TIERS],
        "board_counts": [
            {"board_count": k, "count": board_counts[k]} for k in sorted(board_counts)
        ],
        "unknown_board_count": unknown,
        "break_rate": {
            "spec": BREAK_RATE_SPEC,
            "numerator": numerator,
            "denominator": denominator,
            "value": _r(numerator / denominator, 4) if denominator else None,
        },
        "price_check": {
            "spec": "按前收 × (1±幅度) 复算封板/触板（全库当日样本），用于与池口径对照。",
            **price,
            "break_rate": _r(
                (price["touched_up"] - price["sealed_up"]) / price["touched_up"], 4
            )
            if price["touched_up"]
            else None,
        },
    }


def _alerts_section(day: DayResult) -> dict[str, Any]:
    by_rule: dict[str, list[Any]] = {}
    for a in day.alerts:
        by_rule.setdefault(a.rule_id, []).append(a)
    by_severity = []
    for sev in SEVERITIES:
        items = [a for a in day.alerts if a.severity == sev]
        by_severity.append(
            {
                "severity": sev,
                "count": len(items),
                "symbols": sorted({a.symbol for a in items})[:5],
            }
        )
    rules = []
    for rid in sorted(by_rule):
        items = sorted(by_rule[rid], key=lambda a: (a.symbol, a.evidence_key))
        rules.append(
            {
                "rule_id": rid,
                "severity": items[0].severity,
                "count": len(items),
                "symbols": sorted({a.symbol for a in items})[:5],
            }
        )
    return {
        "source": "alerts.engine.run_day（同日重跑结果一致）",
        "total": len(day.alerts),
        "by_severity": by_severity,
        "by_rule": rules,
        "errors": {k: day.errors[k] for k in sorted(day.errors)},
    }


def _signals_section(signal_runs: Sequence[dict[str, Any]] | None) -> dict[str, Any]:
    if signal_runs is None:
        return {
            "provided": False,
            "note": "未提供当日信号结果；本报告不含信号命中明细。",
            "items": [],
        }
    items = []
    for run in sorted(signal_runs, key=lambda r: str(r.get("signal_id"))):
        codes = sorted({str(c) for c in run.get("codes", [])})
        items.append(
            {
                "signal_id": run.get("signal_id"),
                "status": run.get("status"),
                "count": int(run.get("count", len(codes))),
                "symbols": codes[:5],
                "error": run.get("error"),
            }
        )
    return {"provided": True, "note": None, "items": items}


def _covered_codes(dataset: Dataset, as_of: str) -> int:
    """截至 ``as_of``（含）至少有一根 bar 的 distinct code 数。

    不用 ``Dataset.all_codes()``：``Dataset`` 可能含 ``as_of`` 之后的行（回放窗口
    共用同一份数据），直接计数会把未来才出现的代码算进分母，破坏无未来函数约束。
    """
    d = str(as_of)[:10]
    return len({b.code for b in dataset.bars if b.trade_date <= d})


def _coverage(
    dataset: Dataset,
    as_of: str,
    market_pool_size: int | None = None,
    market_pool_covered: int | None = None,
) -> dict[str, Any]:
    """样本覆盖：与 engine 侧同口径的**库级（换代码映射后）**判据，回答「这个库回填完了没有」。

    分母 = 库内股票池（``stock_meta`` 代码按 ``canonical_symbol`` 去重，
    ``market_pool_size``）；分子 = 库内已有日线的代码数（``market_pool_covered``，全表
    计数后同样按映射去重，由调用方传入）。两侧同口径，否则 300114.SZ / 302132.SZ 会让
    分子比分母多 1。不用「截至 ``as_of`` 已上市」做分母：回填按股票整段进行，那种分母
    在回填期会恰好等于分子，比值恒为 1.0，把回填中误判成全量；``stock_meta`` 也没有
    上市日期字段可独立算出时点分母。

    只给 ``Dataset`` 而不给库级分子时（单测/离线调用），分子退化为截至 ``as_of``
    有 bar 的代码数，保持无未来函数约束。
    """
    covered = (
        int(market_pool_covered)
        if market_pool_covered is not None
        else _covered_codes(dataset, as_of)
    )
    fallback = not market_pool_size
    pool = FULL_MARKET_CODES if fallback else int(market_pool_size)
    return {
        "covered": covered,
        "pool": pool,
        "fallback": fallback,
        "ratio": coverage_ratio(covered, pool),
        "full": is_full_coverage(covered, pool),
    }


def _risk_notes(
    breadth: dict[str, Any],
    ladder: dict[str, Any],
    alerts: dict[str, Any],
    bars: Sequence[Bar],
    market_mean: float | None,
    coverage: dict[str, Any],
) -> list[str]:
    notes: list[str] = []
    price = ladder["price_check"]
    if price["sealed_down"]:
        notes.append(
            f"跌停 {price['sealed_down']} 家（价格复算，触板 {price['touched_down']} 家），"
            "注意流动性风险与被动止损。"
        )
    rate = ladder["break_rate"]["value"]
    if rate is not None and rate >= 0.4:
        notes.append(
            f"炸板率 {rate * 100:.1f}%（{ladder['break_rate']['numerator']}/"
            f"{ladder['break_rate']['denominator']}），封板意愿偏弱，追高需谨慎。"
        )
    high = next((x for x in alerts["by_severity"] if x["severity"] == "high"), None)
    if high and high["count"]:
        notes.append(
            f"high 级预警 {high['count']} 条，涉及标的示例：{', '.join(high['symbols'])}。"
        )
    if breadth["up_count"] < breadth["down_count"]:
        notes.append(
            f"涨跌家数偏空：上涨 {breadth['up_count']} / 下跌 {breadth['down_count']}。"
        )
    if market_mean is not None:
        notes.append(f"全市场等权平均涨跌幅 {market_mean:+.2f}%。")
    covered = coverage["covered"]
    pool = coverage["pool"]
    ratio = coverage["ratio"]
    if coverage["full"]:
        notes.append(
            f"样本覆盖：库内覆盖 {covered} 只 / 全市场 {pool} 只（{ratio * 100:.1f}%）；"
            f"当日有行情 {len(bars)} 只（pct_chg 非空 {breadth['sample']} 只），"
            "其余为长期停牌/退市或尚未上市，历史行仍在库。横截面统计基于全市场股票池。"
        )
    else:
        notes.append(
            f"样本覆盖：库内覆盖 {covered} 只 / 全市场 {pool} 只（{ratio * 100:.1f}%）；"
            f"当日有行情 {len(bars)} 只（pct_chg 非空 {breadth['sample']} 只）；"
            "stock_daily 仍在回填，横截面统计有偏，结论在数据补齐后需重跑。"
        )
    if coverage["fallback"]:
        notes.append(
            f"全市场分母为回退值：库内 stock_meta 缺失或为空，分母回退为历史常量 {pool} 只，"
            "覆盖率判断可能失真，需以库内主数据为准复核。"
        )
    notes.append("报告为研究参考，不可执行；未回测，不构成投资建议。")
    return notes


# ------------------------------------------------------------------ 日报
def build_daily_review(
    dataset: Dataset,
    trade_date: str,
    day_result: DayResult | None = None,
    signal_runs: Sequence[dict[str, Any]] | None = None,
    pool_rows: Sequence[dict[str, Any]] | None = None,
    market_pool_size: int | None = None,
    market_pool_covered: int | None = None,
) -> dict[str, Any]:
    """收盘复盘报告。``pool_rows`` 为当日 limit_up_pool 行（由调用方按 as-of 读取）。

    覆盖判据与 engine 侧同口径（**库级、换代码映射后**）：分母 = 库内股票池
    ``market_pool_size``（``stock_meta`` 代码去重），分子 = 库内已有日线的代码数
    ``market_pool_covered``（全表计数后同样去重，由调用方传入）。判据回答的是「库回填
    完了没有」，不是「当日横截面有多宽」；当日 bars 数单独写在正文里。分母缺失时回退
    5327 并注明。
    """
    ctx = MarketContext(dataset, trade_date)
    bars = ctx.bars(trade_date) if ctx.is_trading_day(trade_date) else []
    if not bars:
        content = _base(
            "daily_review", trade_date, False,
            f"canonical 库在 {trade_date} 无行情数据（stock_daily 无该 trade_date 的行）。",
        )
        content.update(
            {
                "universe": {"rows": 0, "pct_chg_non_null": 0, "null_pct_chg": 0},
                "breadth": _breadth_section([]),
                "limit_ladder": _limit_ladder_section([], []),
                "alerts": _alerts_section(day_result or DayResult(trade_date=trade_date)),
                "signals": _signals_section(signal_runs),
                "risk_notes": [
                    f"{trade_date} 无行情数据，无法生成涨跌分布、涨停梯队与预警摘要。",
                    "报告为研究参考，不可执行；未回测，不构成投资建议。",
                ],
            }
        )
        return content

    day = day_result or run_day(dataset, trade_date)
    breadth = _breadth_section(bars)
    ladder = _limit_ladder_section(list(pool_rows or []), bars)
    alerts = _alerts_section(day)
    content = _base("daily_review", trade_date, True, None)
    content.update(
        {
            "universe": {
                "rows": len(bars),
                "pct_chg_non_null": breadth["sample"],
                "null_pct_chg": breadth["null_count"],
            },
            "breadth": breadth,
            "limit_ladder": ladder,
            "alerts": alerts,
            "signals": _signals_section(signal_runs),
            "risk_notes": _risk_notes(
                breadth,
                ladder,
                alerts,
                bars,
                ctx.market_mean_pct(trade_date),
                _coverage(dataset, trade_date, market_pool_size, market_pool_covered),
            ),
        }
    )
    return content


# ------------------------------------------------------------------ 研究报告
def _history_for(
    rule_id: str, replay_table: Sequence[dict[str, Any]] | None
) -> dict[str, Any] | None:
    if replay_table is None:
        return None
    row = next((r for r in replay_table if r.get("rule_id") == rule_id), None)
    if row is None:
        return None
    horizons = []
    for n in sorted(int(k) for k in row.get("by_horizon", {})):
        h = row["by_horizon"][str(n)]
        horizons.append(
            {
                "n": n,
                "samples": h.get("n"),
                "clusters": h.get("n_clusters"),
                "abs_mean_pct": h.get("abs_mean_pct"),
                "market_mean_pct": h.get("market_mean_pct"),
                "excess_pct": h.get("excess_pct"),
                "excess_se_cluster_pct": h.get("excess_se_cluster_pct"),
                "t_cluster": h.get("t_cluster"),
                "win_excess_pct": h.get("win_excess_pct"),
            }
        )
    return {
        "hits": row.get("hits"),
        "hit_days": row.get("hit_days"),
        "symbols": row.get("symbols"),
        "scope": row.get("scope"),
        "by_horizon": horizons,
    }


def build_research(
    dataset: Dataset,
    trade_date: str,
    day_result: DayResult | None = None,
    replay_table: Sequence[dict[str, Any]] | None = None,
    replay_window: dict[str, Any] | None = None,
    market_pool_size: int | None = None,
    market_pool_covered: int | None = None,
) -> dict[str, Any]:
    """研究报告：当日触发规则的归因 + 历史回放超额/聚类 t。

    回填判据与 ``build_daily_review`` 同口径（库级、换代码映射后）：库内已有日线的
    代码数（去重） / ``market_pool_size``（``stock_meta`` 代码去重）。
    """
    ctx = MarketContext(dataset, trade_date)
    has_bars = ctx.is_trading_day(trade_date) and bool(ctx.bars(trade_date))
    day = day_result or (
        run_day(dataset, trade_date) if has_bars else DayResult(trade_date=trade_date)
    )
    if not has_bars:
        content = _base(
            "research", trade_date, False,
            f"canonical 库在 {trade_date} 无行情数据（stock_daily 无该 trade_date 的行）。",
        )
        content.update(
            {
                "t_method": T_METHOD,
                "replay_window": replay_window,
                "triggered_rule_count": 0,
                "rules": [],
                "untriggered_rules": [],
                "risk_notes": [
                    f"{trade_date} 无行情数据，当日没有可归因的预警规则。",
                    "报告为研究参考，不可执行；未回测，不构成投资建议。",
                ],
            }
        )
        return content

    from alerts.rules import all_rules

    by_rule: dict[str, list[Any]] = {}
    for a in day.alerts:
        by_rule.setdefault(a.rule_id, []).append(a)
    rules = []
    for rid in sorted(by_rule):
        items = by_rule[rid]
        spec = all_rules()[rid].spec
        rules.append(
            {
                "rule_id": rid,
                "name": spec.name,
                "severity": spec.severity,
                "scope": spec.scope,
                "status": spec.status,
                "hits_on_date": len(items),
                "symbols_on_date": len({a.symbol for a in items}),
                "sample_symbols": sorted({a.symbol for a in items})[:5],
                "history": _history_for(rid, replay_table),
            }
        )
    triggered = set(by_rule)
    untriggered = sorted(rid for rid in all_rules() if rid not in triggered)
    content = _base("research", trade_date, True, None)
    n_bars = len(ctx.bars(trade_date))
    cov = _coverage(dataset, trade_date, market_pool_size, market_pool_covered)
    covered, pool, ratio = cov["covered"], cov["pool"], cov["ratio"]
    if cov["full"]:
        coverage_note = (
            f"样本覆盖：库内覆盖 {covered} 只 / 全市场 {pool} 只（{ratio * 100:.1f}%）；"
            f"当日有行情 {n_bars} 只，其余为长期停牌/退市或尚未上市，历史行仍在库。"
            "回放窗口基于全市场股票池。"
        )
    else:
        coverage_note = (
            f"样本覆盖：库内覆盖 {covered} 只 / 全市场 {pool} 只（{ratio * 100:.1f}%），"
            "stock_daily 仍在回填，回放窗口样本不足全市场，结论在数据补齐后需重跑。"
        )
    if cov["fallback"]:
        coverage_note += (
            f" 全市场分母为回退值：库内 stock_meta 缺失或为空，分母回退为历史常量 {pool} 只。"
        )
    content.update(
        {
            "t_method": T_METHOD,
            "replay_window": replay_window,
            "triggered_rule_count": len(rules),
            "rules": rules,
            "untriggered_rules": untriggered,
            "risk_notes": [
                "回放统计基于历史样本，未考虑交易成本、涨跌停无法成交与停牌，绝对收益不可直接当策略收益。",
                coverage_note,
                "报告为研究参考，不可执行；未回测，不构成投资建议。",
            ],
        }
    )
    return content


def build_report(report_type: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    if report_type == "daily_review":
        return build_daily_review(*args, **kwargs)
    if report_type == "research":
        return build_research(*args, **kwargs)
    raise ValueError(f"未知报告类型 {report_type!r}，可选 {REPORT_TYPES}")


# ------------------------------------------------------------------ 渲染
def render_markdown(content: dict[str, Any]) -> str:
    """确定性 markdown 渲染（不含时间戳，便于同输入对比）。"""
    lines = [
        f"# {'收盘复盘' if content['report_type'] == 'daily_review' else '研究报告'}"
        f" · {content['trade_date']}",
        "",
        f"**{content['disclaimer']}** · 数据截至 {content['data_as_of']}",
        "",
    ]
    if not content["has_data"]:
        lines += [f"> 无数据：{content['no_data_reason']}", ""]
    if content["report_type"] == "daily_review":
        b = content["breadth"]
        lines += ["## 涨跌分布（11 档）", "", f"口径：{b['spec']}", "",
                  "| 档位 | 家数 |", "|---|---:|"]
        lines += [f"| {x['name']} | {x['count']} |" for x in b["buckets"]]
        lines += [
            "",
            f"合计 {b['total']} 家；样本（pct_chg 非空）{b['sample']} 家；"
            f"NULL {b['null_count']} 家；合计=样本：{'是' if b['sum_matches_sample'] else '否'}。",
            f"上涨 {b['up_count']} / 下跌 {b['down_count']} / 平盘 {b['flat_count']}。",
            "",
        ]
        lad = content["limit_ladder"]
        lines += ["## 涨停梯队", "", f"来源：{lad['source']}；{lad['tier_spec']}", "",
                  "| 梯队 | 家数 |", "|---|---:|"]
        lines += [f"| {t['tier']} | {t['count']} |" for t in lad["tiers"]]
        br = lad["break_rate"]
        pc = lad["price_check"]
        pc_rate = pc["break_rate"]
        pc_rate_txt = "%.1f%%" % (pc_rate * 100) if pc_rate is not None else "N/A"
        lines += [
            "",
            f"涨停 {lad['up_total']} 家，炸板 {lad['break_total']} 家；"
            f"炸板率 {('%.1f%%' % (br['value'] * 100)) if br['value'] is not None else 'N/A'}"
            f"（{br['numerator']}/{br['denominator']}）。",
            f"口径：{br['spec']}",
            f"价格复算对照：封板 {pc['sealed_up']} / 触板 "
            f"{pc['touched_up']}，炸板率 "
            f"{pc_rate_txt}。",
            "",
        ]
        al = content["alerts"]
        lines += ["## 预警摘要", "", f"共 {al['total']} 条。", "",
                  "| severity | 条数 | 代表标的 |", "|---|---:|---|"]
        lines += [
            f"| {x['severity']} | {x['count']} | {', '.join(x['symbols']) or '-'} |"
            for x in al["by_severity"]
        ]
        lines += ["", "| 规则 | severity | 条数 | 代表标的 |", "|---|---|---:|---|"]
        lines += [
            f"| {x['rule_id']} | {x['severity']} | {x['count']} | "
            f"{', '.join(x['symbols']) or '-'} |"
            for x in al["by_rule"]
        ]
        sig = content["signals"]
        lines += ["", "## 信号结果", ""]
        if not sig["provided"]:
            lines.append(sig.get("note") or "未提供当日信号结果。")
        else:
            lines += ["| 信号 | 状态 | 命中 | 示例 |", "|---|---|---:|---|"]
            lines += [
                f"| {x['signal_id']} | {x['status']} | {x['count']} | "
                f"{', '.join(x['symbols']) or '-'} |"
                for x in sig["items"]
            ]
        lines += ["", "## 风险提示", ""]
        lines += [f"- {n}" for n in content["risk_notes"]]
    else:
        lines += [f"t 值口径：{content['t_method']['spec']}", ""]
        w = content.get("replay_window")
        if w:
            lines += [
                f"回放窗口：{w['start']} ~ {w['end']}（{w['trading_days']} 个交易日）；"
                f"来源：{content['t_method'].get('source', 'alerts/replay.py')}。",
                "",
            ]
        if content["rules"]:
            lines += ["| 规则 | 名称 | 当日标的 | 持有期 | 样本 | 聚类数 | 超额 | t(cluster) |",
                      "|---|---|---:|---:|---:|---:|---:|---:|"]
            for rule in content["rules"]:
                hist = rule["history"]
                if not hist or not hist["by_horizon"]:
                    lines.append(
                        f"| {rule['rule_id']} | {rule['name']} | "
                        f"{rule['symbols_on_date']} | - | - | - | - | - |"
                    )
                    continue
                for h in hist["by_horizon"]:
                    lines.append(
                        f"| {rule['rule_id']} | {rule['name']} | {rule['symbols_on_date']} | "
                        f"{h['n']}d | {h['samples']} | {h['clusters']} | "
                        f"{h['excess_pct']:+.2f}% | {h['t_cluster']:+.2f} |"
                    )
        else:
            lines.append("当日无触发规则。")
        lines += ["", "## 风险提示", ""]
        lines += [f"- {n}" for n in content["risk_notes"]]
    lines.append("")
    return "\n".join(lines)


def canonical_json(content: dict[str, Any]) -> str:
    """稳定序列化：键排序、无多余空白；内容不含时间戳。"""
    return json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
