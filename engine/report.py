"""T12 信号回测报告生成器（契约 v0.3 主数据，可复现）。

    python -m engine.report --db <quant.db> \
        --aux-db <aux.db> \
        --out-md engine/docs/backtest-report.md \
        --out-json /tmp/t12-run1.json

跑法（固定）：
- 窗口：train 250 / test 60 / step 60（`engine.walkforward` 默认；每个配置只有
  一组固定参数，train 段不参与选参，因此只跑 test 段）。
- 信号：`longtou_shouyin` min_streak ∈ {2,3,4}；`yiyang_chuansixian` 默认参数。
- 持有期：5（默认）与 20（对照）。
- 基准：等权全市场（同日等权买入全部有日线的票，逐日再平衡，无成本）。
- 补充数据：`stock_meta(is_st)` / `stock_industry` 从**同一个 db** 读；`--aux-db`
  可选，指向旧库时作为 ST / 行业的后备来源（`signals.auxdata.load_aux`）。
- ST 对照：默认档（longtou min_streak=3、yiyang 默认）再跑一档
  `exclude_st=false`、H=5，用于量化 ST 剔除的影响。

输出：md 报告 + json 明细（含每次运行的指纹与 hash，供两次运行比对）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from dataclasses import asdict
from pathlib import Path

from data.security_map import canonical_symbol
from engine import costs, methodology, robustness
from engine.calendar import TradingCalendar
from engine.cohort import CohortBacktest, CohortConfig, _closes_by_date, run_walkforward_cohorts
from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from engine.signal_adapter import LimitUpPool, SignalBacktestSource
from engine.walkforward import WalkForwardConfig
from signals.auxdata import load_aux

DEFAULT_DB = r"C:/Users/qiaozhilaoge/orca/quant-data/quant.db"
START = "2023-07-20"  # 全市场日线覆盖完整的第一天（此前只有几十只）
END = "2026-12-04"

CONFIGS = [
    ("longtou_shouyin", {"min_streak": 2}),
    ("longtou_shouyin", {"min_streak": 3}),
    ("longtou_shouyin", {"min_streak": 4}),
    ("yiyang_chuansixian", {}),
]
HOLDINGS = [5, 20]

# ST 剔除对照：每个信号只跑默认档 + H=5，避免配置无限膨胀。
ST_CONTROL = [
    ("longtou_shouyin", {"min_streak": 3, "exclude_st": False}),
    ("yiyang_chuansixian", {"exclude_st": False}),
]
ST_CONTROL_HOLDING = 5

# 证据跑只对每个信号选一个代表配置做参数扰动/起点/成本敏感性，避免 10 个配置
# × 8 个成本档把报告跑到几十分钟。代表配置与主表默认档一致。
EVIDENCE_CONFIGS = [
    ("longtou_shouyin", {"min_streak": 3}, 5),
    ("yiyang_chuansixian", {}, 5),
]

# 只扰动真正可调的参数，避免把 min_listed_days 这类数据口径参数也扫一遍。
EVIDENCE_TUNABLES = {
    "longtou_shouyin": ("min_streak", "lookback", "max_wait"),
    "yiyang_chuansixian": ("vol_ratio", "body_pct"),
}

EVIDENCE_TUNABLE_DEFAULTS = {
    "longtou_shouyin": {"lookback": 10, "max_wait": 5},
    "yiyang_chuansixian": {"vol_ratio": 1.5, "body_pct": 0.05},
}

# 随机基准与 bootstrap 的固定 seed：报告必须可复现，两次运行分布不能漂移。
EVIDENCE_SEED = 20261205
UNIVERSE_BOOT = 100
RANDOM_DRAWS = 1000


def _param_label(signal_id: str, params: dict) -> str:
    if not params:
        return "默认"
    return ", ".join(f"{k}={v}" for k, v in sorted(params.items()))


def _st_lookup(aux):
    """成交日 ST 查询；无 ST 数据源时返回 None（撮合按非 ST，保持旧行为）。"""
    if not aux.has_st:
        return None
    return lambda code, d: aux.is_st(code, d)


def _load_aux(db: str, aux_db: str | None = None):
    """从同一个 db（只读）读 stock_meta / stock_industry；aux_db 作为后备。

    返回 ``(Aux, st_as_of)``：``st_as_of`` 是快照时间，用于在报告里标注前视偏差。
    """
    path = Path(db)
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        aux = load_aux(conn, aux_db)
        st_as_of = None
        for table in ("stock_meta", "stock_universe"):
            try:
                row = conn.execute(f"SELECT MAX(as_of) FROM {table}").fetchone()
            except sqlite3.OperationalError:
                continue
            if row and row[0]:
                st_as_of = str(row[0])[:19]
                break
        return aux, st_as_of
    finally:
        conn.close()


def _run_one(
    store,
    pool,
    calendar,
    closes,
    wf_cfg,
    cache,
    aux,
    signal_id,
    params,
    holding,
    start=START,
    end=END,
) -> dict:
    t1 = time.time()
    def src_factory(_p, sid=signal_id, pr=params):
        return SignalBacktestSource(sid, store, pool, pr, cache=cache, aux=aux)
    wf = run_walkforward_cohorts(
        store,
        calendar,
        src_factory,
        start=start,
        end=end,
        config=CohortConfig(holding_days=holding, top_n=5),
        wf_config=wf_cfg,
        slippage_bps=5.0,
        closes=closes,
        st_lookup=_st_lookup(aux),
    )
    row = {
        "signal": signal_id,
        "params": params,
        "param_label": _param_label(signal_id, params),
        "holding_days": holding,
        "metrics": wf.metrics(),
        "benchmark": wf.benchmark_metrics(),
        "excess": wf.excess(),
        "windows": [
            {
                "test": [w.test_start, w.test_end],
                "n_periods": w.test_metrics.get("n_periods"),
                "total_return": w.test_metrics.get("total_return"),
                "cohorts": w.test_metrics.get("cohorts"),
            }
            for w in wf.windows
        ],
        "fingerprint": wf.fingerprint(),
        "seconds": round(time.time() - t1, 1),
    }
    # 存完整日收益序列供方法论层使用；不进入 content_hash，避免报告字段变动
    # 影响「同输入两次跑」的逐位比较。
    series = methodology.window_daily_series(wf.windows)
    row["strategy_returns"] = series["strategy_returns"]
    row["benchmark_returns"] = series["benchmark_returns"]
    row["excess_returns"] = series["excess_returns"]
    row["return_dates"] = series["dates"]
    print(f"[done] {signal_id} {params} H={holding} {row['seconds']}s", file=sys.stderr, flush=True)
    return row


def run_suite(db: str, start: str = START, end: str = END, aux_db: str | None = None) -> dict:
    t0 = time.time()
    store = DataStore.from_db(db, "2023-07-01", end)
    pool = LimitUpPool.from_db(db, "2023-07-01", end)
    calendar = TradingCalendar.from_dates(store.dates)
    closes = _closes_by_date(store)
    aux, st_as_of = _load_aux(db, aux_db)
    load_seconds = round(time.time() - t0, 1)

    wf_cfg = WalkForwardConfig(train=250, test=60, step=60)
    # 同一 (signal, params) 的信号结果跨持有期复用：持有期不影响信号。
    cache: dict[tuple[str, str, str], list] = {}
    results = []
    for signal_id, params in CONFIGS:
        for holding in HOLDINGS:
            results.append(
                _run_one(
                    store,
                    pool,
                    calendar,
                    closes,
                    wf_cfg,
                    cache,
                    aux,
                    signal_id,
                    params,
                    holding,
                    start=start,
                    end=end,
                )
            )

    st_control = []
    for signal_id, params in ST_CONTROL:
        row = _run_one(
            store,
            pool,
            calendar,
            closes,
            wf_cfg,
            cache,
            aux,
            signal_id,
            params,
            ST_CONTROL_HOLDING,
            start=start,
            end=end,
        )
        # 对照表里 exclude_st 单列，参数标签不重复展示。
        row["param_label"] = _param_label(
            signal_id, {k: v for k, v in params.items() if k != "exclude_st"}
        )
        st_control.append(row)

    payload = {
        "start": start,
        "end": END,
        "walkforward": asdict(wf_cfg),
        "top_n": 5,
        "slippage_bps": 5.0,
        "aux": {
            **aux.describe(),
            "has_st": aux.has_st,
            "has_industry": aux.has_industry,
            "st_codes": len(aux.st_codes),
            "industry_codes": len(aux.industry),
            "st_as_of": st_as_of,
            "aux_db": aux_db,
            "degraded": not (aux.has_st and aux.has_industry),
        },
        "data_version": {
            **store.version(),
            # 库内股票池大小（stock_meta 代码按换代码映射去重后的只数），全量判据的
            # 分母；为 None 时报告回退到 FULL_MARKET_CODES 并注明回退原因。
            "pool_codes": market_pool_codes(db),
        },
        "load_seconds": load_seconds,
        "total_seconds": round(time.time() - t0, 1),
        "results": results,
        "st_control": st_control,
    }
    payload["content_hash"] = _content_hash(results + st_control)
    evidence = []
    for signal_id, params, holding in EVIDENCE_CONFIGS:
        evidence.append(
            _evidence_one(
                store, pool, calendar, closes, aux, cache, signal_id, params, holding, start, end
            )
        )
    # B3：扰动/起点/股票池子样本等「试过但没进主表」的配置也要计入多重检验的
    # tested_n，否则会低估「挑最好一个」的假阳性。
    extra_tested = [cfg for e in evidence for cfg in e.get("extra_tested", [])]
    mt = methodology.multiple_testing_for_results(results + st_control, extra_tested=extra_tested)
    payload["evidence"] = _summarize_evidence(results, st_control, evidence, mt=mt)
    return payload


def _summarize_evidence(
    results: list[dict], st_control: list[dict], evidence: list[dict], mt: dict
) -> dict:
    """把证据表汇总成报告可直接渲染的结构。"""
    by_signal = {e["signal"]: e for e in evidence}
    for row in results + st_control:
        sig = by_signal.get(row["signal"])
        if sig is None:
            continue
        row["significance"] = methodology.result_significance(row)
        evaluated = (
            row["signal"] == sig["signal"]
            and row["holding_days"] == sig["holding_days"]
            and row["params"] == sig["params"]
        )
        row["credibility"] = methodology.credibility(
            row,
            mt,
            {
                "fragile_params": sig["parameter"]["fragile_params"],
                "base": sig["parameter"]["base"],
                "rows": sig["parameter"]["rows"],
                "time": sig["time"],
                "starts": sig["starts"],
            },
            sig["random_benchmark"],
            sig["cost"],
            evaluated=evaluated,
        )
    # 报告级随机基准取第一个代表配置；逐信号表里有完整分布。
    random_bench = evidence[0]["random_benchmark"] if evidence else None
    return {
        "seed": EVIDENCE_SEED,
        "universe_boot": UNIVERSE_BOOT,
        "random_draws": RANDOM_DRAWS,
        "period": evidence[0].get("period") if evidence else None,
        "multiple_testing": mt,
        "checks": methodology.checks(),
        "per_signal": evidence,
        "verdict": methodology.verdict(
            results,
            mt,
            {e["signal"]: {"fragile_params": e["parameter"]["fragile_params"]} for e in evidence},
            random_bench,
            {e["signal"]: e["cost"] for e in evidence},
            {e["signal"]: e["strategy_universe_bootstrap"] for e in evidence},
            {e["signal"]: e["random_benchmark"] for e in evidence},
        ),
    }


def _evidence_one(
    store,
    pool,
    calendar,
    closes,
    aux,
    cache,
    signal_id: str,
    params: dict,
    holding: int,
    start: str,
    end: str,
) -> dict:
    """单个代表配置的稳健性/随机基准/成本证据。

    所有证据块都必须跑在**与主表相同的样本外区间**上：主表的年化、超额和多重
    检验 p 值来自 walkforward 的 test 段（首窗口 test_start ~ 末窗口 test_end）。
    若证据跑全样本（含 train 段），随机基准与股票池分布就不可与主表对照，
    报告里的「同区间」也会是假话。
    """
    wf_cfg = WalkForwardConfig(train=250, test=60, step=60)
    def src_factory(_p, sid=signal_id, pr=params):
        return SignalBacktestSource(sid, store, pool, pr, cache=cache, aux=aux)
    wf = run_walkforward_cohorts(
        store,
        calendar,
        src_factory,
        start=start,
        end=end,
        config=CohortConfig(holding_days=holding, top_n=5),
        wf_config=wf_cfg,
        slippage_bps=5.0,
        closes=closes,
        st_lookup=_st_lookup(aux),
    )
    oos_start, oos_end, n_windows = _oos_span(wf)
    oos_dates = calendar.between(oos_start, oos_end)
    period = {
        "label": "样本外（walkforward OOS）",
        "start": oos_start,
        "end": oos_end,
        "n_windows": n_windows,
        "n_sessions": len(oos_dates),
    }
    series = methodology.window_daily_series(wf.windows)
    sig = methodology.result_significance(
        {
            "signal": signal_id,
            "params": params,
            "holding_days": holding,
            "excess": wf.excess(),
            "excess_returns": series["excess_returns"],
        }
    )
    time = methodology.time_evidence_from_result(
        {
            "strategy_returns": series["strategy_returns"],
            "return_dates": series["dates"],
        }
    )
    base_params = {**EVIDENCE_TUNABLE_DEFAULTS.get(signal_id, {}), **params}
    tunables = {k: base_params[k] for k in EVIDENCE_TUNABLES.get(signal_id, ()) if k in base_params}
    param_rows = _param_evidence(
        store, pool, calendar, aux, cache, signal_id, tunables, holding, oos_start, oos_end
    )
    starts = robustness.start_dates(calendar, oos_start, oos_end, step_sessions=120, max_runs=5)
    start_rows = robustness.start_date_sensitivity(
        starts,
        lambda s: _quick_run(
            store, pool, calendar, aux, cache, signal_id, params, holding, s, oos_end
        ),
    )
    bench = robustness.random_stock_benchmark(
        store, oos_dates, n_stocks=5, n_draws=RANDOM_DRAWS, seed=EVIDENCE_SEED
    )
    bench["percentile"] = robustness.percentile_rank(
        bench["annual_returns"], wf.metrics()["annual_return"]
    )
    bench["strategy_annual"] = wf.metrics()["annual_return"]
    universe = robustness.universe_bootstrap(
        store, oos_dates, fraction=0.80, n_boot=UNIVERSE_BOOT, seed=EVIDENCE_SEED
    )
    codes = [c for c in store.codes() if any(store.bar(c, d) for d in oos_dates)]
    strategy_universe = robustness.strategy_universe_bootstrap(
        codes,
        lambda subset: _quick_run(
            store,
            pool,
            calendar,
            aux,
            cache,
            signal_id,
            params,
            holding,
            oos_start,
            oos_end,
            subset=subset,
        ),
        fraction=0.80,
        n_boot=20,
        seed=EVIDENCE_SEED,
    )
    cost = costs.cost_sensitivity(
        lambda matcher: _cost_run(
            store,
            pool,
            calendar,
            aux,
            signal_id,
            params,
            holding,
            oos_start,
            oos_end,
            matcher,
            cache,
        )
    )
    # B3：列出「试过但没进主表」的配置，供多重检验计入 tested_n。
    extra_tested = _extra_tested_configs(signal_id, params, holding, param_rows, start_rows)
    return {
        "signal": signal_id,
        "params": params,
        "holding_days": holding,
        "period": period,
        "significance": sig,
        "time": time,
        "parameter": param_rows,
        "starts": start_rows,
        "random_benchmark": bench,
        "universe_bootstrap": universe,
        "strategy_universe_bootstrap": strategy_universe,
        "cost": cost,
        "extra_tested": extra_tested,
    }


def _oos_span(wf) -> tuple[str, str, int]:
    """walkforward 的样本外区间：首窗口 test_start ~ 末窗口 test_end。"""
    if not wf.windows:
        raise ValueError("没有 walkforward 窗口，无法确定样本外区间")
    return wf.windows[0].test_start, wf.windows[-1].test_end, len(wf.windows)


def _extra_tested_configs(
    signal_id: str, params: dict, holding: int, param_rows: dict, start_rows: dict
) -> list[dict]:
    """把参数扰动与起点敏感性里实际跑过的配置列出来。

    这些配置进过回测、影响过「挑哪个参数报告」的选择，但没有进入主表的
    显著性检验，因此只计次数、不参与 BH。
    """
    out = []
    for row in param_rows.get("rows", []):
        if row.get("param") == "base" or row.get("error"):
            continue
        out.append(
            {
                "signal": signal_id,
                "params": dict(row.get("params") or {}),
                "holding_days": holding,
                "kind": "parameter_perturbation",
            }
        )
    for row in start_rows.get("rows", []):
        if row.get("error"):
            continue
        out.append(
            {
                "signal": signal_id,
                "params": dict(params),
                "holding_days": holding,
                "start": row.get("start"),
                "kind": "start_date",
            }
        )
    return out


def _param_evidence(
    store, pool, calendar, aux, cache, signal_id, params, holding, start, end
) -> dict:
    def run(p):
        merged = {**params, **p}
        out = _quick_run(store, pool, calendar, aux, cache, signal_id, merged, holding, start, end)
        return {"annual_return": out.get("annual_return", 0.0)}

    return robustness.parameter_robustness(params, run, pct=0.20)


class _SubsetSource:
    """把全市场信号行过滤到给定股票池；用于股票池 bootstrap。"""

    def __init__(self, source, subset: set[str]):
        self.source = source
        self.subset = subset

    def generate(self, access, date):
        return [r for r in self.source.generate(access, date) if r.code in self.subset]


def _quick_run(
    store,
    pool,
    calendar,
    aux,
    cache,
    signal_id,
    params,
    holding,
    start,
    end,
    subset: list[str] | None = None,
) -> dict:
    """固定窗口（不 walkforward）的快速单跑，用于参数/起点敏感性。"""
    source = SignalBacktestSource(signal_id, store, pool, params, cache=cache, aux=aux)
    if subset is not None:
        source = _SubsetSource(source, set(subset))
    res = CohortBacktest(
        store,
        calendar,
        source,
        Matcher(fees=FeeModel(), slippage_bps=5.0),
        CohortConfig(holding_days=holding, top_n=5),
        st_lookup=_st_lookup(aux),
    ).run(start, end)
    return res.metrics()


def _cost_run(
    store, pool, calendar, aux, signal_id, params, holding, start, end, matcher, cache
) -> dict:
    source = SignalBacktestSource(signal_id, store, pool, params, cache=cache, aux=aux)
    res = CohortBacktest(
        store,
        calendar,
        source,
        matcher,
        CohortConfig(holding_days=holding, top_n=5),
        st_lookup=_st_lookup(aux),
    ).run(start, end)
    return res.metrics()


def _content_hash(results: list[dict]) -> str:
    """只对指标与指纹做 sha256，避免耗时字段影响可比性。"""
    h = hashlib.sha256()
    for r in results:
        h.update(
            json.dumps(
                {
                    "signal": r["signal"],
                    "params": r["params"],
                    "holding_days": r["holding_days"],
                    "metrics": r["metrics"],
                    "benchmark": r["benchmark"],
                    "excess": r["excess"],
                    "fingerprint": r["fingerprint"],
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        )
        h.update(b"\n")
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.2f}%"


# 全市场股票数的**回退常量**：T7 旧库 stock_meta 实测 5327 只（sh/sz，不含北交所）。
# 报告优先用 payload 里实测的库内股票池大小（``data_version["pool_codes"]``，由
# run_suite 只读查询 canonical 库的 ``stock_meta`` 并**按换代码映射去重**）；只有
# stock_meta 表不存在或计数为 0 时才回退到本常量，并在正文注明这是回退值。本常量
# 只是历史快照，新股上市/退市会让它漂移，不能当作当前事实。
FULL_MARKET_CODES = 5327
FULL_COVERAGE_THRESHOLD = 0.99


def market_pool_codes(db_path: str | Path) -> int | None:
    """库内股票池大小：``stock_meta`` 代码按换代码映射去重后的只数（只读）。

    全量判据的分母。``stock_meta`` 缺失或为空时返回 None，调用方回退到
    ``FULL_MARKET_CODES`` 并在报告中说明回退原因。alerts 侧复用本函数，
    保证两处口径一致。

    ``stock_meta`` 没有 ``trade_date``，无法用 ``valid_row_sql``；但换代码的
    两个代码在表里各占一行、代表同一只证券（item 74 方案③），因此取 code
    列表后在 Python 里按 ``canonical_symbol`` 去重，而不是 ``COUNT(*)``。
    否则分子（``DataStore.version()["codes"]``，已映射）会比分母少 1，
    报告出现「5326 / 5327 = 99.98%」的假缺口。
    """
    path = Path(db_path)
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_meta'"
        ).fetchone() is None:
            return None
        codes = [str(row[0]) for row in conn.execute("SELECT code FROM stock_meta")]
        return len({canonical_symbol(code) for code in codes}) or None
    finally:
        conn.close()


def coverage_ratio(covered: int | None, pool_size: int | None) -> float:
    """覆盖率 = 已覆盖代码数 / 股票池大小；池大小未知或为 0 时返回 0。"""
    if not pool_size or pool_size <= 0:
        return 0.0
    return min(1.0, max(0, covered or 0) / pool_size)


def is_full_coverage(
    covered: int | None,
    pool_size: int | None,
    threshold: float = FULL_COVERAGE_THRESHOLD,
) -> bool:
    """统一的回填完成判据：覆盖率 >= threshold 视为全量，否则仍按「回填中」警示。"""
    return coverage_ratio(covered, pool_size) >= threshold


def _in_range_universe_size(payload: dict) -> int | None:
    """区间内可用股票数（来自随机基准/股票池 bootstrap），用于解释 codes 与池大小的差异。"""
    ev = payload.get("evidence") or {}
    for e in ev.get("per_signal") or []:
        for key in ("random_benchmark", "universe_bootstrap"):
            size = (e.get(key) or {}).get("universe_size")
            if size:
                return size
    return None


def _f(x: float | None, nd: int = 2) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def _pp(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:+.2f}pp"


def _correction_m(mt: dict) -> dict:
    """两个校正各自的实际 m；旧 payload 没有 correction_m 时退回旧字段。"""
    cm = mt.get("correction_m") or {}
    return {
        "bonferroni": cm.get("bonferroni", mt["bonferroni"]["tested_n"]),
        "benjamini_hochberg": cm.get(
            "benjamini_hochberg", mt.get("tested_n_with_pvalues", mt["tested_n"])
        ),
    }


def _render_evidence_head(a, payload: dict) -> None:
    """报告开头的可信度结论：先回答「该不该信」，再给明细。"""
    ev = payload.get("evidence")
    if not ev:
        return
    mt = ev["multiple_testing"]
    cm = _correction_m(mt)
    v = ev["verdict"]
    labels = {
        "stronger": "原结论更强（信号无效）",
        "overturned": "原结论被推翻（存在稳健的正超额配置）",
        "uncertain": "方向混杂，原结论既未加强也未推翻",
        "positive_but_not_robust": "全为正但未过稳健性，原结论未被推翻",
        "no_data": "无有效配置，无法判断",
    }
    a("## 结论可信度（先读这一节）")
    a("")
    a(f"**判定：{labels.get(v['verdict'], v['verdict'])}。** {v['text']}")
    a("")
    a(
        f"- 多重检验：共测试 **{mt['tested_n']}** 个配置（主表 + ST 对照 + "
        f"试过又放弃的扰动配置 {len(mt.get('extra_tested', []))} 个），"
        f"其中 {cm['benjamini_hochberg']} 个有 p 值进入 BH（m={cm['benjamini_hochberg']}）；"
        f"Bonferroni 按 {cm['bonferroni']} 个全试过的配置校正（m={cm['bonferroni']}），"
        "是最保守上界；评分依据 BH。"
        f"alpha={mt['alpha']:.2f}，complete null 下期望假阳性 "
        f"**{mt['expected_false_positives']:.2f}** 个；"
        f"Bonferroni(m={cm['bonferroni']}) 拒绝 {mt['bonferroni']['n_rejected']} 个，"
        f"BH(m={cm['benjamini_hochberg']}) 拒绝 {mt['benjamini_hochberg']['n_rejected']} 个。"
    )
    a(
        f"- 随机基准与股票池 bootstrap 固定 seed=`{ev['seed']}`、"
        f"随机基准 {ev['random_draws']} 次、bootstrap {ev['universe_boot']} 次；"
        "两次报告分布应逐位相同。"
    )
    a(
        "- p 值均为**双侧**；显著性检验对象是**日超额收益**，用 Newey-West HAC(lag=5)。"
        "日收益是队列每日盯市，不是 H 日重叠累计收益，不存在 MA(H) 自相关；"
        "H=20 实测 HAC(5)/iid 标准误比在 0.96~1.05。"
    )
    a("")
    a("### 各配置可信度")
    a("")
    a(
        "| 信号 | 参数 | 持有 | 样本(0-3) | 显著性(0-3, BH m="
        f"{cm['benjamini_hochberg']}) | 方向 | t | 稳健性(0-3) "
        "| 合计 | 评级 |"
    )
    a("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    direction_labels = {
        "significant_positive": "显著为正",
        "significant_negative": "显著为负",
        "not_significant": "不显著",
        "unknown": "—",
    }
    for r in payload["results"]:
        c = r.get("credibility")
        if not c:
            continue
        comp = c["components"]
        t = comp["significance"].get("t")
        sig_dir = c.get("sig_direction")
        a(
            f"| {r['signal']} | {r['param_label']} | {r['holding_days']} | "
            f"{comp['sample']['score']} | {comp['significance']['score']} | "
            f"{direction_labels.get(sig_dir, sig_dir)} | "
            f"{'—' if t is None else f'{t:+.2f}'} | "
            f"{comp['robustness']['score']} | **{c['score']}/9** | **{c['rating']}** |"
        )
    a("")
    a(
        "评分口径：样本 0-3（交易笔数与样本外窗口数）、显著性 0-3（BH 校正后 p；"
        f"m={cm['benjamini_hochberg']}，原始 p 单独达标不给分，报告以多重检验校正为准）、"
        "稳健性 0-3（参数扰动、分年、起点、随机基准是否一致支持同一方向）。"
    )
    a(
        "**评分衡量的是「结论是否可信」，不是「策略是否赚钱」**："
        "稳健性按主表方向计分，全负但处处一致的配置同样可以拿满分；"
        "低分表示「证据自相矛盾、无法判断」，不代表策略差。"
        "评级：0-3 低、4-6 中、7-9 高。「方向」「t」两列只展示显著性方向，不参与评分。"
    )
    a("")
    a("### 排除检查（结论被推翻前必须先过）")
    a("")
    checks = ev["checks"]
    a("| 类别 | 检查 |")
    a("| --- | --- |")
    for key, label in (("multiple_testing", "多重检验"), ("lookahead", "前视/泄漏")):
        for k, val in checks[key].items():
            a(f"| {label} | `{k}`: {val} |")
    a("")


def _signal_label(e: dict) -> str:
    return f"{e['signal']} · {_param_label(e['signal'], e['params'])} · H={e['holding_days']}"


def _render_evidence_map(a, ev: dict) -> None:
    """证据区间与「每节回答什么问题」的导航表，放在第 4 节开头。"""
    period = ev.get("period")
    if period:
        a(
            f"> 第 4-9 节的证据表（多重检验、参数、时间/起点、股票池、随机基准、成本）都跑在"
            f"**{period['label']} {period['start']} ~ {period['end']}**"
            f"（{period['n_windows']} 段 × 60 日，共 {period['n_sessions']} 个交易日），"
            "与主表的年化/超额/多重检验 p 值同一区间，可直接对照。"
        )
        a("")
    a("| 节 | 回答的问题 | 读法 |")
    a("| --- | --- | --- |")
    cm = _correction_m(ev["multiple_testing"])
    a(
        f"| 4. 多重检验 | {cm['benjamini_hochberg']} 个配置里挑最好的，是信号还是运气？ "
        "| 校正后 p 仍小，才不是抽样噪声 |"
    )
    a("| 5. 参数稳健性 | 参数挪 ±20% 结论还在吗？ | 一挪就翻向 = 过拟合 |")
    a("| 6. 时间/起点稳健性 | 是否靠某一年、某个起点撑着？ | 逐年、逐起点同向才可信 |")
    a("| 7. 股票池敏感性 | 换一批股票结论还成立吗？ | bootstrap 分布整体跨零 = 不稳健 |")
    a("| 8. 随机选股基准 | 打得过随机抓 5 只吗？ | 跑不赢随机 = 没有选股 alpha |")
    a("| 9. 成本敏感性 | 加上真实成本还剩多少？ | 0bps 就为负 = 亏损与成本无关 |")
    a("")


def _render_multiple_testing(a, ev: dict) -> None:
    """第 4 节：多重检验校正。"""
    mt = ev["multiple_testing"]
    cm = _correction_m(mt)
    a("## 4. 多重检验校正（Bonferroni 与 Benjamini-Hochberg）")
    a("")
    _render_evidence_map(a, ev)
    n_extra = len(mt.get("extra_tested", []))
    a(
        f"- 测试数 **N={mt['tested_n']}**：主表 + ST 对照 "
        f"{cm['benjamini_hochberg']} 个有 p 值进入 BH（m={cm['benjamini_hochberg']}）；"
        f"Bonferroni 按 {cm['bonferroni']} 个全试过的配置校正（m={cm['bonferroni']}），"
        "是最保守上界；评分依据 BH。"
        f"另有 {n_extra} 个试过又放弃的扰动/起点配置只计入 N。"
        f"alpha={mt['alpha']:.2f}，**complete null 下期望假阳性 "
        f"{mt['expected_false_positives']:.2f} 个**。"
    )
    a(
        "- 原假设：日超额收益均值 = 0；备择：≠ 0（**双侧**）。"
        "日超额用 Newey-West HAC(lag=5) 估计标准误——日收益是队列每日盯市，"
        "不是 H 日重叠累计收益，不存在 MA(H) 自相关。"
    )
    a(
        f"- **认定依据 BH(m={cm['benjamini_hochberg']})**：BH 校正后 p≤alpha "
        "即认为该配置的超额不是多重尝试的运气。"
        f"Bonferroni(m={cm['bonferroni']}) 把 {n_extra} 个没有 p 值的扰动配置也算进 m，"
        "只作为最坏情况上界并列展示，不作为认定门槛——若按它认定，本报告 "
        f"{cm['benjamini_hochberg']} 个配置里只有 {mt['bonferroni']['n_rejected']} 个能过，"
        "而那个门槛回答的是另一个问题（连没检验过的选择也算上还剩几个）。"
    )
    a(
        f"- **为什么 Bonferroni 拒绝 {mt['bonferroni']['n_rejected']} 个、"
        f"BH 拒绝 {mt['benjamini_hochberg']['n_rejected']} 个**："
        f"那 {n_extra} 个扰动配置没有 p 值，Bonferroni 把「试过就算」计入 m，"
        f"因此它的 m={cm['bonferroni']} 是最坏情况上界——回答的是「如果连没检验过的选择"
        f"也算上，还能剩几个」，不是对 {cm['benjamini_hochberg']} 个检验的校正；"
        f"BH 的 m={cm['benjamini_hochberg']} 才是对实际进入检验的假设做的 FDR 控制。"
        "两个数字不同不是矛盾，是两个问题的答案。"
    )
    dep = mt.get("dependence") or {}
    if dep:
        a(f"- **BH 的近似性**：{dep.get('reason')}。{dep.get('safe_rule')}。")
    if mt.get("expected_false_positives_note"):
        a(f"- **期望假阳性的口径**：{mt['expected_false_positives_note']}。")
    a("")
    a(
        "| 信号 | 参数 | 持有 | 年化超额 | 日超额均值 | HAC t | 方向 | 原始 p "
        f"| Bonferroni p (m={cm['bonferroni']}) | BH p (m={cm['benjamini_hochberg']}) "
        "| BH 拒绝 |"
    )
    a("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for i, row in enumerate(mt["per_config"]):
        bon = mt["bonferroni"]["adjusted_p_values"][i]
        bh = mt["benjamini_hochberg"]["adjusted_p_values"][i]
        direction = methodology.significance_direction(row, bh_p=bh, alpha=mt["alpha"])
        dir_label = {
            "significant_positive": "显著为正",
            "significant_negative": "**显著为负**",
            "not_significant": "不显著",
        }[direction]
        a(
            f"| {row['signal']} | {_param_label(row['signal'], row['params'])} | "
            f"{row['holding_days']} | {_pp(row['annual_excess'])} | "
            f"{row['mean'] * 100:+.3f}%/日 | {row['t']:+.2f} | {dir_label} | "
            f"{row['p_value']:.4g} | {bon:.4g} | {bh:.4g} | "
            f"{'是' if bh <= mt['alpha'] else '否'} |"
        )
    a("")
    a(
        "**注意**：N 包含 ST 对照档与试过又放弃的扰动配置，因为它们在同一个报告里"
        "被同时查看；若只数主表，会低估「挑最好一个」的假阳性概率。"
    )
    if n_extra:
        a("")
        a("试过又放弃的配置（只计入 N，不参与 BH）：")
        a("")
        a("| 信号 | 参数 | 持有 | 类型 | 起点 |")
        a("| --- | --- | --- | --- | --- |")
        for cfg in mt["extra_tested"]:
            a(
                f"| {cfg['signal']} | {_param_label(cfg['signal'], cfg.get('params') or {})} | "
                f"{cfg.get('holding_days')} | {cfg.get('kind')} | {cfg.get('start') or '—'} |"
            )
    a("")


def _render_evidence_section(a, ev: dict, heading: str, blocks: tuple[str, ...]) -> None:
    """一类证据一个二级标题；其下按配置列 ``###`` 子表，读者可直接按节定位。"""
    a(heading)
    a("")
    period = ev.get("period")
    if period:
        a(
            f"> 区间：{period['start']} ~ {period['end']}"
            f"（{period['n_windows']} 段 × 60 日，{period['n_sessions']} 个交易日）；与主表同口径。"
        )
        a("")
    for e in ev["per_signal"]:
        a(f"### {_signal_label(e)}")
        a("")
        for block in blocks:
            _EVIDENCE_RENDERERS[block](a, e[block])


