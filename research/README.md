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

## 报告留档

- `factor-report-20261205.md`（579 只合格池）：首轮，深市主板样本。
- `factor-report-20261205-partial928.md`（923 只合格池）：ABTURN 单调性从 0.70
  掉到 0.30 的第一个证据点，证明小样本上的「有效」是假象。

partial 类快照在报告定稿、json 提交后即可清理；全量快照必须留到下一次全量导出为止，
它是「首个完整样本」的唯一可验证锚，放在 `~/orca/quant-data/snapshots/`，命名为
`quant-<日期>-<只数>-<sha 前 8 位>.db`（只数用来一眼分辨是不是全量）。

## 运行

```bash
python -m research.export --src ~/orca/quant-data/quant.db --dst /tmp/snapshot-20261206.db
python -m research.run --snapshot /tmp/snapshot-20261206.db
```

`--snapshot` 必填，指向已导出、不再写入的单文件快照；不要直接对活库跑。

产物：`docs/factor-report-<日期>.md` + `.json`。

## 全量重跑与并排对比

回填完成后，一条命令从活库导出新快照、跑出报告，并把新结果与上一份报告并排打出来：

```bash
python -m research.rerun \
  --src ~/orca/quant-data/quant.db \
  --baseline research/docs/factor-report-20261205-partial928.json
```

并排表每个因子一行：基线/新的 IC、ICIR、单调性、多空毛收益，以及「符号是否一致」「单调性是否仍 ≥ 0.4」。

这张表只回答「样本扩充后结论是否稳定」，不回答「因子是否有效」：两个快照的股票池不同，IC 不可直接做统计比较。符号翻转或单调性跌破门槛，应如实记为不稳健，不要回头调窗口或分组把它救回来。

`--baseline` 可以是任意一份历史 json 报告；`--snapshot` 与 `--out` 可显式指定，默认写到临时目录与 `docs/factor-report-<日期>-full.md`。

## 防未来函数

`research/data.py` 的 `MarketData` 按 `as_of` 切片，请求晚于 `as_of` 的日期直接抛 `LookaheadError`，不静默过滤。这一条是框架的硬约束，不要为了跑通数据而放宽它。
