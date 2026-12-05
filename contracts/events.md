# 事件 Schema v0.2（收盘后批量）

> v0.2 变更：`alert.triggered.severity` 取值域由 `info|warning|critical` 更正为
> `info|low|medium|high`，与 `alerts/base.py` 的 `SEVERITIES`、`alert` 表、
> `GET /alerts` 的响应 schema 统一。v0.1 的取值域从未被任何实现产出过，
> 是照抄通用模板留下的错误。

## alert.triggered（预警命中）
```json
{
  "event": "alert.triggered",
  "id": "uuid",
  "as_of": "2026-12-05T16:30:00+08:00",
  "trade_date": "2026-12-05",
  "rule_id": "longtou_shouyin",
  "rule_version": "1.0.0",
  "severity": "medium",
  "scope": "symbol",
  "symbol": "600000.SH",
  "message": "龙头首阴命中：连板 3 后首阴，放量 1.8x",
  "evidence": { "signal_id": "longtou_shouyin", "params": {}, "score": 0.72 },
  "disclaimer": "研究参考 · 不可执行 · 未回测"
}
```

字段口径：
- `severity`：`info` / `low` / `medium` / `high`（`alerts/base.py` `SEVERITIES`，有 `SEVERITY_RANK` 可排序）。
- `scope`：`symbol`（个股）或 `market`（市场级，此时 `symbol` 为 `MARKET`）。
- `rule_version`：规则版本随事件落库，用于审计「某天的预警是哪版规则算的」。

## report.generated（AI 报告/复盘）
```json
{
  "event": "report.generated",
  "id": "uuid",
  "as_of": "2026-12-05T16:40:00+08:00",
  "kind": "daily_review|stock_report|market_report",
  "refs": ["signal:longtou_shouyin", "stock:600000.SH"],
  "content_md": "...",
  "data_as_of": "2026-12-05"
}
```

## 规则
- 预警只在**收盘后批量**产出，不盘中轮询。
- 每个事件必须带 `as_of` / `trade_date`，可回放。
- 报告必须标注 `data_as_of` 与免责声明，不含投资建议式结论。
- 事件与 `GET /alerts` 的响应同源（同一 `alert` 表），字段名保持一一对应，
  避免「推出去的和查到的不是一套」。
