# canonical 库组装与校验（数据平台 / B1 · T9/T11）

> 契约：`contracts/db-schema.sql` v0.2（T11 起含 `stock_meta` / `stock_industry`）。
> 目标库：`C:/Users/qiaozhilaoge/orca/quant-data/quant.db`（SQLite WAL，不入 git）。
> 源库（只读）：`C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db`（T3 迁移结果，四表）。
> 主数据源（只读）：`D:/codefile/Codex/ai-hub/backend/data/app-market.db`（旧库，ST/行业）。
> 脚本：`data/canonical/assemble.py`、`data/canonical/verify.py`；测试：`tests/data/test_canonical.py`。

## 1. 库组成

| 表 | 来源 | 口径 | 写入规则 |
| --- | --- | --- | --- |
| `stock_daily` | canonical 库自身（T5 Baostock 前复权） | `adjustflag=2` 前复权，后台 `--resume` 持续回填 | **组装默认不碰**；仅 `--include-stock-daily` 时按主键 `INSERT OR IGNORE` 补缺，绝不覆盖 |
| `limit_up_pool` | T3 库 | 涨停/跌停/炸板池，`limit_type ∈ up/down/break` | 主键 `(code, trade_date)`，`INSERT OR IGNORE` |
| `fund_flow` | T3 库 | 主力净流入 | 主键 `(code, trade_date)`，`INSERT OR IGNORE` |
| `sector_daily` | T3 库 | 同花顺概念/行业板块日线 | 主键 `(sector_code, trade_date)`，`INSERT OR IGNORE` |
| `lhb_seat` | T3 库 | 龙虎榜席位（一股一日多席位） | 无主键，按 `(code, trade_date)` 整日整股 DELETE + INSERT |
| `stock_meta` | 旧库 `st_stock_universe` | 证券主数据快照，`is_st` 归一为 0/1 | 裸码按 `market` 补后缀（sh→`.SH`/sz→`.SZ`/bj→`.BJ`），主键 `code`，`INSERT OR IGNORE`，`as_of`=落地时刻 |
| `stock_industry` | 旧库 `st_sector_member` ⋈ `st_sector_daily(kind='hy')` | 同花顺**一级行业**归属，一股一行业 | 同上主键 `code`；行业名取 `st_sector_daily.name`，`INSERT OR IGNORE` |

### 1.1 主数据覆盖（2026-12-05 实测）

| 表 | 行数 | 覆盖 | 说明 |
| --- | --- | --- | --- |
| `stock_meta` | 5,327 | 5,327/5,327 | 其中 `is_st=1` 240 只（4.5%） |
| `stock_industry` | 5,025 | 5,025/5,327 = 94.3% | 一级行业 90 个；缺 302 只（新股/退市/改名） |

**后缀推导规则**（已抽样 20 只与 canonical 库现有 code 比对，全部命中）：

| 裸码 | symbol | market | canonical | 在 `stock_meta` |
| --- | --- | --- | --- | --- |
| 600000 | sh600000 | sh | 600000.SH | 是 |
| 600519 | sh600519 | sh | 600519.SH | 是 |
| 688981 | sh688981 | sh | 688981.SH | 是 |
| 000001 | sz000001 | sz | 000001.SZ | 是 |
| 002415 | sz002415 | sz | 002415.SZ | 是 |
| 300750 | sz300750 | sz | 300750.SZ | 是 |
| 301236 | sz301236 | sz | 301236.SZ | 是 |

（抽样覆盖沪主板/科创/深主板/创业板；`market` 为空时按 `symbol` 前缀、再按代码首位兜底。全部 5,327 只映射后与 canonical `stock_daily` 的 549 只现有 code 交集为 549，无格式冲突。）

**行业外键**：`stock_industry.sector_code` 全部 90 个都能在 `sector_daily.sector_code`（`ths-hy-*` 90 个）中找到，孤儿 0。

**为什么日线不用 T3 库**：T3 库的 OHLC 复权基准与 Baostock 前复权不同，混用会产生假涨跌幅（见
`data/docs/reuse-inventory.md` §1.1）。owner 已决定日线以 Baostock 为准。

## 2. 组装命令

```bash
# 四表（T3 库）
python -m data.canonical.assemble \
  --target C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
  --source C:/Users/qiaozhilaoge/orca/workspaces/quant-system/m1-t3-landing/data/quant.db

# 主数据两表（旧库 app-market.db，只读）
python -m data.canonical.assemble \
  --target C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
  --source D:/codefile/Codex/ai-hub/backend/data/app-market.db \
  --tables stock_meta,stock_industry
```

两批可分开跑（源库不同）；若四表与主数据同跑，用 `--master-source` 指定主数据源。

可选参数：

| 参数 | 说明 |
| --- | --- |
| `--dry-run` | 只统计将写入/跳过的行数，不写目标库 |
| `--tables limit_up_pool,fund_flow,...` | 指定子集，默认四表（不含 `stock_daily`）；可含 `stock_meta,stock_industry` |
| `--master-source PATH` | `stock_meta`/`stock_industry` 的主数据源（只读）；省略时用 `--source` |
| `--as-of TS` | 主数据 `as_of`，默认当前时刻；仅测试/复现用 |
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

