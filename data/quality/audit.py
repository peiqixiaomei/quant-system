"""数据质量巡检 CLI：逐项检查 -> JSON + Markdown + 历史快照 + 趋势 diff。

用法::

    python -m data.quality.audit --db C:/.../quant.db
    python -m data.quality.audit --db ... --start 2024-01-01 --end 2026-12-04
    python -m data.quality.audit --db ... --diff latest     # 与上一次快照对比
    python -m data.quality.audit --db ... --no-partial      # 覆盖率类问题按 WARN 报

安全约束（红线）：
- 只读 canonical 库，连接一律 ``file:...?mode=ro``，绝不写入；
- 不 import baostock、不发起任何网络请求；
- 结果只写 JSON/Markdown 文件，不建库表。

退出码：有 ERROR 返回 1，否则 0。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from data.quality.checks import CHECKS
from data.quality.checks.base import CheckResult, Context, connect_ro

DEFAULT_OUT = Path(__file__).resolve().parent / "reports"
DEFAULT_LEGACY_DB = "D:/codefile/Codex/ai-hub/backend/data/app-market.db"


@dataclass
class AuditResult:
    generated_at: str
    db: str
    scope: dict
    checks: list[CheckResult]

    @property
    def counts(self) -> dict[str, int]:
        counts = {"ERROR": 0, "WARN": 0, "INFO": 0}
        for c in self.checks:
            for f in c.findings:
                counts[f.severity] = counts.get(f.severity, 0) + 1
        return counts

    @property
    def overall_ok(self) -> bool:
        return self.counts["ERROR"] == 0

    def as_dict(self) -> dict:
        return {
            "schema": "data-quality-audit/1",
            "generated_at": self.generated_at,
            "db": self.db,
            "scope": self.scope,
            "overall_ok": self.overall_ok,
            "counts": self.counts,
            "checks": [c.as_dict() for c in self.checks],
        }


def run_audit(db: str | Path, ctx: Context | None = None) -> AuditResult:
    ctx = ctx or Context()
    con = connect_ro(db)
    try:
        results = [mod.run(con, ctx) for mod in CHECKS]
    finally:
        con.close()
    return AuditResult(
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        db=str(db),
        scope={"start": ctx.start, "end": ctx.end, "partial": ctx.partial,
               "samples": ctx.samples},
        checks=results,
    )


# ------------------------------------------------------------------ Markdown
def _coverage(result: AuditResult) -> dict | None:
    for c in result.checks:
        if c.id == "pool_coverage" and c.metrics.get("pool_total"):
            return c.metrics
    return None


def _pool_table_coverage(result: AuditResult) -> dict[str, dict]:
    for c in result.checks:
        if c.id == "pool_calendar":
            return c.metrics.get("code_coverage") or {}
    return {}


def _pool_table_note(result: AuditResult) -> str:
    """池表不受 stock_daily 回填影响，结论里要分开说，别让读者以为它们也不可用。"""
    cov = _pool_table_coverage(result)
    if not cov:
        return ""
    parts = [f"{t} {m['covered']}/{m['pool_total']}（{m['coverage_rate'] * 100:.1f}%）"
             for t, m in cov.items()]
    return "；池表不受本次回填影响：" + "、".join(parts)


def conclusion(result: AuditResult) -> str:
    """结论必须同时反映一致性 ERROR 与股票池覆盖率，否则「可进入回测」是误导。

    「覆盖不足仅限已覆盖样本」只挂在 stock_daily 上；limit_up_pool / fund_flow
    等池表覆盖良好，需在结论里单独点明，避免读者误以为它们也不可用。
    """
    counts = result.counts
    cov = _coverage(result)
    total = (cov or {}).get("pool_total") or 0
    covered = (cov or {}).get("covered") or 0
    rate = (cov or {}).get("coverage_rate") or 0.0
    coverage = f"{covered}/{total}（{rate * 100:.1f}%）"
    table_note = _pool_table_note(result)
    if counts["ERROR"]:
        return (f"存在 {counts['ERROR']} 个 ERROR，不建议直接用于回测"
                + (f"；当前 stock_daily 覆盖 {coverage}{table_note}。" if total else "。"))
    if not total:
        return "无一致性 ERROR，但 stock_daily 覆盖率不可得，结论仅限已覆盖样本。"
    if covered >= total:
        return f"可进入回测（无 ERROR，stock_daily 覆盖 {coverage}）。"
    return (f"无一致性 ERROR，但 stock_daily 仅覆盖 {coverage}，"
            "本结论只对已覆盖样本成立，回填完成后必须复跑"
            f"{table_note}。")


def render_markdown(result: AuditResult) -> str:
    counts = result.counts
    scope = result.scope
    cov = _coverage(result)
    coverage_line = ""
    if cov:
        coverage_line = (f"- stock_daily 覆盖率：{cov['covered']}/{cov['pool_total']}"
                         f"（{cov['coverage_rate'] * 100:.1f}%）")
    table_cov = _pool_table_coverage(result)
    table_line = ""
    if table_cov:
        table_line = "- 池表 code 覆盖：" + "、".join(
            f"{t} {m['covered']}/{m['pool_total']}（{m['coverage_rate'] * 100:.1f}%）"
            for t, m in table_cov.items())
    lines = [
        "# 数据质量巡检报告",
        "",
        f"- 生成时间：{result.generated_at}",
        f"- 数据库：`{result.db}`（只读 mode=ro，巡检全程未发起任何网络请求）",
        f"- 范围：{scope.get('start') or '最早'} ~ {scope.get('end') or '最新'}",
        f"- 分级：ERROR {counts['ERROR']} / WARN {counts['WARN']} / INFO {counts['INFO']}",
        *([coverage_line] if coverage_line else []),
        *([table_line] if table_line else []),
        f"- 结论：{conclusion(result)}",
        "",
        "| # | 检查 | 状态 | 问题数 | 摘要 |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for i, c in enumerate(result.checks, 1):
        if c.skipped:
            summary = f"跳过：{c.skipped}"
        elif c.findings:
            summary = "；".join(f"[{f.severity}] {f.message}" for f in c.findings)
        else:
            summary = "无发现" + (f"（{'；'.join(c.notes)}）" if c.notes else "")
        lines.append(f"| {i} | {c.title} | {c.status} | {len(c.findings)} | {summary} |")

    lines += ["", "## 明细", ""]
    for c in result.checks:
        lines += [f"### {c.id} · {c.title}", ""]
        if c.skipped:
            lines += [f"跳过：{c.skipped}", ""]
            continue
        if c.metrics:
            lines += ["指标：`" + json.dumps(c.metrics, ensure_ascii=False) + "`", ""]
        for note in c.notes:
            lines += [f"- 说明：{note}"]
        if not c.findings:
            if not c.notes:
                lines += ["- 无发现"]
            lines += [""]
            continue
        for f in c.findings:
            lines += [
                f"**[{f.severity}] {f.message}**",
                "",
                f"- 类型：`{f.kind}`；实体：`{f.entity}`；影响面："
                f"`{json.dumps(f.impact, ensure_ascii=False)}`",
            ]
            if f.note:
                lines.append(f"- 备注：{f.note}")
            if f.samples:
                keys = list(f.samples[0].keys())
                lines.append("")
                lines.append("| " + " | ".join(keys) + " |")
                lines.append("| " + " | ".join("---" for _ in keys) + " |")
                for s in f.samples:
                    lines.append("| " + " | ".join(
                        "" if s.get(k) is None else str(s.get(k)) for k in keys) + " |")
            else:
                lines.append("- 样本：无（按规格，无样本的问题不予上报）")
            lines.append("")
    lines += [
        "---",
        "口径：停牌行（volume<=0/空串）不参与价格类检查；pct_chg 空串/NULL 视为缺失，"
        "不计为不一致；覆盖率类问题在回填未完成时降级 INFO。",
        "巡检不联网、不 import baostock；数据库连接一律 `file:...?mode=ro`。",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ 快照/趋势
def save_snapshot(result: AuditResult, out_dir: str | Path = DEFAULT_OUT) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = f"audit_{stamp}"
    json_path = out / f"{stem}.json"
    md_path = out / f"{stem}.md"
    payload = result.as_dict()
    payload["snapshot_stem"] = stem
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(result), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path), "stem": stem}


def _snapshots(out_dir: Path) -> list[Path]:
    return sorted(out_dir.glob("audit_*.json"))


def load_previous(out_dir: str | Path = DEFAULT_OUT, *, exclude: str | None = None) -> dict | None:
    """取最近一次快照（排除本次刚写入的 stem）。"""
    files = [p for p in _snapshots(Path(out_dir)) if not exclude or exclude not in p.name]
    if not files:
        return None
    return json.loads(files[-1].read_text(encoding="utf-8"))


def _finding_index(report: dict) -> dict[str, dict]:
    out = {}
    for c in report.get("checks", []):
        for f in c.get("findings", []):
            out[f["fingerprint"]] = f
    return out


def diff_reports(current: dict, previous: dict | None) -> dict:
    """按 fingerprint 对比两次巡检：新增 / 消失 / 仍在。"""
    if previous is None:
        return {"baseline": None, "added": [], "resolved": [], "persisting": [],
                "note": "无历史快照，本次作为基线"}
    cur = _finding_index(current)
    prev = _finding_index(previous)
    added = [cur[k] for k in cur.keys() - prev.keys()]
    resolved = [prev[k] for k in prev.keys() - cur.keys()]
    persisting = [cur[k] for k in cur.keys() & prev.keys()]
    order = {"ERROR": 2, "WARN": 1, "INFO": 0}
    added.sort(key=lambda f: -order.get(f["severity"], 0))
    resolved.sort(key=lambda f: -order.get(f["severity"], 0))
    return {
        "baseline": previous.get("generated_at"),
        "added": added,
        "resolved": resolved,
        "persisting": persisting,
        "counts": {
            "added": len(added), "resolved": len(resolved),
            "persisting": len(persisting),
        },
    }


def render_diff(diff: dict) -> str:
    lines = ["# 巡检趋势 diff", ""]
    if diff.get("baseline") is None:
        lines.append(diff.get("note", "无历史快照"))
        return "\n".join(lines) + "\n"
    lines += [f"- 基线：{diff['baseline']}",
              f"- 新增 {diff['counts']['added']} / 消失 {diff['counts']['resolved']} / "
              f"仍在 {diff['counts']['persisting']}", ""]
    for label, key in (("新增问题", "added"), ("已消失问题", "resolved")):
        lines += [f"## {label}（{len(diff[key])}）", ""]
        if not diff[key]:
            lines += ["- 无", ""]
            continue
        lines += ["| 级别 | 检查 | 类型 | 实体 | 摘要 |", "| --- | --- | --- | --- | --- |"]
        for f in diff[key]:
            lines.append(f"| {f['severity']} | {f['check_id']} | {f['kind']} | "
                         f"{f['entity']} | {f['message']} |")
        lines.append("")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="数据质量巡检（只读，不联网）")
    ap.add_argument("--db", required=True, help="canonical 库路径（只读打开）")
    ap.add_argument("--start", default=None, help="起始 trade_date（含）")
    ap.add_argument("--end", default=None, help="结束 trade_date（含）")
    ap.add_argument("--samples", type=int, default=10, help="每个问题保留的样本行数")
    ap.add_argument("--no-partial", action="store_true",
                    help="关闭回填未完成降级：覆盖率类问题按 WARN 报")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="快照输出目录")
    ap.add_argument("--no-save", action="store_true", help="只打印，不写快照")
    ap.add_argument("--diff", choices=["none", "previous"], default="previous",
                    help="与上一次快照对比（默认 previous）")
    ap.add_argument("--delisted-db", default=None, help="含退市清单的只读 SQLite")
    ap.add_argument("--delisted-table", default=None, help="退市清单表名")
    ap.add_argument("--delist-period-file", default=None,
                    help="退市整理期区间清单（本地 JSON/CSV：code,start_date,end_date）")
    ap.add_argument("--legacy-db", default=DEFAULT_LEGACY_DB,
                    help=f"旧库（只读），迁移/逐行比对用；默认 {DEFAULT_LEGACY_DB}")
    ap.add_argument("--legacy-table", default=None,
                    help="旧库涨停池表名，默认 st_limit_stock")
    ap.add_argument("--legacy-table-stock-daily", default=None,
                    help="旧库日线表名，默认 st_stock_daily")
    ap.add_argument("--json", action="store_true", help="stdout 只输出 JSON")
    args = ap.parse_args(argv)

    ctx = Context(start=args.start, end=args.end, samples=args.samples,
                  partial=not args.no_partial,
                  delisted_db=args.delisted_db, delisted_table=args.delisted_table,
                  delist_period_file=args.delist_period_file,
                  legacy_db=args.legacy_db, legacy_table=args.legacy_table,
                  legacy_table_stock_daily=args.legacy_table_stock_daily)
    result = run_audit(args.db, ctx)
    payload = result.as_dict()

    saved = None
    diff = None
    if not args.no_save:
        previous = load_previous(args.out)
        saved = save_snapshot(result, args.out)
        if args.diff == "previous":
            diff = diff_reports(payload, previous)
            payload["diff"] = diff
            Path(saved["json"]).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            diff_path = Path(saved["json"]).with_suffix(".diff.md")
            diff_path.write_text(render_diff(diff), encoding="utf-8")
            saved["diff"] = str(diff_path)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        counts = result.counts
        print(f"巡检完成：ERROR {counts['ERROR']} / WARN {counts['WARN']} / INFO {counts['INFO']}")
        cov = _coverage(result)
        if cov:
            print(f"股票池覆盖：{cov['covered']}/{cov['pool_total']}"
                  f"（{cov['coverage_rate'] * 100:.1f}%）")
        print(f"结论：{conclusion(result)}")
        for c in result.checks:
            if c.skipped:
                print(f"  - {c.id}: 跳过（{c.skipped}）")
                continue
            for f in c.findings:
                print(f"  [{f.severity}] {c.id}/{f.kind}: {f.message}")
        if saved:
            print(f"快照：{saved['json']}")
            print(f"       {saved['markdown']}")
            if "diff" in saved:
                print(f"diff：{saved['diff']}")
        if diff and diff.get("baseline"):
            print(f"对比基线 {diff['baseline']}：新增 {diff['counts']['added']} / "
                  f"消失 {diff['counts']['resolved']} / 仍在 {diff['counts']['persisting']}")
    return 0 if result.overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
