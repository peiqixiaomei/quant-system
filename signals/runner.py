"""信号运行器。

用法::

    python -m signals.runner --signal longtou_shouyin --date 2026-12-04 \
        --db C:/path/quant.db [--aux-db 旧库] [--out json|table] [--result-db 路径]
    python -m signals.runner --signal yiyang_chuansixian --date 2026-12-04 \
        --param advanced=true --param min_float_mv=0 --out json

数据库优先级：``--db`` > 环境变量 ``QUANT_DB``。
``--out json``（默认）打印完整 RunResult；``--out table`` 写入 ``signals/schema.sql``
定义的 ``signal_result`` 表（需要可写库，用 ``--result-db`` 指定，或 ``--db`` 本身可写）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from signals.base import DISCLAIMER, SignalError
from signals.registry import all_signals, describe_all, get
from signals.view import open_view

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = Path(__file__).resolve().parent / "schema.sql"


def _parse_params(items: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"--param 需要 key=value，收到 {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _write_table(db_path: str, run, params: dict) -> int:
    path = Path(db_path)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            (
                run.signal_id,
                run.signal_version,
                run.trade_date,
                r.code,
                r.trade_date,
                r.direction,
                r.score,
                r.reason,
                run.status,
                run.disclaimer,
                json.dumps(params, ensure_ascii=False, sort_keys=True),
                now,
            )
            for r in run.results
        ]
        # 同一 (signal, version, trade_date) 整批替换，保证幂等。
        with conn:
            conn.execute(
                "DELETE FROM signal_result WHERE signal_id=? AND signal_version=? "
                "AND trade_date=?",
                (run.signal_id, run.signal_version, run.trade_date),
            )
            conn.executemany(
                "INSERT INTO signal_result (signal_id, signal_version, trade_date, code, "
                "hit_date, direction, score, reason, status, disclaimer, params_json, "
                "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
        return len(rows)
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="信号运行器（研究参考 · 不可执行 · 未回测）")
    p.add_argument("--signal", required=True, help="信号 id，或 list 列出全部")
    p.add_argument("--date", help="截止交易日 YYYY-MM-DD（as_of）")
    p.add_argument("--db", default=os.environ.get("QUANT_DB"), help="行情库（只读）")
    p.add_argument("--aux-db", default=None, help="补充库（ST/行业，只读）")
    p.add_argument("--param", action="append", default=[], help="覆盖参数 key=value，可重复")
    p.add_argument("--out", choices=["json", "table"], default="json")
    p.add_argument("--result-db", default=None, help="--out table 的写入库")
    p.add_argument("--indent", type=int, default=2)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.signal == "list":
        print(json.dumps(describe_all(), ensure_ascii=False, indent=args.indent))
        return 0

    if not args.date:
        raise SystemExit("--date 必填（as_of 截止交易日）")
    if not args.db:
        raise SystemExit("--db 或环境变量 QUANT_DB 必填")

    try:
        sig = get(args.signal)
    except KeyError as exc:
        raise SystemExit(str(exc)) from exc

    view = open_view(args.db, args.date, aux_db=args.aux_db)
    try:
        run = sig.run(view, args.date, _parse_params(args.param))
    except SignalError as exc:
        print(f"[signal-error] {exc}", file=sys.stderr)
        return 2

    if args.out == "json":
        print(json.dumps(run.to_dict(), ensure_ascii=False, indent=args.indent))
    else:
        target = args.result_db
        if not target:
            raise SystemExit("--out table 需要 --result-db 指定可写库")
        n = _write_table(target, run, run.params)
        print(
            f"写入 {n} 行到 {target} signal_result "
            f"(signal={run.signal_id} date={run.trade_date} "
            f"status={run.status} disclaimer={DISCLAIMER})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
