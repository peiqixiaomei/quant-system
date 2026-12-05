# 事件 Schema v0.1（收盘后批量）

## alert.triggered（预警命中）
```json
{
  "event": "alert.triggered",
  "id": "uuid",
  "as_of": "2026-12-05T16:30:00+08:00",
  "trade_date": "2026-12-05",
  "rule_id": "longtou_shouyin",
  "severity": "info|warning|critical",
  "symbol": "600000.SH",
  "message": "龙头首阴命中：连板 3 后首阴，放量 1.8x",
  "evidence": { "signal_id": "longtou_shouyin", "params": {...}, "score": 0.72 },
  "disclaimer": "研究参考 · 不可执行 · 未回测"
}
```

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
- 每个事件必须带 as_of/trade_date，可回放。
- 报告必须标注 data_as_of 与免责声明，不含投资建议式结论。
