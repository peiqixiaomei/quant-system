# canonical 库组装与校验（数据平台 / B1 · T9）

> 契约：`contracts/db-schema.sql` v0.1（未改动）。
> 目标库：`C:/Users/qiaozhilaoge/orca/quant-data/quant.db`（SQLite WAL，不入 git）。
> 源库（只读）：`C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db`（T3 迁移结果）。
> 脚本：`data/canonical/assemble.py`、`data/canonical/verify.py`；测试：`tests/data/test_canonical.py`。

## 1. 库组成

| 表 | 来源 | 口径 | 写入规则 |
| --- | --- | --- | --- |
| `stock_daily` | canonical 库自身（T5 Baostock 前复权） | `adjustflag=2` 前复权，后台 `--resume` 持续回填 | **组装默认不碰**；仅 `--include-stock-daily` 时按主键 `INSERT OR IGNORE` 补缺，绝不覆盖 |
| `limit_up_pool` | T3 库 | 涨停/跌停/炸板池，`limit_type ∈ up/down/break` | 主键 `(code, trade_date)`，`INSERT OR IGNORE` |
| `fund_flow` | T3 库 | 主力净流入 | 主键 `(code, trade_date)`，`INSERT OR IGNORE` |
| `sector_daily` | T3 库 | 同花顺概念/行业板块日线 | 主键 `(sector_code, trade_date)`，`INSERT OR IGNORE` |
| `lhb_seat` | T3 库 | 龙虎榜席位（一股一日多席位） | 无主键，按 `(code, trade_date)` 整日整股 DELETE + INSERT |

**为什么日线不用 T3 库**：T3 库的 OHLC 复权基准与 Baostock 前复权不同，混用会产生假涨跌幅（见
`data/docs/reuse-inventory.md` §1.1）。owner 已决定日线以 Baostock 为准。

## 2. 组装命令

```bash
python -m data.canonical.assemble \
  --target C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
  --source C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db
```

可选参数：

| 参数 | 说明 |
| --- | --- |
| `--dry-run` | 只统计将写入/跳过的行数，不写目标库 |
| `--tables limit_up_pool,fund_flow,...` | 指定子集，默认四表（不含 `stock_daily`） |
| `--include-stock-daily` | 显式把 `stock_daily` 纳入（仅补缺，不覆盖） |
| `--chunk N` | 分块写入行数，默认 200000，每块独立事务以缩短写锁 |
| `--wait-seconds N` | 检测到并发写时最多等待秒数，默认 30；超时退出码 3 |
| `--force` | 并发写检测到也继续（不建议） |

**并发保护**：组装前检测目标库 `-wal` 是否 10s 内活跃、能否拿到 `BEGIN IMMEDIATE` 写锁。
检测到后台回填在写时先等待，仍忙则退出码 3，不强行写库。写入用 `busy_timeout=10s` + 分块事务，
与后台回填的短事务交错执行，不会互相写坏。

## 3. 校验命令

```bash
python -m data.canonical.verify \
  --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
  --source C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db
```

校验项（18 项）：

1. 每表存在且非空；`limit_up_pool` / `fund_flow` / `sector_daily` / `lhb_seat` 行数与源库一致
   （`lhb_seat` 允许按业务键合并后少于源）；
2. 主键重复 0；`lhb_seat` 无主键，改查整行重复 0；
3. `as_of` 覆盖率 100%（非空且非空串）；
4. 抽 3 个交易日（2024-01-02 / 2025-06-03 / 2026-12-04）跑 11 档涨跌分布，合计 = 当日 `pct_chg` 非空样本数。

`stock_daily` 不比 T3 行数（口径不同），只校验非空——它的完整性由 T5 回填自检负责。

## 4. 校验结果（2026-12-05，组装后实测）

```
db     = C:\Users\qiaozhilaoge\orca\quant-data\quant.db
source = C:\Users\qiaozhilaoge\orca\workspaces\quant-system\m1-t3-landing\data\quant.db
table                   rows         src     dup   as_of  min_date    max_date
stock_daily           263728     4248731       0  100.0%  2020-09-30  2026-12-04
limit_up_pool          94524       94524       0  100.0%  2023-05-17  2026-12-04
fund_flow            3727190     3727190       0  100.0%  2023-11-30  2026-12-04
sector_daily           98634       98634       0  100.0%  2026-05-12  2026-12-04
lhb_seat               16868       16868       0  100.0%  2026-11-02  2026-12-04

涨跌分布 2024-01-02：当日行数=179，有效样本=179，合计=179 ✓
涨跌分布 2025-06-03：当日行数=173，有效样本=173，合计=173 ✓
涨跌分布 2026-12-04：当日行数=171，有效样本=171，合计=171 ✓

检查项 18 个，失败 0 个
RESULT: PASS
```

> `stock_daily` 行数随后台 Baostock 回填持续增长（本次 238,742 → 263,728），`src` 列仅为 T3 参照值，不作判据。

**幂等**：同一命令二次执行，`limit_up_pool` / `fund_flow` / `sector_daily` 写入 0 行、全部跳过；
`lhb_seat` 按业务键整块替换（覆盖 1,552 个 `(code, trade_date)`），五表行数不变：

```
limit_up_pool            0     94524
fund_flow                0   3727190
sector_daily             0     98634
lhb_seat             16868         0   覆盖已有键 1552 个
```

**信号可用性**：组装后 `python -m signals.runner --signal longtou_shouyin --date 2026-12-04
--db <canonical>` **不再需要 `--aux-db`**（涨停池已在主库）；默认 `scope=sector` 因主库无行业映射
降级为 `market`，`--param scope=all` 时命中 2 只（000026.SZ / 000525.SZ）。ST 剔除仍无数据源，
`meta.st_source=none` 如实标注。

## 5. 更新时机

- **每次 Baostock 回填（T5）或 T3 迁移结果更新后**重跑组装 + 校验；
- 组装是幂等的，可随时重跑；后台回填进行中也可跑（分块事务 + 忙等），但建议回填告一段落后跑，
  以减少锁竞争；
- 组装**从不 DROP**，也不删除目标库已有行（`lhb_seat` 只替换源中出现的业务键）。

## 6. 已知缺口

- `stock_daily` 尚未覆盖全市场（后台回填进行中，当前 179 只，目标 5,327 只）；信号在未覆盖股票上
  会因无日线静默跳过（`skipped.no_daily`）。
- 主库无 ST 标记与个股→行业映射，`exclude_st` 与 `scope=sector` 依赖 `--aux-db`（旧库
  `st_stock_universe` / `st_sector_member`）。若要彻底去掉 `--aux-db`，需把这些表纳入契约（另立任务）。