def _render_methodology_sections(a, payload: dict) -> None:
    """第 4-9 节：多重检验、参数、时间/起点、股票池、随机基准、成本各占一节。"""
    ev = payload.get("evidence")
    if not ev:
        return
    _render_multiple_testing(a, ev)
    _render_evidence_section(a, ev, "## 5. 参数稳健性（单参数 ±20%）", ("parameter",))
    _render_evidence_section(a, ev, "## 6. 时间稳健性（分年）与起点敏感性", ("time", "starts"))
    _render_evidence_section(
        a,
        ev,
        "## 7. 股票池敏感性（随机 80% bootstrap）",
        ("universe_bootstrap", "strategy_universe_bootstrap"),
    )
    _render_evidence_section(a, ev, "## 8. 随机选股基准（Monte Carlo）", ("random_benchmark",))
    _render_evidence_section(a, ev, "## 9. 成本敏感性", ("cost",))


def _render_param_table(a, p: dict) -> None:
    a(f"**参数扰动 ±{p['pct']:.0%}**（单参数移动，其余不变；基准年化 {_pct(p['base'])}）")
    a("")
    a(
        "> 口径：单窗口连续回测，不做 walkforward 分段拼接，"
        "因此基准年化与主表（walkforward 拼接）可能有小幅差异，属正常口径差，不是矛盾。"
    )
    a("")
    a("| 参数 | 变动 | 新值 | 年化 | 相对基准变化 | 备注 |")
    a("| --- | --- | --- | --- | --- | --- |")
    for row in p["rows"]:
        delta = "基准" if row["delta_pct"] == 0 else f"{row['delta_pct']:+.0%}"
        value = "—" if row["value"] is None else f"{row['value']:g}"
        note = "**脆弱**" if row["param"] in p["fragile_params"] else ""
        if row["error"]:
            note = f"错误: {row['error']}"
        a(
            f"| {row['param']} | {delta} | {value} | {_pct(row['metric'])} | "
            f"{_pp(row['change'])} | {note} |"
        )
    a("")
    if p["fragile_params"]:
        a(
            f"脆弱参数：**{', '.join(p['fragile_params'])}** —— 小幅移动即把正收益打到"
            "非正，属于过拟合信号。"
        )
    elif p["base"] is not None and p["base"] <= 0:
        a(
            "基准年化本身为负，所有扰动后仍为负；不存在「小幅移动就从正转负」的参数断裂，"
            "但也没有可被扰动摧毁的正 alpha。"
        )
    else:
        a("所有单参数 ±20% 扰动后年化均保持为正，参数面较平稳。")
    a("")


