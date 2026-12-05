# T6 验收证据

数据快照：canonical 库 2026-12-05 的只读备份（147 只股票，2021-01-04 ~ 2026-12-04
区间内 207,401 行）。数据版本 sha256 见各 JSON 的 `data_version` 字段。

> 当前库只有约 120–150 只股票（M1 子集 + 后台回填中），**结论不具备统计意义**，
> 本目录只证明撮合内核可复现、无未来函数、指标可算。

## 1. 确定性假信号完整回测（`demo_rotation`：20 日动量，每 20 日轮换持有 5 只等权）

命令：

```bash
python -m engine.runner --signal demo_rotation \
    --start 2021-01-04 --end 2026-12-04 --db <snapshot.db>
```

输出（`single_a.json` / `single_b.json`，两次逐字节相同）：

| 项 | 值 |
| --- | --- |
| 起止日期 | 2021-01-04 ~ 2026-12-04（1435 个交易日） |
| 交易笔数 | 705（含 11 笔拒单，成交 694 笔） |
| 年化收益 | -23.21% |
| 夏普 | -0.502 |
| 最大回撤 | 90.01% |
| 胜率 | 42.86% |
| 盈亏比 | 0.997 |
| 总换手 | 127.73 |
| fingerprint | `a57ddac7855aa96fb0acd19166207579962987a7d8b773675e4e9b79d08bcb85` |

负收益是数据子集的真实结果（同期全市场等权基准也接近 0 附近，动量因子在该子集
上失效），**不是撮合 bug**：已用「买入持有单只股票」对照验证，引擎收益与价格收益
差值即费用与整手残差。

## 2. 防未来函数测试

`tests/engine/test_lookahead.py`（9 条，全部通过）：

| 测试名 | 断言 |
| --- | --- |
| `test_store_rejects_as_of_after_trade_date` | `as_of` 晚于 `trade_date` → `FutureDataError` |
| `test_access_rejects_future_bar` | 读 `as_of` 之后的 bar → `FutureDataError` |
| `test_open_view_hides_close_and_limit_flags` | 开盘视图 `close/high/low` 为 `None`，涨跌停标记恒 `False` |
| `test_fill_price_uses_open_even_if_close_differs` | 收盘暴涨日成交价仍是开盘价 |
| `test_peeking_signal_is_blocked_by_access` | 偷看 T+1 开盘价的信号在 `generate` 内即被拒绝 |
| `test_validate_signal_rejects_future_trade_date` | 信号 `trade_date` 晚于决策日 → `FutureDataError` |
| `test_static_source_rejects_future_rows` | 静态信号表含未来行 → 拒绝 |
| `test_engine_runs_peeking_signal_and_it_fails_loudly` | 偷看信号跑完整回测必须抛错，不静默出结果 |
| `test_future_data_perturbation_does_not_change_past_equity` | 把 cut 日之后价格全部翻倍，cut 日之前净值逐位相同 |

## 3. 可复现性

同一数据快照、同一参数跑两次，输出文件 sha256 完全相同：

```
single_a.json  18b91dddff4095e1f52ee838bf7cb699d393ff2082fa337cc2dc109c805794b0
single_b.json  18b91dddff4095e1f52ee838bf7cb699d393ff2082fa337cc2dc109c805794b0
wf_a.json      91f54cf09f105eb5c2f6162b54395dd6106aa90113dc3ce26d9f4bf6647daa08
wf_b.json      91f54cf09f105eb5c2f6162b54395dd6106aa90113dc3ce26d9f4bf6647daa08
```

注意：直接指向 canonical 库连跑两次会因后台回填并发写入而不同（行数增长）。
所以证据用快照库；`data_version.sha256` 记录的是载入内存后的内容指纹，
换数据会变，可据此判断两次跑的是否同一份数据。

## 4. walkforward（train 250 / test 60 / step 60，参数网格 lookback ∈ {10,20,40}）

19 个窗口，样本外 1140 个交易日：

| 项 | 值 |
| --- | --- |
| 年化 | -29.37% |
| 夏普 | -0.748 |
| 最大回撤 | 80.93% |
| 胜率 | 37.83% |
| 盈亏比 | 0.947 |
| 样本外成交 | 267 笔 |

## 5. 测试

```bash
python -m pytest tests/engine -q
# 69 passed
```
