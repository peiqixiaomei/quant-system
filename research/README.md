# research/ 因子研究框架

## 这份报告怎么读

`docs/factor-report-*.md` 是**某一时点的产物**，不是长期基线。

- 报告里所有数字都锚定在一个 immutable 快照上（sha256 见报告第 6 节），快照文件是临时的，会被清理。
  sha 只对导出的单文件快照有意义：它哈希的是主库文件字节，对仍在写入的 WAL 库不覆盖 `-wal` 内容。
- 复现报告必须**重新导出快照**，不能指望旧快照文件还在。
- 跨快照比较请当作两个独立实验，不要混着看：不同时点的股票池不同（回填仍在推进），IC 不可直接对比。

## 当前报告的结论状态

**没有任何因子被标记为「已验证」。** 摘要表里的「有效 / 待定 / 无效」只表示「在这段 test 窗口上是否通过预设的四道门槛」，不表示因子在真实市场有效。原因见报告第 5 节：样本只覆盖深市主板、股票池取自当前在市名单（幸存者偏差）、`is_st` 覆盖不全。

全量回填完成后必须用同一代码重跑。

## 运行

```bash
python -m research.export --src ~/orca/quant-data/quant.db --dst /tmp/snapshot-20261206.db
python -m research.run --snapshot /tmp/snapshot-20261206.db
```

`--snapshot` 必填，指向已导出、不再写入的单文件快照；不要直接对活库跑。

产物：`docs/factor-report-<日期>.md` + `.json`。

## 防未来函数

`research/data.py` 的 `MarketData` 按 `as_of` 切片，请求晚于 `as_of` 的日期直接抛 `LookaheadError`，不静默过滤。这一条是框架的硬约束，不要为了跑通数据而放宽它。