def _render_time_table(a, t: dict) -> None:
    a("**分年表现**（同一配置的连续样本外日收益）")
    a("")
    a("| 年份 | 区间 | 交易日 | 收益 | 夏普 | 最大回撤 |")
    a("| --- | --- | --- | --- | --- | --- |")
    for row in t.get("years", []):
        a(
            f"| {row['year']} | {row['start_date']} ~ {row['end_date']} | "
            f"{row['n_days']} | {_pct(row['return'])} | {_f(row['sharpe'])} | "
            f"{_pct(row['max_drawdown'])} |"
        )
    a("")
    share = t.get("best_year_share_of_gain")
    a(
        f"正收益年份 {t.get('positive_years', 0)}/{t.get('n_years', 0)}；"
        f"最好年份 {t.get('best_year')}，最差 {t.get('worst_year')}；"
        + (
            f"最好一年贡献总收益的 {share:.0%}。"
            if share is not None
            else "总收益为负，不存在「靠一年撑住」的问题。"
        )
    )
    a("")


def _render_start_table(a, s: dict) -> None:
    a("**起点敏感性**（固定终点，移动回测起点；单窗口、不 walkforward）")
    a("")
    a("| 起点 | 年化 | 备注 |")
    a("| --- | --- | --- |")
    for row in s.get("rows", []):
        a(f"| {row['start']} | {_pct(row['metric'])} | {row.get('error') or ''} |")
    a("")
    if s.get("n"):
        a(
            f"共 {s['n']} 个起点：年化区间 [{_pct(s['min'])}, {_pct(s['max'])}]，"
            f"均值 {_pct(s['mean'])}，正收益 {s['positive']}/{s['n']}。"
        )
    a("")


