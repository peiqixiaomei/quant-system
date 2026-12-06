"""预警引擎 CLI（收盘后批量）。

用法::

    # 列出规则声明
    python -m alerts.runner list

    # 单日评估并落库
    python -m alerts.runner run --date 2026-12-04 --db C:/.../quant.db --out data/alerts.sqlite

    # 区间回放：逐日评估 + 触发后 1/3/5 日超额收益统计（JSON 或 markdown 表格）
    python -m alerts.runner replay --start 2025-01-01 --end 2026-12-04 \
        --db C:/.../quant.db --format markdown
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from alerts.context import Dataset
from alerts.engine import AlertStore, run_day, select_rules
from alerts.replay import format_markdown, frequency_table, replay
from alerts.rules import describe_all


def _load(args) -> Dataset:
    db = args.db or os.environ.get("QUANT_DB")
    if not db:
        raise SystemExit("--db 或环境变量 QUANT_DB 必填")
    return Dataset.from_sqlite(db, args.start, args.end)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="收盘后批量预警引擎（研究参考 · 不可执行）")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出规则声明")
    p_list.add_argument("--indent", type=int, default=2)

    p_run = sub.add_parser("run", help="单日评估")
    p_run.add_argument("--date", required=True, help="as-of 交易日 YYYY-MM-DD")
    p_run.add_argument("--db", default=None)
    p_run.add_argument("--start", default=None, help="取数下界（提速）")
    p_run.add_argument("--end", default=None, help="取数上界（提速）")
    p_run.add_argument("--rule", action="append", default=[], help="只跑指定规则，可重复")
    p_run.add_argument("--out", default=None, help="落库路径（SQLite）；缺省只打印")
    p_run.add_argument("--indent", type=int, default=2)

    p_rep = sub.add_parser("replay", help="区间回放 + 触发后表现统计")
    p_rep.add_argument("--start", required=True)
    p_rep.add_argument("--end", required=True)
    p_rep.add_argument("--db", default=None)
    p_rep.add_argument("--rule", action="append", default=[])
    p_rep.add_argument("--format", choices=["json", "markdown"], default="markdown")
    p_rep.add_argument("--save", default=None, help="把区间预警落库（SQLite）")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.cmd == "list":
        print(json.dumps(describe_all(), ensure_ascii=False, indent=args.indent))
        return 0

    rule_ids = args.rule or None

    if args.cmd == "run":
        ds = _load(args)
        result = run_day(ds, args.date, rule_ids=rule_ids)
        if args.out:
            rules = select_rules(rule_ids)
            with AlertStore(args.out) as store:
                n = store.save_day(result, rules)
            print(f"写入 {n} 条预警到 {args.out}（{args.date}）", file=sys.stderr)
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=args.indent))
        return 0

    if args.cmd == "replay":
        ds = _load(args)
        days, table = replay(ds, args.start, args.end, rule_ids=rule_ids)
        if args.save:
            rules = select_rules(rule_ids)
            with AlertStore(args.save) as store:
                for res in days:
                    store.save_day(res, rules)
            print(f"回放预警已写入 {args.save}", file=sys.stderr)
        payload = {
            "start": args.start,
            "end": args.end,
            "trading_days": len(days),
            "frequency": frequency_table(days),
            "performance": [{k: v for k, v in row.items() if k != "_stats"} for row in table],
        }
        if args.format == "markdown":
            print("## 触发频率\n")
            print("| 规则 id | 总交易日 | 触发天数 | 触发天数占比 | 触发条数 | 活跃日均条数 "
                  "| 每天触发 |")
            print("|---|---:|---:|---:|---:|---:|---|")
            for f in payload["frequency"]:
                print(
                    f"| {f['rule_id']} | {f['total_days']} | {f['active_days']} | "
                    f"{f['active_day_ratio'] * 100:.1f}% | {f['alerts']} | "
                    f"{f['avg_alerts_per_active_day']} | {'是' if f['every_day'] else '否'} |"
                )
            print("\n## 触发后表现（绝对 / 超额）\n")
            print(format_markdown(table))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
