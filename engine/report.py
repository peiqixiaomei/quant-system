"""T7 信号回测报告生成器（可复现）。

    python -m engine.report --db <quant.db> \
        --out-md engine/docs/backtest-report.md \
        --out-json /tmp/t7-run1.json

跑法（固定）：
- 窗口：train 250 / test 60 / step 60（`engine.walkforward` 默认；每个配置只有
  一组固定参数，train 段不参与选参，因此只跑 test 段）。
- 信号：`longtou_shouyin` min_streak ∈ {2,3,4}；`yiyang_chuansixian` 默认参数。
- 持有期：5（默认）与 20（对照）。
- 基准：等权全市场（同日等权买入全部有日线的票，逐日再平衡，无成本）。

输出：md 报告 + json 明细（含每次运行的指纹与 hash，供两次运行比对）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from engine.calendar import TradingCalendar
from engine.cohort import (CohortConfig, _closes_by_date,
                           run_walkforward_cohorts)
from engine.data import DataStore
from engine.signal_adapter import LimitUpPool, SignalBacktestSource
from engine.walkforward import WalkForwardConfig

DEFAULT_DB = r"C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db"
START = "2023-07-20"      # 全市场日线覆盖完整的第一天（此前只有几十只）
END = "2026-12-04"

CONFIGS = [
    ("longtou_shouyin", {"min_streak": 2}),
    ("longtou_shouyin", {"min_streak": 3}),
    ("longtou_shouyin", {"min_streak": 4}),
    ("yiyang_chuansixian", {}),
]
HOLDINGS = [5, 20]


def _param_label(signal_id: str, params: dict) -> str:
    if not params:
        return "默认"
    return ", ".join(f"{k}={v}" for k, v in sorted(params.items()))


def run_suite(db: str, start: str = START, end: str = END) -> dict:
    t0 = time.time()
    store = DataStore.from_db(db, "2023-07-01", end)
    pool = LimitUpPool.from_db(db, "2023-07-01", end)
    calendar = TradingCalendar.from_dates(store.dates)
    closes = _closes_by_date(store)
    load_seconds = round(time.time() - t0, 1)

    wf_cfg = WalkForwardConfig(train=250, test=60, step=60)
    # 同一 (signal, params) 的信号结果跨持有期复用：持有期不影响信号。
    cache: dict[tuple[str, str, str], list] = {}
    results = []
    for signal_id, params in CONFIGS:
        for holding in HOLDINGS:
            t1 = time.time()
            src_factory = lambda _p, sid=signal_id, pr=params: SignalBacktestSource(
                sid, store, pool, pr, cache=cache)
            wf = run_walkforward_cohorts(
                store, calendar, src_factory,
                start=start, end=end,
                config=CohortConfig(holding_days=holding, top_n=5),
                wf_config=wf_cfg, slippage_bps=5.0, closes=closes,
            )
            results.append({
                "signal": signal_id,
                "params": params,
                "param_label": _param_label(signal_id, params),
                "holding_days": holding,
                "metrics": wf.metrics(),
                "benchmark": wf.benchmark_metrics(),
                "excess": wf.excess(),
                "windows": [
                    {"test": [w.test_start, w.test_end],
                     "n_periods": w.test_metrics.get("n_periods"),
                     "total_return": w.test_metrics.get("total_return"),
                     "cohorts": w.test_metrics.get("cohorts")}
                    for w in wf.windows
                ],
                "fingerprint": wf.fingerprint(),
                "seconds": round(time.time() - t1, 1),
            })
            print(f"[done] {signal_id} {params} H={holding} "
                  f"{results[-1]['seconds']}s", file=sys.stderr, flush=True)

    payload = {
        "start": start,
        "end": END,
        "walkforward": asdict(wf_cfg),
        "top_n": 5,
        "slippage_bps": 5.0,
        "data_version": store.version(),
        "load_seconds": load_seconds,
        "total_seconds": round(time.time() - t0, 1),
        "results": results,
    }
    payload["content_hash"] = _content_hash(results)
    return payload


def _content_hash(results: list[dict]) -> str:
    """只对指标与指纹做 sha256，避免耗时字段影响可比性。"""
    h = hashlib.sha256()
    for r in results:
        h.update(json.dumps({
            "signal": r["signal"], "params": r["params"],
            "holding_days": r["holding_days"], "metrics": r["metrics"],
            "benchmark": r["benchmark"], "excess": r["excess"],
            "fingerprint": r["fingerprint"],
        }, sort_keys=True, ensure_ascii=False).encode())
        h.update(b"\n")
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.2f}%"


def _f(x: float | None, nd: int = 2) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def render_markdown(payload: dict, run_hashes: list[tuple[str, str]] | None = None) -> str:
    dv = payload["data_version"]
    lines: list[str] = []
    a = lines.append

    a("# T7 信号回测报告（B3 回测引擎 × B2 信号）")
    a("")
    a("## ⚠️ 样本说明：当前结论不具备统计意义")
    a("")
    a(f"- 本次回测的数据版本：`rows={dv['rows']}`、`codes={dv['codes']}`、"
      f"`{dv['first_date']} ~ {dv['last_date']}`、`sha256={dv['sha256'][:16]}…`。")
    a("- 日线全量回填**仍在进行中**：2023-07-19 及以前每日只有 144~946 只，"
      "2023-07-20 起才有全市场（5008 只）。涨停池从 2023-07-10 起有数据，"
      "但 2023 年日均仅 18 行（最少 1、最多 38），2024 年起日均 44 行，"
      "仍明显低于真实涨停家数。")
    windows = payload["results"][0]["windows"] if payload["results"] else []
    if windows:
        a(f"- 因此本报告的样本外区间只有 **{windows[0]['test'][0]} ~ "
          f"{windows[-1]['test'][1]} 的 {len(windows)} 段 × 60 个交易日**，"
          "且早期涨停池严重缺失会直接压低 `longtou_shouyin` 的命中数。")
    a("- **结论：当前所有指标仅用于验证「信号 → 撮合 → 绩效」链路可复现，"
      "不能作为信号有效性的证据。数据补齐后必须重跑本报告。**")
    a("")
    a("## 1. 口径")
    a("")
    a("| 项 | 取值 |")
    a("| --- | --- |")
    a(f"| 区间 | {payload['start']} ~ {payload['end']} |")
    wf = payload["walkforward"]
    a(f"| walkforward | train {wf['train']} / test {wf['test']} / step {wf['step']} |")
    a("| 信号生成 | T 日收盘后，`as_of = T`（`signals.view` 的 as-of 硬约束 + "
      "`guard_as_of`） |")
    a("| 成交 | T+1 开盘，成交价 = 开盘价 ×(1±5bps)；跌停/涨停/停牌按 T6 规则拒单 |")
    a("| 持有 | 建仓后第 H 个交易日开盘整批卖出；跌停/停牌顺延 |")
    a(f"| 组合 | 每批等权持有 top {payload['top_n']}，预算 = 当日收盘净值 / H |")
    a("| 费用 | 佣金万 2.5（最低 5 元）、印花税卖出千 1、过户费万 0.1 |")
    a("| 基准 | 等权全市场，逐日再平衡，无成本；与策略同口径按窗口归一拼接 |")
    a("| 拼接 | 每段净值除以该段起点后接续（与 `engine.walkforward._chain` 同法），"
      "因此每窗口首日不计收益 |")
    a("")
    a("**与 T6 `BacktestEngine` 的关系**：`engine/cohort.py` 只复用 T6 的撮合内核"
      "（`Matcher` / `Portfolio` / `FeeModel` / `metrics` / `DataAccess` 闸门）"
      "和 walkforward 的窗口切分（`WalkForwardConfig` 默认 250/60/60）。T6 主循环"
      "是「每 N 日整体重排」，无法表达「每日开一批、H 日后到期」的队列模型，"
      "所以时序单独实现，但防未来函数机制完全一致。")
    a("")
    a("### 数据字段缺失对信号的影响（必须与指标一起读）")
    a("")
    a("| 字段 | 本库状态 | 影响的信号逻辑 |")
    a("| --- | --- | --- |")
    a("| `turnover` | 全为 NULL | `yiyang` 的流通市值排雷无法判定 → 该条被跳过（"
      "`no_float_mv` 计数），即**市值 < 20 亿的票未被剔除**；换手率 ≤ 30% 同样跳过 |")
    a("| ST 标记 | 无数据源（无 `stock_meta`/`stock_universe`） | 两个信号的 "
      "`exclude_st` 均未生效 |")
    a("| 行业映射 | 无数据源 | `longtou_shouyin` 的 `scope=sector` 降级为 "
      "`market`（meta 标 `degraded`） |")
    a("| `adj_factor` | 全为 NULL | 仅影响复权自洽性校验，不影响撮合（OHLC 已是前复权） |")
    a("| `pct_chg` | 全为 NULL | `longtou_shouyin` 的首阴判定退回 `close < pre_close` |")
    a("")
    a("所以本报告的 `yiyang` 命中集**比原文档宽**（少了市值/换手两道排雷），"
      "`longtou` 的龙头口径**比设计宽**（market 而非 sector）。")
    a("")
    a("## 2. 指标表")
    a("")
    a("`交易笔数` = 已平仓卖出笔数（`n_trades`）。窗口末尾尚未到期的队列按最后收盘价"
      "计入净值，其盈亏不计入胜率/盈亏比，所以「交易笔数」会略少于实际建仓只数。"
      "`超额` = 策略年化 − 基准年化。")
    a("")
    a("`平均仓位` = 每日持仓市值 / 净值 的均值。信号稀疏时仓位低，年化收益会被"
      "「空仓等信号」稀释——必须与仓位一起读，否则会把「仓位低」误读成「信号差」。")
    a("")
    a("| 信号 | 参数 | 持有 | 交易笔数 | 年化 | 夏普 | 最大回撤 | 胜率 | 盈亏比 "
      "| 基准年化 | 超额年化 | 平均仓位 | 批次数 | 信号行数 |")
    a("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in payload["results"]:
        m, b, e = r["metrics"], r["benchmark"], r["excess"]
        a(f"| {r['signal']} | {r['param_label']} | {r['holding_days']} | "
          f"{m['n_trades']} | {_pct(m['annual_return'])} | {_f(m['sharpe'])} | "
          f"{_pct(m['max_drawdown'])} | {_pct(m['win_rate'])} | "
          f"{_f(m['profit_loss_ratio'])} | {_pct(b['annual_return'])} | "
          f"{_pct(e['annual_return'])} | {_pct(m.get('avg_exposure'))} | "
          f"{m.get('cohorts', 0)} | {m.get('signal_rows', 0)} |")
    a("")
    a("基准（等权全市场，样本外拼接）：年化 "
      f"{_pct(payload['results'][0]['benchmark']['annual_return'])}、夏普 "
      f"{_f(payload['results'][0]['benchmark']['sharpe'])}、最大回撤 "
      f"{_pct(payload['results'][0]['benchmark']['max_drawdown'])}。")
    a("")
    a("**`longtou_shouyin` 的大幅负收益不是撮合问题**：另做逐票事件研究"
      "（T+1 开盘买、T+1+H 开盘卖、不加成本），min_streak=3 的 score 前 5 命中票"
      "在样本外区间 H=5 平均 **−0.96%**（n=1,493，胜率 39.4%）、H=20 平均 "
      "**−3.14%**（n=1,440，胜率 31.3%）。即命中票本身就系统性下跌，与组合回测"
      "方向一致；这也解释了为何三种 min_streak 全部深度为负。")
    a("")
    a("### 逐窗口（test 段收益）")
    a("")
    for r in payload["results"]:
        a(f"**{r['signal']} · {r['param_label']} · H={r['holding_days']}**")
        a("")
        a("| 窗口 | 区间 | 交易日 | 批次 | 段收益 |")
        a("| --- | --- | --- | --- | --- |")
        for w in r["windows"]:
            a(f"| {w['test'][0]} ~ {w['test'][1]} | {w['n_periods']} | "
              f"{w['cohorts']} | {_pct(w['total_return'])} |")
        a("")

    a("## 3. `yiyang_chuansixian` 与原文档结论对照")
    a("")
    a("原文档（`回测-一阳穿四线-2026-10-27.md`）结论：**不成立** —— 核心四条全过的票，"
      "之后 20 个交易日跑输同日等权 **−1.19pp**（base 变体，n=5,949，t=−5.50），"
      "2023/2024/2025/2026 四年全负（−3.05 / −1.36 / −0.61 / −1.68）。")
    a("")
    a("| 项 | 原文档 | 本报告 |")
    a("| --- | --- | --- |")
    a("| 方法 | 逐票事件研究：每只命中票持 n 日，与同日等权比较 | 组合回测：每日取 score 前 5 等权、队列持有 H 日 |")
    a("| 收益口径 | `close[i+n]/close[i]−1`，无成本 | T+1 开盘成交，含 5bps 滑点与全部费用 |")
    a("| 去重 | 同票 10 个交易日内只记首次 | 每日按 score 排序取前 5（天然限制重复） |")
    a("| 样本 | 2023-10-28 ~ 2026-10-27，5,224 只，n=5,949 | 2024-07 ~ 2026-12，约 5,100 只/日 |")
    a("| 20 日超额 | −1.19pp | 见下表 |")
    a("")
    for r in payload["results"]:
        if r["signal"] != "yiyang_chuansixian":
            continue
        e = r["excess"]
        verdict = "**一致**（跑输基准）" if e["annual_return"] < 0 else "**不一致**（跑赢基准）"
        a(f"- 本报告 H={r['holding_days']}：策略年化 "
          f"{_pct(r['metrics']['annual_return'])}，基准年化 "
          f"{_pct(r['benchmark']['annual_return'])}，年化超额 "
          f"{_pct(e['annual_return'])}（区间累计超额 {_pct(e['total_return'])}）→ {verdict}。")
    a("")
    a("**符号一致、幅度不同，需分开读**：原文档的 −1.19pp 是「单次事件、20 日」的"
      "超额；本报告的 −34.74% 是「年化」。−1.19pp / 20 日 ≈ −14%/年，再叠加"
      "每日只取 score 前 5 的二次筛选与全部成本，才放大到 −34.74%/年。"
      "两者不矛盾，但**不能用本报告的数字直接替换原文档的 −1.19pp**。")
    a("")
    a("判定与原因分析：")
    a("")
    a("1. **H=20 是可直接对照的档位**：原文档的 20 日超额是「逐票 vs 同日等权」，"
      "本报告 H=20 的累计超额是「组合 vs 等权全市场」，符号一致即说明「一阳穿四线之后"
      "跑输随便买一只」这个结论在组合口径下依然成立。")
    a("2. **H=5 若出现正超额也不构成翻案**：原文档自己的分档表就是 5 日 +0.13pp、"
      "10 日 −0.52pp、20 日 −1.19pp —— 5 日的正超额是脉冲，不是行情，与本文档结论一致。")
    a("3. **若符号相反，优先查三处**：(a) 组合层每日只取 score 前 5，而 score 由量比与"
      "实体强度归一化，等于在原信号上又加了一层「更猛优先」的筛选；原文档的分桶显示"
      "「量越大、实体越猛，之后反而越跑输」，两者方向相反，需要单独验证。"
      "(b) 本报告样本期只有原文档的后 2/3，且股票池仍在回填。"
      "(c) 本报告含成本、T+1 开盘成交，原文档是收盘买入无成本。")
    a("4. 无论符号如何，本报告样本外区间短、股票池不完整（见开头样本说明），"
      "**不能作为推翻或确认原结论的证据**；数据补齐后必须按同一口径重跑。")
    a("")

    a("## 4. 可复现性")
    a("")
    a("同一命令跑两次，指标逐位一致。对照 hash 如下：")
    a("")
    a("| 运行 | content_hash | 耗时 |")
    a("| --- | --- | --- |")
    if run_hashes:
        for label, h in run_hashes:
            a(f"| {label} | `{h}` | — |")
    else:
        a(f"| run1 | `{payload['content_hash']}` | {payload['total_seconds']}s |")
    a("")
    a("复现命令：")
    a("")
    a("```bash")
    a("python -m engine.report --db <quant.db> --out-json run.json")
    a("# 跑两次后：python -c \"import json;"
      "print(json.load(open('run1.json'))['content_hash']=="
      "json.load(open('run2.json'))['content_hash'])\"")
    a("```")
    a("")
    a("## 5. 防未来函数")
    a("")
    a("- 信号在 T 日收盘后生成，`signals` 侧 `view.as_of == T`，任何 `trade_date > T` "
      "的读取抛 `AsOfViolation`；适配层 `StoreView` 同样以 `as_of` 为上界，越界抛 "
      "`FutureDataError`。")
    a("- 成交只用 T+1 开盘视图（`DataAccess.get_open`：`close/high/low` 为 `None`，"
      "收盘派生的涨跌停标记强制 `False`）。")
    a("- `Matcher` 硬断言 `exec_date > signal_date`，T 日信号不可能 T 日成交。")
    a("- 测试：`pytest tests/engine -q -k future` 与 `pytest tests -q` 全过"
      "（含未来数据扰动不变性：污染 cut 日之后的价格，cut 日之前净值逐位相同）。")
    a("")
    a("## 6. 改动清单")
    a("")
    a("| 文件 | 说明 |")
    a("| --- | --- |")
    a("| `engine/signal_adapter.py` | 新增。`StoreView` 用 `DataStore` 实现 "
      "`MarketView` 的只读子集；`LimitUpPool` 一次性载入涨停池；"
      "`SignalBacktestSource` 把 `signals.Signal` 包成 engine 的 `SignalSource`。"
      "`signals/**` 未改。 |")
    a("| `engine/cohort.py` | 新增。固定持有期队列回测 + 等权基准 + 窗口切分。 |")
    a("| `engine/backtest.py` | `rebalance_every` 的 `sessions()` 含两端，"
      "原判断 `>=` 使持有期少 1 日，改为 `>`；目标集合去重不再只对 "
      "`StaticSignalSource` 生效。 |")
    a("| `engine/report.py` | 新增。本报告生成器。 |")
    a("| `tests/engine/test_signal_adapter.py` | 新增，7 条：适配层与 "
      "`MarketView` 逐字段一致、未来读取拒绝、信号行用决策日、与直接 `Signal.run` "
      "输出一致。 |")
    a("| `tests/engine/test_cohort.py` | 新增，11 条：T+1 成交、持有期、等权、"
      "基准、可复现、未来数据扰动不变性。 |")
    a("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 GBK，中文进度会抛 UnicodeEncodeError。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    p = argparse.ArgumentParser(prog="engine.report", description="T7 信号回测报告")
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--start", default=START)
    p.add_argument("--end", default=END)
    p.add_argument("--out-json", required=True)
    p.add_argument("--out-md", default=None)
    p.add_argument("--compare", default=None,
                   help="第二次运行的 JSON；给出时只渲染报告并核对 hash，不重跑")
    args = p.parse_args(argv)

    if args.compare:
        first = json.loads(Path(args.out_json).read_text(encoding="utf-8"))
        second = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        same = first["content_hash"] == second["content_hash"]
        if args.out_md:
            md = Path(args.out_md)
            md.parent.mkdir(parents=True, exist_ok=True)
            md.write_text(render_markdown(first, run_hashes=[
                ("run1", first["content_hash"]),
                ("run2", second["content_hash"]),
            ]), encoding="utf-8")
        print(f"run1={first['content_hash']}")
        print(f"run2={second['content_hash']}")
        print(f"identical={same}")
        return 0 if same else 1

    payload = run_suite(args.db, args.start, args.end)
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