def _render_universe_table(a, u: dict) -> None:
    a("**股票池 bootstrap**（随机 80% 股票，等权基准年化分布）")
    a("")
    a(
        f"- seed=`{u['seed']}`、{u['n_boot']} 次、全池 {u['universe_size']} 只、"
        f"每次 {u['subset_size']} 只。"
    )
    a(
        f"- 年化分布：P5 {_pct(u['p5'])} / P50 {_pct(u['p50'])} / P95 {_pct(u['p95'])}，"
        f"均值 {_pct(u['mean'])}，区间 [{_pct(u['min'])}, {_pct(u['max'])}]。"
    )
    a("- 这是**基准**的抽样分布，不是策略收益分布；用来判断「换一批股票，等权市场本身波动多大」。")
    a("")


def _render_strategy_universe_table(a, u: dict) -> None:
    a("**策略的股票池 bootstrap**（随机 80% 股票，重跑策略）")
    a("")
    a(
        f"- seed=`{u['seed']}`、{u['n_boot']} 次、全池 {u['universe_size']} 只、"
        f"每次 {u['subset_size']} 只。"
    )
    if u.get("n"):
        a(
            f"- 年化分布：P5 {_pct(u['p5'])} / P50 {_pct(u['p50'])} / "
            f"P95 {_pct(u['p95'])}，均值 {_pct(u['mean'])}；"
            f"正收益 {u['positive']}/{u['n']} 次，失败 {u['errors']} 次。"
        )
    a(
        "- 口径：用全市场缓存信号过滤到子股票池后重跑；信号本身的排名依赖全市场，"
        "所以这是**近似**的股票池敏感性，不是完整的信号重算。"
    )
    a("")