校验项（26 项）：

1. 每表存在且非空；`limit_up_pool` / `fund_flow` / `sector_daily` / `lhb_seat` 行数与源库一致
   （`lhb_seat` 允许按业务键合并后少于源）；
2. 主键重复 0；`lhb_seat` 无主键，改查整行重复 0；
3. `as_of` 覆盖率 100%（非空且非空串）；
4. 抽 3 个交易日（2024-01-02 / 2025-06-03 / 2026-12-04）跑 11 档涨跌分布，合计 = 当日 `pct_chg` 非空样本数；
5. **主数据两表（v0.2）**：行数 > 0、主键 `code` 重复 0、`as_of` 覆盖率 100%；
   `stock_meta.is_st` 只允许 0/1 并打印分布；`stock_industry.sector_code` 必须能在
   `sector_daily.sector_code` 找到，打印孤儿数（>0 即失败）。

`stock_daily` 不比 T3 行数（口径不同），只校验非空——它的完整性由 T5 回填自检负责。

## 4. 校验结果（2026-12-05，T11 主数据落地后实测）

```
db     = C:\Users\qiaozhilaoge\orca\quant-data\quant.db
source = C:\Users\qiaozhilaoge\orca\workspaces\quant-system\m1-t3-landing\data\quant.db
table                   rows         src     dup   as_of  min_date    max_date
stock_daily           780240     4248731       0  100.0%  2020-09-30  2026-12-04
limit_up_pool          94524       94524       0  100.0%  2023-05-17  2026-12-04
fund_flow            3727190     3727190       0  100.0%  2023-11-30  2026-12-04
sector_daily           98634       98634       0  100.0%  2026-05-12  2026-12-04
lhb_seat               16868       16868       0  100.0%  2026-11-02  2026-12-04
stock_meta              5327           -       0  100.0%  None        None
stock_industry          5025           -       0  100.0%  None        None

is_st 分布：{'0': 5087, '1': 240}
行业孤儿（sector_code 不在 sector_daily）：0

涨跌分布 2024-01-02：当日行数=545，有效样本=545，合计=545 ✓
涨跌分布 2025-06-03：当日行数=543，有效样本=543，合计=543 ✓
涨跌分布 2026-12-04：当日行数=560，有效样本=560，合计=560 ✓

检查项 26 个，失败 0 个
RESULT: PASS
```

> `stock_daily` 行数随后台 Baostock 回填持续增长（本次 780,240），`src` 列仅为 T3 参照值，不作判据。
> 主数据两表不参与行数对源（来源是旧库而非 T3）。

**幂等**：主数据命令二次执行，两表 `written=0`、全部 `skipped`：

```
stock_meta               0      5327
stock_industry           0      5025
TOTAL                    0     10352
```

**信号效果（T11 关键验收）**：同一日期 `longtou_shouyin` 补主数据前后对比：

| 指标 | 补之前 | 补之后 |
| --- | --- | --- |
| `meta.scope` | `market`（`degraded=true`） | `sector`（`degraded=false`） |
| `meta.st_source` | `none`（exclude_st 未生效） | `stock_meta` |
| `meta.industry_source` | `none` | `stock_industry` |
| 命中数（count） | 0 | **3**（000026.SZ / 000766.SZ / 000525.SZ） |
| `skipped.st` | 0（无数据） | 0（当日候选无 ST） |

即 `exclude_st=true` 与 `scope=sector` 均真正生效，不再降级。

## 5. 更新时机

- **每次 Baostock 回填（T5）或 T3 迁移结果更新后**重跑组装 + 校验；
- 组装是幂等的，可随时重跑；后台回填进行中也可跑（分块事务 + 忙等），但建议回填告一段落后跑，
  以减少锁竞争；
- 组装**从不 DROP**，也不删除目标库已有行（`lhb_seat` 只替换源中出现的业务键）。

## 6. 已知缺口（对应契约 v0.2 的 G11 / G12）

- **G11 — `stock_meta.is_st` 只有当前快照**：旧库 `st_stock_universe` 只保留最新状态，
  没有历史 ST 起止日期。按快照落地后，**回测存在前视风险**：用今日 ST 标记判定历史某日是否 ST，
  会把「后来才 ST」的股票从历史信号里剔掉。回测必须显式声明该假设，或 `exclude_st=false` 并说明。
- **G12 — `stock_industry` 只有当前快照、覆盖 94.3%**：5,025/5,327 只有一级行业映射，缺 302 只
  （多为新股/退市/改名）。缺映射的股票在 `scope=sector` 下被跳过（不参与同行业比较）；
  行业变更极少，前视风险低，但退市/改名股票的归属可能失真。
- `stock_daily` 尚未覆盖全市场（后台回填进行中）；信号在未覆盖股票上会因无日线静默跳过
  （`skipped.no_daily`）。
- 两表落地后 `longtou_shouyin` **不再需要 `--aux-db`**；`--aux-db` 仍保留为兜底（主库缺表时使用）。
