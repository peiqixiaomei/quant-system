"""CLI 入口。

    python -m engine.runner --signal demo_rotation --start 2021-01-04 --end 2026-12-04 \
        --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db

    # 消费 B2 导出的信号表（CSV: code,trade_date,direction,score）
    python -m engine.runner --signal-file signals.csv --start ... --end ...

    # walkforward（train 250 / test 60 / step 60）
    python -m engine.runner --signal demo_rotation --walkforward --start ... --end ...

输出：stdout 一行 JSON（指标 + 指纹）；--out 可另存完整结果。
退出码：0 正常，2 参数/数据错误。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from engine.backtest import BacktestConfig, BacktestEngine
from engine.calendar import TradingCalendar
from engine.data import DataStore
from engine.demo_signals import DemoRotationSignal
from engine.matcher import FeeModel, Matcher
from engine.signals import SignalRow, SignalSource, StaticSignalSource
from engine.walkforward import WalkForwardConfig, run_walkforward

DEFAULT_DB = os.environ.get(
    "QUANT_DB", r"C:/Users/qiaozhilaoge/orca/quant-data/quant.db"
)
BUILTIN_SIGNALS = {
    "demo_rotation": lambda params: DemoRotationSignal(
        lookback=int(params.get("lookback", 20))),
}


def load_signal_csv(path: str | Path) -> StaticSignalSource:
    table: dict[str, list[SignalRow]] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            r = SignalRow(code=row["code"].strip(), trade_date=row["trade_date"].strip(),
                          direction=int(row["direction"]),
                          score=float(row.get("score") or 0.0))
            table.setdefault(r.trade_date, []).append(r)
    return StaticSignalSource(table)


def build_source(args) -> SignalSource:
    if args.signal_file:
        return load_signal_csv(args.signal_file)
    if args.signal in BUILTIN_SIGNALS:
        return BUILTIN_SIGNALS[args.signal]({"lookback": args.lookback})
    raise SystemExit(f"未知信号: {args.signal}（内置: {', '.join(BUILTIN_SIGNALS)}）")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="engine.runner", description="T6 回测撮合内核 CLI")
    p.add_argument("--signal", default="demo_rotation", help="内置信号 id")
    p.add_argument("--signal-file", help="CSV 信号表（code,trade_date,direction,score）")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--cash", type=float, default=1_000_000.0)
    p.add_argument("--top-n", type=int, default=5)
    p.add_argument("--rebalance-every", type=int, default=20)
    p.add_argument("--lookback", type=int, default=20)
    p.add_argument("--slippage-bps", type=float, default=5.0)
    p.add_argument("--walkforward", action="store_true")
    p.add_argument("--train", type=int, default=250)
    p.add_argument("--test", type=int, default=60)
    p.add_argument("--step", type=int, default=60)
    p.add_argument("--lookbacks", default="10,20,40",
                   help="walkforward 参数网格（lookback 逗号分隔）")
    p.add_argument("--out", help="完整结果 JSON 输出路径")
    args = p.parse_args(argv)

    try:
        store = DataStore.from_db(args.db, args.start, args.end)
    except (FileNotFoundError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    calendar = TradingCalendar.from_dates(store.dates)
    if len(calendar) == 0:
        print("error: 区间内无行情", file=sys.stderr)
        return 2

    matcher = Matcher(fees=FeeModel(), slippage_bps=args.slippage_bps)
    bt_cfg = BacktestConfig(initial_cash=args.cash, top_n=args.top_n,
                            rebalance_every=args.rebalance_every)

    if args.walkforward:
        if args.signal_file:
            source = build_source(args)
            def make_source(_params):
                return source
            grid = [{}]
        else:
            def make_source(params):
                return BUILTIN_SIGNALS[args.signal](params)
            grid = [{"lookback": int(x)} for x in args.lookbacks.split(",") if x.strip()]
        wf = run_walkforward(
            store, calendar, make_source, grid,
            start=args.start, end=args.end, bt_config=bt_cfg,
            wf_config=WalkForwardConfig(train=args.train, test=args.test, step=args.step),
            slippage_bps=args.slippage_bps,
        )
        payload = {
            "mode": "walkforward",
            "signal": args.signal if not args.signal_file else args.signal_file,
            "start": args.start, "end": args.end,
            "windows": [
                {"train": [w.train_start, w.train_end],
                 "test": [w.test_start, w.test_end],
                 "test_metrics": w.test_metrics}
                for w in wf.windows
            ],
            "oos_metrics": wf.metrics(),
            "data_version": store.version(),
            "fingerprint": wf.fingerprint(),
        }
    else:
        source = build_source(args)
        res = BacktestEngine(store, calendar, source, matcher, bt_cfg).run(
            args.start, args.end)
        payload = {
            "mode": "single",
            "signal": args.signal if not args.signal_file else args.signal_file,
            "start": args.start, "end": args.end,
            "metrics": res.metrics(),
            "trades": len(res.fills),
            "rejected": sum(1 for f in res.fills if f.status == "rejected"),
            "signal_rows": res.signal_rows,
            "data_version": store.version(),
            "fingerprint": res.fingerprint(),
        }

    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