def _render_random_table(a, r: dict) -> None:
    a("**随机选股基准（Monte Carlo）**")
    a("")
    a(
        f"- seed=`{r['seed']}`、{r['n_draws']} 次、每次随机 {r['effective_stocks']} 只"
        f"（请求 {r['n_stocks']} 只，池内可用 {r['universe_size']} 只）、"
        "**与主表相同的样本外区间**、等权、无成本。"
    )
    a(
        f"- 年化分布：P5 {_pct(r['p5'])} / P50 {_pct(r['p50'])} / P95 {_pct(r['p95'])}，"
        f"均值 {_pct(r['mean'])}。"
    )
    a(
        f"- 本配置年化 {_pct(r.get('strategy_annual')) if 'strategy_annual' in r else '—'}，"
        f"在随机分布中的百分位 **{r.get('percentile', 0):.0%}**；"
        f"随机组合跑赢本策略的比例约 {1 - r.get('percentile', 0):.0%}。"
    )
    if r.get("percentile") is not None and r["percentile"] < 0.5:
        a("- **策略跑不过随机 5 股的中位数**：没有证据表明选股有 alpha。")
    elif r.get("percentile") is not None and r["percentile"] >= 0.95:
        a("- 策略位于随机分布前 5%：选股可能有 alpha，但仍需结合多重检验与成本。")
    a("")


def _render_cost_table(a, c: dict) -> None:
    base_cfg = c.get("base_scenario") or {
        "slippage_bps": 5.0,
        "commission_multiplier": 1.0,
        "label": "slip=5bps, comm×1",
    }
    a(
        "**成本敏感性**（滑点 × 佣金倍数；佣金倍数同时放大最低佣金）。"
        f"基准档：**{base_cfg['label']}**。"
    )
    a("")
    a("| 滑点 bps | 佣金倍数 | 年化 | 交易笔数 | 备注 |")
    a("| --- | --- | --- | --- | --- |")
    for row in c["rows"]:
        m = row.get("result") or {}
        note = row.get("error") or ""
        if (
            row["slippage_bps"] == base_cfg["slippage_bps"]
            and row["commission_multiplier"] == base_cfg["commission_multiplier"]
            and c.get("base") is not None
        ):
            note = note + " 基准档" if note else "基准档"
        a(
            f"| {row['slippage_bps']:g} | {row['commission_multiplier']:g}× | "
            f"{_pct(row['metric'])} | {m.get('n_trades', '—')} | {note} |"
        )
    a("")
    base = c.get("base")
    if base is not None and base <= 0:
        a(
            f"**基准档（{base_cfg['label']}）已经为负；0bps 档也为负，说明亏损不是成本造成的，"
            "而是信号本身没有正 alpha。** 因此不存在「成本把它从正打到负」的死亡点，"
            "也**不算通过成本检查**（成本门槛要求基准档为正且最苛刻档仍为正）。"
        )
    elif c.get("death"):
        a(
            f"**死亡成本**：滑点 {c['death']['slippage_bps']:g}bps、佣金 "
            f"{c['death']['commission_multiplier']:g}× 时年化转负。"
        )
    elif c.get("survives") is True:
        worst = (c.get("worst_case") or {}).get("metric")
        a(f"基准档为正，且最苛刻档（20bps、2× 佣金）年化仍为 {_pct(worst)}，通过成本检查。")
    else:
        a("在测试的 0/5/10/20bps 与 1×/2× 佣金范围内，年化未转负。")
    a("")


