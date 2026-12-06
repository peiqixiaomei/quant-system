"""采集编排 CLI：collect -> land -> quality。

示例::

    # 拉一个交易日的 stock_daily（Baostock 前复权），落库并出质量报告
    python -m data.pipeline.run --dataset stock_daily --date 2026-12-04 --source baostock

    # AkShare 全市场快照口径
    python -m data.pipeline.run --dataset stock_daily --date 2026-12-04 --source akshare

    # 多数据集
    python -m data.pipeline.run --dataset limit_up_pool --dataset lhb_seat --date 2026-12-04

    # 只看质量报告，不采集
    python -m data.pipeline.run --report-only --date 2026-12-04
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from data.collectors import CollectorError, DatasetUnsupported, NotTradingDay
from data.collectors.akshare_collector import AkShareCollector
from data.collectors.baostock_collector import BaostockCollector
from data.pipeline.landing import ContractTableMissing, Landing, connect, ensure_schema, table_stats
from data.quality.report import build_report, render_markdown, save_report

log = logging.getLogger("data.pipeline.run")

# 报告覆盖的契约表（stock_fina 契约缺表，不纳入）
REPORT_TABLES = ["stock_daily", "sector_daily", "fund_flow", "lhb_seat", "limit_up_pool"]


def make_collector(source: str, con=None, date: str | None = None):
    if source == "akshare":
        return AkShareCollector()
    if source == "baostock":
        # 股票池优先复用已落库的当日快照：query_all_stock 在本网络极易超时
        codes = None
        if con is not None and date:
            codes = [r[0] for r in con.execute(
                "SELECT DISTINCT code FROM stock_daily WHERE trade_date=?", (date,))]
            codes = codes or None
        return BaostockCollector(universe_codes=codes)
    raise ValueError(f"未知数据源 {source}")


def run(
    datasets: list[str],
    date: str,
    source: str,
    db_path: str | None,
    *,
    as_of: str | None = None,
    report_only: bool = False,
) -> int:
    con = connect(db_path)
    ensure_schema(con)
    results: list[dict] = []

    if not report_only:
        collector = make_collector(source, con, date)
        lander = Landing(con, as_of=as_of)
        for dataset in datasets:
            try:
                df = collector.fetch(dataset, date)
            except NotTradingDay as exc:
                results.append(
                    {"dataset": dataset, "status": "not_trading_day", "message": str(exc)}
                )
                log.warning("%s: %s", dataset, exc)
                continue
            except DatasetUnsupported as exc:
                results.append({"dataset": dataset, "status": "unsupported", "message": str(exc)})
                log.error("%s: %s", dataset, exc)
                continue
            except CollectorError as exc:
                results.append({"dataset": dataset, "status": "fetch_failed", "message": str(exc)})
                log.error("%s 采集失败: %s", dataset, exc)
                continue
            try:
                written = lander.write(df, dataset)
            except ContractTableMissing as exc:
                results.append(
                    {"dataset": dataset, "status": "contract_missing", "message": str(exc)}
                )
                log.error("%s: %s", dataset, exc)
                continue
            stats = table_stats(con, dataset, date)
            results.append({
                "dataset": dataset, "status": "ok",
                "fetched": len(df), "written": written.rows_written,
                "as_of": written.as_of, "table_stats": stats,
            })
        if isinstance(collector, BaostockCollector):
            collector.close()

    if report_only:
        report_tables = list(REPORT_TABLES)
    else:
        report_tables = [d for d in datasets if d != "stock_fina"]
    report = build_report(con, report_tables, trade_date=date)
    paths = save_report(report, stem=f"quality_{date}")
    print(render_markdown(report))
    print(json.dumps({"collect": results, "report": paths}, ensure_ascii=False, indent=2))
    con.close()
    ok = all(r.get("status") == "ok" for r in results) if results else True
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A 股日频采集 -> 落地 -> 质量报告")
    parser.add_argument("--dataset", action="append", dest="datasets",
                        help="数据集，可重复；默认 stock_daily")
    parser.add_argument("--date", required=True, help="交易日 YYYY-MM-DD 或 YYYYMMDD")
    parser.add_argument("--source", default="baostock", choices=["akshare", "baostock"])
    parser.add_argument("--db", default=None, help="SQLite 路径，默认 data/quant.db")
    parser.add_argument("--as-of", default=None, help="覆盖 as_of 时点（测试/回填用）")
    parser.add_argument("--report-only", action="store_true", help="只出质量报告")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    datasets = args.datasets or ["stock_daily"]
    return run(
        datasets, args.date, args.source, args.db,
        as_of=args.as_of, report_only=args.report_only,
    )


if __name__ == "__main__":
    sys.exit(main())
