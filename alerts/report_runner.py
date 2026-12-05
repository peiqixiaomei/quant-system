"""报告 CLI：生成 / 查询收盘复盘与研究报告。

用法::

    # 生成当日收盘复盘并落库（模板版，无任何 API key 依赖）
    python -m alerts.report_runner build --date 2026-12-04 \
        --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
        --out data/reports.sqlite

    # 研究报告（含历史回放超额与按日聚类 t）
    python -m alerts.report_runner build --date 2026-12-04 --type research \
        --db <quant.db> --out data/reports.sqlite

    # 查询已落库的报告
    python -m alerts.report_runner show --date 2026-12-04 --out data/reports.sqlite
    python -m alerts.report_runner list --limit 20 --out data/reports.sqlite
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from alerts.report import REPORT_TYPES
from alerts.reports import build_and_store, get_report, list_reports


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="收盘复盘 / 研究报告（研究参考 · 不可执行 · 未回测）")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="生成报告并落库（幂等）")
    b.add_argument("--date", required=True, help="trade_date YYYY-MM-DD")
    b.add_argument("--type", default="daily_review", choices=REPORT_TYPES)
    b.add_argument("--db", default=os.environ.get("QUANT_DB"), help="canonical 库（只读）")
    b.add_argument("--alerts-db", default=None, help="预警库（只读，默认 data/alerts.sqlite）")
    b.add_argument("--out", default=None, help="报告库（默认 data/reports.sqlite）")
    b.add_argument("--replay-start", default=None, help="研究回放窗口起始日（默认近 500 交易日）")
    b.add_argument("--no-signals", action="store_true", help="不取/不跑当日信号")
    b.add_argument("--no-replay", action="store_true", help="研究报告不跑历史回放")
    b.add_argument("--format", choices=["json", "markdown"], default="markdown")
    b.add_argument("--indent", type=int, default=2)

    s = sub.add_parser("show", help="读取某日报告")
    s.add_argument("--date", required=True)
    s.add_argument("--out", default=None)
    s.add_argument("--format", choices=["json", "markdown"], default="markdown")

    lst = sub.add_parser("list", help="列出已落库报告")
    lst.add_argument("--limit", type=int, default=None)
    lst.add_argument("--type", default=None, choices=REPORT_TYPES)
    lst.add_argument("--out", default=None)
    lst.add_argument("--indent", type=int, default=2)
    return p


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 GBK，报告含 Σ/² 等字符；统一按 UTF-8 输出。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)

    if args.cmd == "build":
        if not args.db:
            raise SystemExit("--db 或环境变量 QUANT_DB 必填")
        stored = build_and_store(
            args.date,
            args.db,
            report_type=args.type,
            alerts_db=args.alerts_db,
            out_db=args.out,
            replay_start=args.replay_start,
            include_signals=not args.no_signals,
            include_replay=not args.no_replay,
        )
        if args.format == "markdown":
            print(stored["markdown"])
        else:
            print(json.dumps(stored, ensure_ascii=False, indent=args.indent, sort_keys=True))
        return 0

    if args.cmd == "show":
        data = get_report(args.date, out_db=args.out)
        if data is None:
            print(f"{args.date} 无已落库报告", file=sys.stderr)
            return 2
        if args.format == "markdown":
            for item in data["reports"]:
                print(item["markdown"])
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.cmd == "list":
        print(
            json.dumps(
                list_reports(args.type, args.limit, out_db=args.out),
                ensure_ascii=False,
                indent=args.indent,
                sort_keys=True,
            )
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