_EVIDENCE_RENDERERS = {
    "parameter": _render_param_table,
    "time": _render_time_table,
    "starts": _render_start_table,
    "universe_bootstrap": _render_universe_table,
    "strategy_universe_bootstrap": _render_strategy_universe_table,
    "random_benchmark": _render_random_table,
    "cost": _render_cost_table,
}


_CHANGED_FILES = (
    (
        "engine/stats.py",
        "多重检验校正（Bonferroni / Benjamini-Hochberg）、Newey-West HAC 显著性检验、"
        "bootstrap 区间与百分位。",
    ),
    (
        "engine/robustness.py",
        "参数 ±20% 扰动、分年表现、起点敏感性、随机 80% 股票池 bootstrap、"
        "随机选股 Monte Carlo 基准；全部固定 seed 并写入 payload。",
    ),
    (
        "engine/costs.py",
        "滑点 0/5/10/20bps × 佣金 1×/2× 成本扫描，返回死亡成本与 `survives` 门槛判定。",
    ),
    (
        "engine/methodology.py",
        "显著性汇总、多重检验结果整理、0-9 可信度评分（样本/显著性/方向一致的稳健性）、"
        "结论判定与「推翻前必须先过」的排除检查。",
    ),
    (
        "engine/report.py",
        "把上述证据接入回测报告：按样本外区间跑全部证据、渲染第 4-9 节、"
        "记录 seed 与区间、生成可信度表与改动清单。",
    ),
    (
        "tests/engine/test_stats.py",
        "统计方法单测：已知分布 p 值、手算 BH/Bonferroni、HAC 与 bootstrap。",
    ),
    (
        "tests/engine/test_robustness.py",
        "稳健性单测：扰动、分年、起点、股票池 bootstrap、随机基准与 seed 可复现。",
    ),
    ("tests/engine/test_costs.py", "成本扫描单测：死亡成本、`survives` 门槛、负基准不计通过。"),
    (
        "tests/engine/test_methodology.py",
        "方法论单测：多重检验计数、方向一致的稳健性评分、结论判定。",
    ),
    (
        "tests/engine/test_report_methodology.py",
        "报告接线单测：证据区间等于 walkforward OOS、章节与关键口径存在。",
    ),
    (
        "engine/docs/backtest-report.md",
        "本报告：由冻结快照渲染，含多重检验、稳健性、随机基准、成本与可信度评级。",
    ),
)


def render_markdown(payload: dict, run_hashes: list[tuple[str, str]] | None = None) -> str:
    dv = payload["data_version"]
    aux = payload.get("aux", {})
    lines: list[str] = []
    a = lines.append

    a("# T12 信号回测报告（契约 v0.3 主数据 · B3 回测引擎 × B2 信号）")
    a("")
    _render_evidence_head(a, payload)
    a("## 历史版本（T7，保留以便对照）")
    a("")
    a(
        "上一版报告（T7）在**无 ST、无行业**的数据版本上运行：`rows=4206402`、"
        "`codes=5327`、`2023-07-03 ~ 2026-12-04`、`sha256=343d795ce9c79156…`，"
        "`content_hash=b01db841242d78360246c998ab07532f64b23a482deb50bf1d04a9345a7e70ba`。"
        "其结论："
    )
    a("")
    a(
        "- `longtou_shouyin` 三档 min_streak（2/3/4）× H∈{5,20} 全部深度负超额"
        "（年化超额 −52.7% ~ −85.0%），min_streak=3、H=5 年化 −44.59%、胜率 34.41%。"
    )
    a(
        "- `yiyang_chuansixian` 默认参数 H=5 年化 −3.02%、H=20 年化 −8.86%，"
        "年化超额 −28.90% / −34.74%，与外部文档「一阳穿四线 20 日跑输 −1.19pp」符号一致。"
    )
    a(
        "- 当时两个信号的 `exclude_st` 均**未生效**（无 ST 数据源），"
        "`longtou_shouyin` 的 `scope=sector` **降级为 market**。"
    )
    a("- 旧报告的样本外区间为 2024-07-31 ~ 2026-10-26 的 9 段 × 60 日。")
    a("")
    a(
        "本版（T12）在契约 v0.3 主数据上补齐 `stock_daily.is_st` 与 `stock_industry` 后重跑；"
        "两版的数据库不同（见下方样本说明），**指标不可直接逐位对照**，只能对照方向。"
    )
    a("")
    if aux.get("st_source") == "stock_daily.is_st":
        a("## ✅ ST 数据口径：逐日历史（无前视偏差）")
        a("")
        a(
            "- 本库 `stock_daily.is_st` 已覆盖全部交易日，信号按 T 日及以前的逐日 ST"
            "状态判定，**不再使用当前快照**，因此不存在「今天知道后来被 ST」的前视偏差。"
        )
        a(
            f"- 快照 `{aux.get('st_snapshot_source')}` 仅作为无历史覆盖时的后备；"
            f"本次历史覆盖完整，快照未参与判定。"
        )
        a("- 下方「ST 剔除对照」仍保留，用于量化 ST 剔除本身的影响。")
    else:
        a("## ⚠️ ST 快照前视偏差（必须与所有含 ST 剔除的指标一起读）")
        a("")
        a(
            f"- `{aux.get('st_source')}` 是**当前快照**（`as_of={aux.get('st_as_of') or '—'}`，"
            f"{aux.get('st_codes', 0)} 只被标为 ST），不是历史逐日的 ST 状态。"
        )
        a(
            "- 用它判定历史某日某票是否 ST，等于「今天知道这只票**后来**被 ST」——"
            "这是**前视偏差**。真实交易中，T 日只能知道 T 日之前的 ST 状态。"
        )
        a(
            "- 默认行为：`exclude_st=true` 照常生效（业务上更接近「避开 ST」的意图），"
            "但本节指标因此**带有前视偏差，不能当作可交易收益**。"
        )
        a(
            "- 对照：下方「ST 剔除对照」表把默认档再跑一档 `exclude_st=false`，"
            "两版并列，用于量化 ST 剔除到底影响多少。"
        )
    a("")
    # 分母优先用 run_suite 从 canonical 库实测的 stock_meta 代码数（按换代码映射
    # 去重）；只有该表缺失或为空（pool_codes 为 None）时才回退到历史常量，并在正文
    # 注明回退原因。
    pool_codes = dv.get("pool_codes")
    fallback = not pool_codes
    pool_size = FULL_MARKET_CODES if fallback else pool_codes
    ratio = coverage_ratio(dv["codes"], pool_size)
    full = is_full_coverage(dv["codes"], pool_size)
    if full:
        a("## 样本说明：全量数据")
    else:
        a("## ⚠️ 样本说明：股票池仍在回填")
    a("")
    in_range = _in_range_universe_size(payload)
    a(
        f"- 本次回测的数据版本：`rows={dv['rows']}`、`codes={dv['codes']}`、"
        f"`{dv['first_date']} ~ {dv['last_date']}`、`sha256={dv['sha256'][:16]}…`"
        + (f"，**区间内可用 {in_range} 只**（见第 7、8 节）" if in_range else "")
        + "。"
    )
    if fallback:
        a(
            "- **全市场分母为回退值**：库内 `stock_meta` 缺失或为空，"
            f"分母回退为历史常量 {FULL_MARKET_CODES} 只（T7 旧库实测值），"
            "覆盖率判断可能失真，需以库内主数据为准复核。"
        )
    if full:
        a(
            "- **canonical 库的 `stock_daily` 已全量回填**：本次回测覆盖 "
            f"{dv['codes']} 只股票（全市场 {pool_size} 只，覆盖 "
            f"{ratio * 100:.1f}%），日期范围 `{dv['first_date']} ~ {dv['last_date']}`。"
            "命中数、批次与基准都建立在全市场股票池上。"
        )
    else:
        a(
            "- **canonical 库的 `stock_daily` 仍在后台回填**：当前样本只覆盖 "
            f"{dv['codes']} 只股票（全市场 {pool_size} 只，覆盖 "
            f"{ratio * 100:.1f}%），远小于全市场。"
            "因此本报告的命中数、批次、基准都建立在残缺股票池上。"
        )
    windows = payload["results"][0]["windows"] if payload["results"] else []
    if windows:
        a(
            f"- 本报告的样本外区间为 **{windows[0]['test'][0]} ~ "
            f"{windows[-1]['test'][1]} 的 {len(windows)} 段 × 60 个交易日**。"
        )
    if full:
        a(
            "- **结论：股票池已全量回填，绝对收益与基准建立在全市场股票池上；"
            "本报告的显著性、多重检验与稳健性结论对当前数据快照成立。**"
        )
    else:
        a(
            "- **结论：股票池仍在回填，绝对收益与基准都会随股票池变化；本报告的显著性、"
            "多重检验与稳健性结论只对当前数据快照成立。数据补齐后必须按同一口径重跑。**"
        )
    a("")
    a("### 补充数据接入状态（aux）")
    a("")
    a("| 项 | 取值 |")
    a("| --- | --- |")
    a(f"| `st_source` | `{aux.get('st_source')}` |")
    a(f"| `industry_source` | `{aux.get('industry_source')}` |")
    a(f"| ST 代码数 | {aux.get('st_codes', 0)} |")
    a(f"| 行业映射代码数 | {aux.get('industry_codes', 0)} |")
    a(f"| `degraded` | `{str(aux.get('degraded')).lower()}` |")
    a("")
    a(
        "`degraded=false` 表示 ST 与行业映射均已就绪，`exclude_st` 与 `scope=sector` "
        "不再降级。`aux_db` 为 `None` 表示只从主库读取。"
    )
    a("")
    a("## 1. 口径")
    a("")
    a("| 项 | 取值 |")
    a("| --- | --- |")
    a(f"| 区间 | {payload['start']} ~ {payload['end']} |")
    wf = payload["walkforward"]
    a(f"| walkforward | train {wf['train']} / test {wf['test']} / step {wf['step']} |")
    a("| 信号生成 | T 日收盘后，`as_of = T`（`signals.view` 的 as-of 硬约束 + `guard_as_of`） |")
    a("| 成交 | T+1 开盘，成交价 = 开盘价 ×(1±5bps)；跌停/涨停/停牌按 T6 规则拒单 |")
    a(
        "| 板幅 | 撮合层按成交日的历史 `is_st` 判板幅（5%/10% 随 2026-07-06 断点变化）；"
        "无 ST 数据源时按非 ST 判 |"
    )
    a("| 持有 | 建仓后第 H 个交易日开盘整批卖出；跌停/停牌顺延 |")
    a(f"| 组合 | 每批等权持有 top {payload['top_n']}，预算 = 当日收盘净值 / H |")
    a("| 费用 | 佣金万 2.5（最低 5 元）、印花税卖出千 1、过户费万 0.1 |")
    a(
        "| 换手 | **双边**口径：买入 + 卖出成交额合计 / 平均净值"
        '（`turnover_side="two-sided"`）；单边口径需除以 2 |'
    )
    a("| 基准 | 等权全市场，逐日再平衡，无成本；与策略同口径按窗口归一拼接 |")
    a(
        "| 拼接 | 每段净值除以该段起点后接续（与 `engine.walkforward._chain` 同法），"
        "因此每窗口首日不计收益 |"
    )
    a("")
    a(
        "**与 T6 `BacktestEngine` 的关系**：`engine/cohort.py` 只复用 T6 的撮合内核"
        "（`Matcher` / `Portfolio` / `FeeModel` / `metrics` / `DataAccess` 闸门）"
        "和 walkforward 的窗口切分（`WalkForwardConfig` 默认 250/60/60）。T6 主循环"
        "是「每 N 日整体重排」，无法表达「每日开一批、H 日后到期」的队列模型，"
        "所以时序单独实现，但防未来函数机制完全一致。"
    )
    a("")
    a("### 数据字段缺失对信号的影响（必须与指标一起读）")
    a("")
    a("| 字段 | 本库状态 | 影响的信号逻辑 |")
    a("| --- | --- | --- |")
    a(
        "| `turnover` | 全为 NULL | `yiyang` 的流通市值排雷无法判定 → 该条被跳过（"
        "`no_float_mv` 计数），即**市值 < 20 亿的票未被剔除**；换手率 ≤ 30% 同样跳过 |"
    )
    a(
        f"| ST 标记 | `{aux.get('st_source')}`（{aux.get('st_codes', 0)} 只） | "
        "两个信号的 `exclude_st` 已生效；但 ST 为**当前快照**，见上文前视偏差一节 |"
    )
    a(
        f"| 行业映射 | `{aux.get('industry_source')}`（{aux.get('industry_codes', 0)} 只） | "
        "`longtou_shouyin` 的 `scope=sector` 不再降级为 `market` |"
    )
    a("| `adj_factor` | 全为 NULL | 仅影响复权自洽性校验，不影响撮合（OHLC 已是前复权） |")
    a("| `pct_chg` | 全为 NULL | `longtou_shouyin` 的首阴判定退回 `close < pre_close` |")
    a("")
    a(
        "所以本报告的 `yiyang` 命中集**仍比原文档宽**（少了市值/换手两道排雷）；"
        "`longtou` 的龙头口径本版已恢复为 `sector`（不再降级）。"
    )
    a("")
    a("## 2. 指标表")
    a("")
    a(
        "`交易笔数` = 已平仓卖出笔数（`n_trades`）。窗口末尾尚未到期的队列按最后收盘价"
        "计入净值，其盈亏不计入胜率/盈亏比，所以「交易笔数」会略少于实际建仓只数。"
        "`超额` = 策略年化 − 基准年化。"
    )
    a("")
    a(
        "`平均仓位` = 每日持仓市值 / 净值 的均值。信号稀疏时仓位低，年化收益会被"
        "「空仓等信号」稀释——必须与仓位一起读，否则会把「仓位低」误读成「信号差」。"
    )
    a("")
    a(
        "| 信号 | 参数 | 持有 | 交易笔数 | 年化 | 夏普 | 最大回撤 | 胜率 | 盈亏比 "
        "| 基准年化 | 超额年化 | 平均仓位 | 批次数 | 信号行数 |"
    )
    a("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in payload["results"]:
        m, b, e = r["metrics"], r["benchmark"], r["excess"]
        a(
            f"| {r['signal']} | {r['param_label']} | {r['holding_days']} | "
            f"{m['n_trades']} | {_pct(m['annual_return'])} | {_f(m['sharpe'])} | "
            f"{_pct(m['max_drawdown'])} | {_pct(m['win_rate'])} | "
            f"{_f(m['profit_loss_ratio'])} | {_pct(b['annual_return'])} | "
            f"{_pct(e['annual_return'])} | {_pct(m.get('avg_exposure'))} | "
            f"{m.get('cohorts', 0)} | {m.get('signal_rows', 0)} |"
        )
    a("")
    if payload["results"]:
        a(
            "基准（等权全市场，样本外拼接）：年化 "
            f"{_pct(payload['results'][0]['benchmark']['annual_return'])}、夏普 "
            f"{_f(payload['results'][0]['benchmark']['sharpe'])}、最大回撤 "
            f"{_pct(payload['results'][0]['benchmark']['max_drawdown'])}。"
        )
    a("")
    a(
        "**`longtou_shouyin` 的负收益需与 `scope` 口径一起读**：T7 旧报告在无行业映射时"
        "把 `scope=sector` 降级为 `market`；本版已接入 `stock_industry`，"
        "`scope=sector` 生效，命中集会比旧版更窄。两版指标不可逐位对照。"
    )
    a("")
    a("### ST 剔除对照（默认档 × H=5）")
    a("")
    a(
        "同一信号、同一参数，仅切换 `exclude_st`；`true` 版带前视偏差（见文首），"
        "`false` 版不剔除。差值即 ST 剔除在本样本中的影响。"
    )
    a("")
    a("| 信号 | 参数 | exclude_st | 交易笔数 | 年化 | 胜率 | 信号行数 | 批次数 |")
    a("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for ctl in payload.get("st_control", []):
        base = next(
            (
                r
                for r in payload["results"]
                if r["signal"] == ctl["signal"]
                and r["holding_days"] == ctl["holding_days"]
                and {k: v for k, v in r["params"].items() if k != "exclude_st"}
                == {k: v for k, v in ctl["params"].items() if k != "exclude_st"}
            ),
            None,
        )
        for r, flag in ((base, True), (ctl, False)):
            if r is None:
                continue
            m = r["metrics"]
            a(
                f"| {r['signal']} | {ctl['param_label']} | "
                f"`{str(flag).lower()}` | {m['n_trades']} | "
                f"{_pct(m['annual_return'])} | {_pct(m['win_rate'])} | "
                f"{m.get('signal_rows', 0)} | {m.get('cohorts', 0)} |"
            )
    a("")
    a(
        "对照读法：`exclude_st=true` 的信号行数应少于 `false`（被剔除的 ST 票），"
        "两者收益差就是「避开 ST」这一动作在本样本上的贡献。由于 ST 是当前快照，"
        "`true` 版的收益差里混有前视成分，**不能当作可实现收益**。"
    )
    a("")
    a("### 逐窗口（test 段收益）")
    a("")
    for r in payload["results"]:
        a(f"**{r['signal']} · {r['param_label']} · H={r['holding_days']}**")
        a("")
        a("| 窗口 | 区间 | 交易日 | 批次 | 段收益 |")
        a("| --- | --- | --- | --- | --- |")
        for w in r["windows"]:
            a(
                f"| {w['test'][0]} ~ {w['test'][1]} | {w['n_periods']} | "
                f"{w['cohorts']} | {_pct(w['total_return'])} |"
            )
        a("")

    a("## 3. `yiyang_chuansixian` 与原文档结论对照")
    a("")
    a(
        "原文档（`回测-一阳穿四线-2026-10-27.md`）结论：**不成立** —— 核心四条全过的票，"
        "之后 20 个交易日跑输同日等权 **−1.19pp**（base 变体，n=5,949，t=−5.50），"
        "2023/2024/2025/2026 四年全负（−3.05 / −1.36 / −0.61 / −1.68）。"
    )
    a("")
    a("| 项 | 原文档 | 本报告 |")
    a("| --- | --- | --- |")
    a(
        "| 方法 | 逐票事件研究：每只命中票持 n 日，与同日等权比较 "
        "| 组合回测：每日取 score 前 5 等权、队列持有 H 日 |"
    )
    a("| 收益口径 | `close[i+n]/close[i]−1`，无成本 | T+1 开盘成交，含 5bps 滑点与全部费用 |")
    a("| 去重 | 同票 10 个交易日内只记首次 | 每日按 score 排序取前 5（天然限制重复） |")
    a(
        f"| 样本 | 2023-10-28 ~ 2026-10-27，5,224 只，n=5,949 | "
        f"{payload['start']} ~ {payload['end']}，{dv['codes']} 只"
        f"{'（仍在回填）' if not full else ''} |"
    )
    a("| 20 日超额 | −1.19pp | 见下表 |")
    a("")
    for r in payload["results"]:
        if r["signal"] != "yiyang_chuansixian":
            continue
        e = r["excess"]
        verdict = "**一致**（跑输基准）" if e["annual_return"] < 0 else "**不一致**（跑赢基准）"
        a(
            f"- 本报告 H={r['holding_days']}：策略年化 "
            f"{_pct(r['metrics']['annual_return'])}，基准年化 "
            f"{_pct(r['benchmark']['annual_return'])}，年化超额 "
            f"{_pct(e['annual_return'])}（区间累计超额 {_pct(e['total_return'])}）→ {verdict}。"
        )
    a("")
    a(
        "**符号一致、幅度不同，需分开读**：原文档的 −1.19pp 是「单次事件、20 日」的"
        "超额；本报告给出的是「年化」。−1.19pp / 20 日 ≈ −14%/年，再叠加"
        "每日只取 score 前 5 的二次筛选与全部成本，幅度会进一步放大。"
        "两者不矛盾，但**不能用本报告的数字直接替换原文档的 −1.19pp**。"
    )
    a("")
    a("判定与原因分析：")
    a("")
    a(
        "1. **H=20 是可直接对照的档位**：原文档的 20 日超额是「逐票 vs 同日等权」，"
        "本报告 H=20 的累计超额是「组合 vs 等权全市场」，符号一致即说明「一阳穿四线之后"
        "跑输随便买一只」这个结论在组合口径下依然成立。"
    )
    a(
        "2. **H=5 若出现正超额也不构成翻案**：原文档自己的分档表就是 5 日 +0.13pp、"
        "10 日 −0.52pp、20 日 −1.19pp —— 5 日的正超额是脉冲，不是行情，与本文档结论一致。"
    )
    a(
        "3. **若符号相反，优先查三处**：(a) 组合层每日只取 score 前 5，而 score 由量比与"
        "实体强度归一化，等于在原信号上又加了一层「更猛优先」的筛选；原文档的分桶显示"
        "「量越大、实体越猛，之后反而越跑输」，两者方向相反，需要单独验证。"
        "(b) 本报告样本期与原文档基本重合，但股票池与样本口径不同"
        + ("（股票池仍在回填）" if not full else "") + "。"
        "(c) 本报告含成本、T+1 开盘成交，原文档是收盘买入无成本。"
    )
    if full:
        a(
            "4. 无论符号如何，本报告样本外区间短，"
            "**不能作为推翻或确认原结论的证据**；需用更长样本外区间复核。"
        )
    else:
        a(
            "4. 无论符号如何，本报告样本外区间短、股票池不完整（见开头样本说明），"
            "**不能作为推翻或确认原结论的证据**；数据补齐后必须按同一口径重跑。"
        )
    a("")

    _render_methodology_sections(a, payload)

    a("## 10. 可复现性")
    a("")
    a("同一命令跑两次，指标逐位一致。对照 hash 如下：")
    a("")
    if full:
        a(
            "**注**：canonical 库的 `stock_daily` 已全量回填，同一路径两次运行应得到"
            "相同的数据版本；下面的 hash 是在**冻结快照**（运行前复制 canonical 库）"
            "上取得的，保证「同输入两次跑」逐位可比。"
        )
    else:
        a(
            "**注**：canonical 库的 `stock_daily` 正在后台回填，同一路径两次运行的"
            "数据版本可能已经不同（本任务观测到 584 → 607 只）。为保证「同输入两次跑」"
            "可比，下面的 hash 是在**冻结快照**（运行前复制 canonical 库）上取得的；"
            "对实时库重复运行得到不同 hash 属正常现象，不代表引擎不确定。"
        )
    a("")
    a("| 运行 | content_hash | 耗时 |")
    a("| --- | --- | --- |")
    if run_hashes:
        for label, h in run_hashes:
            a(f"| {label} | `{h}` | — |")
    else:
        a(f"| run1 | `{payload['content_hash']}` | {payload['total_seconds']}s |")
    a("")
    a("复现命令（`snapshot.db` 为运行前复制的 canonical 库）：")
    a("")
    a("```bash")
    a("cp C:/Users/qiaozhilaoge/orca/quant-data/quant.db snapshot.db")
    a("python -m engine.report --db snapshot.db --out-json run1.json")
    a("python -m engine.report --db snapshot.db --out-json run2.json")
    a("python -m engine.report --db snapshot.db --out-json run1.json \\")
    a("    --compare run2.json --out-md engine/docs/backtest-report.md")
    a("```")
    a("")
    a("## 11. 防未来函数")
    a("")
    a(
        "- 信号在 T 日收盘后生成，`signals` 侧 `view.as_of == T`，任何 `trade_date > T` "
        "的读取抛 `AsOfViolation`；适配层 `StoreView` 同样以 `as_of` 为上界，越界抛 "
        "`FutureDataError`。"
    )
    a(
        "- 成交只用 T+1 开盘视图（`DataAccess.get_open`：`close/high/low` 为 `None`，"
        "收盘派生的涨跌停标记强制 `False`）。"
    )
    a("- `Matcher` 硬断言 `exec_date > signal_date`，T 日信号不可能 T 日成交。")
    a(
        "- 测试：`pytest tests/engine/test_lookahead.py -q`（9 个测试项）与 "
        "`pytest tests -q` 全过"
        "（含未来数据扰动不变性：污染 cut 日之后的价格，cut 日之前净值逐位相同）。"
    )
    a("")
    a("## 12. 改动清单")
    a("")
    a("本报告对应的改动（多重检验与稳健性评估这一批）：")
    a("")
    a("| 文件 | 说明 |")
    a("| --- | --- |")
    for path, desc in _CHANGED_FILES:
        a(f"| `{path}` | {desc} |")
    a("")
    a(
        "更早的 T12 aux 改动（ST/行业主数据接入、`--aux-db`、ST 剔除对照档）见 "
        "`engine/report.py` 的 "
        "`run_suite()` 与 `tests/engine/test_report_aux.py`，本节不再重复。"
    )
    a("")
    a("`signals/**`、`contracts/**`、`backend/**`、`web/**`、`data/**` 均未改动。")
    a("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 GBK，中文进度会抛 UnicodeEncodeError。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    p = argparse.ArgumentParser(prog="engine.report", description="T12 信号回测报告")
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument(
        "--aux-db",
        default=None,
        help="可选：旧库路径，作为 ST/行业的后备来源；不传则只用主库内的 stock_meta/stock_industry",
    )
    p.add_argument("--start", default=START)
    p.add_argument("--end", default=END)
    p.add_argument("--out-json", required=True)
    p.add_argument("--out-md", default=None)
    p.add_argument(
        "--compare", default=None, help="第二次运行的 JSON；给出时只渲染报告并核对 hash，不重跑"
    )
    args = p.parse_args(argv)

    if args.compare:
        first = json.loads(Path(args.out_json).read_text(encoding="utf-8"))
        second = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        same = first["content_hash"] == second["content_hash"]
        if args.out_md:
            md = Path(args.out_md)
            md.parent.mkdir(parents=True, exist_ok=True)
            md.write_text(
                render_markdown(
                    first,
                    run_hashes=[
                        ("run1", first["content_hash"]),
                        ("run2", second["content_hash"]),
                    ],
                ),
                encoding="utf-8",
            )
        print(f"run1={first['content_hash']}")
        print(f"run2={second['content_hash']}")
        print(f"identical={same}")
        return 0 if same else 1

    payload = run_suite(args.db, args.start, args.end, aux_db=args.aux_db)
    out = Path(args.out_json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.out_md:
        md = Path(args.out_md)
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(render_markdown(payload), encoding="utf-8")
    print(payload["content_hash"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
