# 数据字典 v0.9（B1 维护，全仓消费）

> 约定：日期统一 `trade_date`（YYYY-MM-DD）；金额单位「元」；量单位「股/手」注明；缺失显示「—」不补 0；每表必须有 `as_of`（数据可得时点）用于防未来函数。

## 行情
### stock_daily（个股日线）
| 字段 | 类型 | 说明 | 备注 |
| --- | --- | --- | --- |
| code | TEXT | 股票代码（含市场后缀 sh/sz/bj） | 主键一部分 |
| trade_date | DATE | 交易日 | 主键一部分 |
| open/high/low/close | REAL | 前复权 OHLC | 复权口径版本化 |
| pre_close | REAL | 前收盘 | |
| volume | BIGINT | 成交量（股） | |
| amount | REAL | 成交额（元） | |
| pct_chg | REAL | 涨跌幅（%） | |
| turnover | REAL | 换手率（%） | |
| adj_factor | REAL | 复权因子 | |
| is_limit_up / is_limit_down | BOOL | 是否涨/跌停 | 按板别阈值 |
| is_st | BOOLEAN | 当日是否 ST/*ST | **v0.3 新增**：逐日历史标记，来源 Baostock 日线 `isST` 字段，无前视偏差 |
| as_of | TIMESTAMP | 数据可得时点 | 防未来函数 |

### sector_daily（板块日线）
字段：sector_code, sector_name, trade_date, pct_chg, amount, rank, up_count, down_count, as_of。

### fund_flow（资金流）
字段：code, trade_date, main_net_inflow, super_large, large, medium, small, as_of。

### lhb_seat（龙虎榜）
字段：code, trade_date, seat_name, buy_amount, sell_amount, side, as_of。

### limit_up_pool（涨停/连板）
字段：code, trade_date, limit_type, board_count(连板数), first_time, last_time, as_of。

### stock_meta（证券主数据 · v0.2 新增）
| 字段 | 类型 | 说明 | 备注 |
| --- | --- | --- | --- |
| code | TEXT | 股票代码（含市场后缀 sh/sz/bj） | 主键 |
| name | TEXT | 证券简称 | 用于 ST 复核 |
| is_st | BOOLEAN | 是否 ST/*ST | 见 G11：当前为**时点快照**，非历史序列 |
| board | TEXT | 板块（main/gem/star/bj） | 涨跌停阈值按板别 |
| as_of | TIMESTAMP | 数据可得时点 | 防未来函数 |

### stock_industry（行业映射 · v0.2 新增）
| 字段 | 类型 | 说明 | 备注 |
| --- | --- | --- | --- |
| code | TEXT | 股票代码 | 主键 |
| sector_code | TEXT | 行业代码（同花顺一级，如 ths-hy-881101） | 与 `sector_daily.sector_code` 同域 |
| sector_name | TEXT | 行业名称 | |
| as_of | TIMESTAMP | 数据可得时点 | 见 G12：当前为快照 |

用途：`signals` 的 `exclude_st`（读 `stock_meta.is_st`）与 `longtou_shouyin` 的 `scope=sector`（读 `stock_industry` 做同行业比较）。两表缺一即降级，见 `signals/auxdata.py`。

## 财务（Tushare/AkShare）
stock_fina：code, report_date, announce_date, roe, revenue_yoy, profit_yoy, as_of（用 announce_date 而非 report_date 防未来）。**必须按公告日可用。**

## 表间口径
- 涨跌分布 11 档合计 = 当日有效样本数。
- 复权因子口径统一（前复权），切换口径需升 version。
- 停牌日不参与涨跌幅统计。

## 调度（业务库 · v0.9 新增）
### batch_run（收盘后批量运行记录）

| 字段 | 类型 | 说明 | 备注 |
| --- | --- | --- | --- |
| run_id | TEXT | 运行 id | 主键；同一 (trade_date, kind) 重试时保持不变 |
| kind | TEXT | 步骤 | `signal` / `alert` / `report`，按此顺序串行 |
| trade_date | DATE | 目标交易日 | 与 `UNIQUE(trade_date, kind)` 组成幂等键 |
| status | TEXT | 当前状态 | `running` / `success` / `failed` / `skipped` |
| started_at | TIMESTAMP | 本次尝试开始时刻（UTC） | 重试时刷新 |
| finished_at | TIMESTAMP | 本次尝试结束时刻（UTC） | running 时为 NULL |
| error | TEXT | 最后一次失败原因 | 成功后清空；失败必须非空 |
| attempt | INTEGER | 尝试次数 | 首次 1，每次重试 +1 |
| forced | BOOLEAN | 本次是否 `--force` 强制重跑 | 已成功再跑必须留痕 |
| skip_count | INTEGER | 因已成功而安全跳过的累计次数 | 不改写 success 记录 |
| detail_json | TEXT | 步骤摘要（信号条数/预警条数/报告类型等） | 自由 JSON |
| updated_at | TIMESTAMP | 最后一次状态变更 | |

口径：同一交易日同一 `kind` 只有一行；`success` 且未 `--force` 时后续运行直接跳过，
不再写预警/报告，业务表行数不变。重试只重跑 `failed` 的步骤，前序 `success` 不动。
调度元数据落在业务库（`QUANT_BUSINESS_DB`，默认 `data/paper.db`），与 `paper_*` 同库。

## 数据源与更新
| 数据集 | 主源 | 校验源 | 频率 |
| --- | --- | --- | --- |
| 日线 | AkShare / Baostock | 东财 / 交易所 | 收盘后 |
| 财务 | Tushare / AkShare | 巨潮(cninfo) | 公告日 |
| 资金流/龙虎榜 | AkShare(东财) | 交易所 | 收盘后 |
| 板块 | AkShare | 东财 | 收盘后 |

## M1 已知缺口（v0.1 范围内不修，M2 前统一处理）

> 本节只记录事实与当前取值，**不改变 v0.1 的字段定义，也不升版本**。任何一项被修复时，按正常流程升 version。
> 逐条证据见 `data/docs/landing-report.md`（T3）、`data/docs/reuse-inventory.md`（T2）。

| # | 缺口 | 当前处理 | 影响 |
| --- | --- | --- | --- |
| G1 | 源库 `st_stock_daily.volume` 单位不统一：科创板=股，主板/创业板=手 | 迁移时非科创板 ×100，统一为「股」 | 已消除；新增数据须继续按板别归一 |
| G2 | 旧库无复权因子，且其 OHLC 是「以 2026 年年中为基准的复权序列」，与 Baostock 前复权基准不同 | `adj_factor` 留 NULL；历史价改由 Baostock 前复权（`adjustflag=2`）全量重采 | 旧库价格不得与新数据混用 |
| G3 | 旧库无流通股本 | `turnover` 迁移行为 NULL（北交所增量亦为 NULL，占当日 6.4%） | 换手率类信号暂不可用于迁移段 |
| G4 | 涨停池 `st_limit_stock` 自 2023-05-17 才有 | 2023-05-17 前 `is_limit_up/down` 仅按板别阈值 + 收盘=最高/最低派生 | 早期涨跌停标记精度约 0.8，且不含 ST 差异 |
| G5 | 旧库 `st_sector_daily` 无 `rank` / `up_count` / `down_count`，且 `amount` 语义不符 | 迁移时 `amount` 置 NULL，三个统计列置 NULL | 板块强度排序不可用于迁移段 |
| G6 | 旧库无北交所；Baostock 不支持北交所；东财 push2 接口在本机被网络策略拦截 | 北交所只能走 AkShare 快照（不复权）；`fund_flow` / `sector_daily` 增量补口暂不可用 | 单日 `stock_daily` 为混合口径（沪深 Baostock 前复权 + 北交所 AkShare 不复权），表内无 source 列可区分 |
| G7 | `fund_flow` 的 `super_large/large/medium/small` 四档免费源均拿不到（仅 `main_net_inflow` 有值） | 四档留 NULL | 资金流分档类因子不可用 |
| G8 | `stock_fina` 在本文档有定义，`db-schema.sql` 无该表 | 采集器可产出，落地器抛 `ContractTableMissing` 拒绝私建 | 财务数据 M1 不落地；M2 补表时一并升版本 |
| G9 | `lhb_seat` 无主键 | 按 (code, trade_date) 整日整股替换保证幂等 | 同一股票同日多席位无法去重到行级 |
| G10 | `is_limit_up/down`（收盘=理论涨跌停价）与 `limit_up_pool`（东财池）口径不同，后者不含 ST | 两套各自独立，不互相覆盖 | 2026-12-04 实测 `is_limit_down`=70 vs 池 57，差额 13 只中 8 只为 ST；两者不可混用 |
| G11 | ~~`stock_meta.is_st` 只有当前快照，无历史 ST 起止日期~~ **v0.3 已修复** | `stock_daily.is_st` 逐日标记（Baostock `isST`），信号优先读它；`stock_meta.is_st` 降级为「最新状态」辅助字段 | 回测不再有 ST 前视偏差 |
| G12 | `stock_industry` 只有当前快照（旧库 `st_sector_member` ⋈ `st_sector_daily(kind='hy')`，5025/5327 只有映射，覆盖 94.3%） | 按快照落地，缺失的 302 只无行业 → `scope=sector` 对这些票跳过 | 行业变更极少，前视风险低；但退市/改名股票的映射可能失真 |

| G13 | ~~`paper_order` 只有一列 `trade_date`，成交后原地改写，委托日丢失~~ **v0.8 已修复日期部分** | `order_date` 保存决策日、`fill_date` 保存成交日；旧库由 `paper.migrations.migrate_order_dates` 迁移。`price`/`qty` 仍按 pending=委托值、filled=成交值使用 | 日期可回答「委托日到成交日隔几天」；委托价/成交量与费用仍未单独保留（需 `fill_price/fill_qty/fee`，另案） |
| G14 | 新股序列**首端** `adj_factor` 为 NULL：全库 **5,327 只中 55 只、共 78 行**（逐只名单见本节末尾「G14 名单」）。源端（Baostock）上市首日/次日不给复权因子，回填逐字复制不会补。另有 302132.SZ（中航成飞）1,046 行 `adj_factor` 全 NULL（2020-09-30 ~ 2025-02-14），系与 300114.SZ（中航电测）完全重复的未复权基准序列（成交量逐日相等、`300114.close / 302132.close == 300114.adj_factor`），属**独立的重复数据缺陷，不计入本口径**，302132 自 2025-02-17 起才有 `adj_factor` | **接受为已知残差，不做派生侧兜底**（2026-12-06 owner 定案）。巡检 `adj_missing` 保持 WARN 可见；派生侧不臆造 1.0 或次行值。**302132.SZ 段按方案③ 下游映射去重处置**（见下） | 仅这 78 行的前复权价算不出，且 55 只的 NULL 行均为 `rn=1` 起的连续首端块（最大 `rn=4`），无中段缺失，不破坏后续链：`pre_close_chain.broken_rows=0`、`adj_switch_unclear_rows=0`；全库 `adj_factor IS NULL` 的 1,124 行 pct_chg 与 close/pre_close 复算差全部 ≤0.01pp（0 行不吻合）。若将来要消，须先改本口径（属契约变更，升版本） |

**G14 名单**（55 只 / 78 行，格式 `code 首行日期 缺失行数`；均为序列首端连续块）：

```
001239.SZ 2023-12-12 1   001326.SZ 2023-11-09 1   001376.SZ 2023-11-03 2
301116.SZ 2022-01-18 1   301117.SZ 2022-01-17 2   301122.SZ 2022-01-26 1
301127.SZ 2021-12-30 1   301158.SZ 2022-01-17 2   301159.SZ 2022-01-07 2
301172.SZ 2023-07-26 2   301190.SZ 2021-12-24 1   301210.SZ 2023-06-30 1
301216.SZ 2022-03-29 1   301251.SZ 2023-09-06 1   301258.SZ 2022-03-29 1
301263.SZ 2022-03-29 1   301291.SZ 2023-06-30 1   301362.SZ 2023-08-04 1
301418.SZ 2023-08-21 1   301489.SZ 2023-10-24 1   301491.SZ 2025-08-06 4
301511.SZ 2023-08-17 1   301519.SZ 2023-07-27 1   301548.SZ 2023-09-20 1
301550.SZ 2023-09-15 1   301555.SZ 2023-10-31 1   301567.SZ 2024-01-16 2
301568.SZ 2023-11-28 1   301587.SZ 2024-04-08 2   603230.SH 2021-12-24 1
603273.SH 2023-10-23 2   603406.SH 2025-08-08 2   688048.SH 2022-04-01 1
688062.SH 2022-01-18 1   688167.SH 2021-12-24 1   688176.SH 2022-01-07 4
688193.SH 2022-03-30 3   688220.SH 2022-01-14 3   688223.SH 2022-01-26 1
688225.SH 2022-02-09 1   688227.SH 2021-12-30 1   688232.SH 2021-11-17 1
688234.SH 2022-01-12 1   688236.SH 2021-12-30 1   688259.SH 2022-01-12 1
688331.SH 2022-03-31 2   688485.SH 2023-01-18 1   688573.SH 2023-08-17 1
688582.SH 2023-06-30 1   688612.SH 2023-07-26 2   688651.SH 2023-07-26 2
688709.SH 2024-02-07 1   688716.SH 2023-09-20 1   688720.SH 2023-12-06 2
688808.SH 2026-04-24 1
```

> 例外：302132.SZ 的 1,046 行（2020-09-30 ~ 2025-02-14）不在上表，属重复序列缺陷，另案跟踪。

**302132.SZ 处置（方案③：下游按 symbol 映射去重，2026-12-06 owner 定案）**

- 事实：302132.SZ（中航成飞）与 300114.SZ（中航电测）是同一家公司的**换代码**，
  不是两只独立证券。Baostock `query_stock_basic`：300114 `outDate=2025-02-17`、
  `status=0`；302132 `outDate` 空、`status=1`。
- **映射方向**：`300114.SZ → 302132.SZ`，**切换日 `2025-02-17`**（302132 首个有
  `adj_factor` 的交易日）。映射表唯一来源：`data/security_map.py`
  的 `SECURITY_CODE_CHANGES`。
- **行口径**（下游，不改库）：`302132.SZ` 只保留 `trade_date >= 2025-02-17` 的行
  （之前的 1,046 行是 300114 的未复权镜像，丢弃）；`300114.SZ` 只保留
  `trade_date < 2025-02-17` 的行（之后本无行）；其余代码全部保留。映射后 302132.SZ
  是一条从 2020-09-30 起的连续序列：历史来自 300114，2025-02-17 起来自 302132。
- **拼接复权对齐**：两段复权基准不同（旧段末 `adj_factor=1.0` 即原始价，新段首
  `adj_factor=0.986265` 即 qfq 价），只改 code 会在切换日造出 `-7.07%` 的虚假跳空
  （真实 `pct_chg=-5.78%`）。故旧段按 `k = 0.986265` 重标：`open/high/low/close/
  pre_close` 与 `adj_factor` 同乘 k，`volume/amount/turnover/pct_chg` 不动。重标后
  qfq 序列连续（拼接点收益与 `pct_chg` 一致）、`adj_factor` 单调不减，
  `engine.data.DataStore.validate_adj_factor` 可通过。
- **`adj_missing` 维持 1,124**：其中 1,046 行是换代码继承的真实未复权数据
  （`300114.close / 302132.close == 300114.adj_factor`，逐日 volume/amount 相等），
  不是回填缺失；其余 78 行是 G14 新股首端缺失。巡检口径不变（item 75/83 范围）。
- **不升契约版本**：不改 schema、不删行、不改 `adj_factor`，`openapi.yaml` 保持
  `0.9.0`。接入口（读取层）：`research/data.py`（`MarketData` 载入）、`engine/data.py`
  （`DataStore.from_rows`）、`alerts/context.py`（`Dataset`）、`signals/view.py`
  （`MarketView`）、`research/pool_study.py`（`load_returns`，供 `pool_h1` /
  `pool_report`）、`backend/app/db.py`（`daily_page` / `latest_closes` /
  `pct_chg_values`，即 `/market/daily`、`/market/breadth` 与持仓估值）、
  `signals/auxdata.py`（历史 ST 按 canonical 裸码入库）。映射表、行过滤与重标
  系数唯一来源均为 `data/security_map.py`。该模块**不依赖 numpy/pandas**
  （向量化函数返回纯 Python list），`backend/app/db.py` 直接 import 它，故后端
  按 `backend/requirements.txt` 部署即可，无需额外装 numpy。

## 版本变更

### v0.9（2026-12-06）
- 新增 `batch_run` 表（收盘后批量调度：signal → alert → report），
  幂等键 `(trade_date, kind)`；`attempt` 记录重试次数，`forced` 记录强制重跑，
  `skip_count` 记录安全跳过次数。表落在业务库，DDL 见 `contracts/db-schema.sql`。
- 不改变既有行情/业务表字段与口径，向后兼容。

### v0.8（2026-12-06）
- 并入 v0.5 的 `paper_order` 日期拆分：`order_date DATE`（决策日，永不改写）+
  `fill_date DATE`（成交日；pending/rejected 为 NULL），移除 `trade_date` 一列两义。
- 旧库迁移规则（`paper.migrations.migrate_order_dates`，`paper.store.connect()`
  自动执行且幂等）：filled 行 `fill_date` = 原 `trade_date`，`order_date` 取
  `created_at` 的日期且不得晚于 `fill_date`，否则 NULL；pending/rejected 行
  `order_date` = 原 `trade_date`，`fill_date` = NULL。推不出真实信号日时置 NULL，
  不臆造。
- `price` / `qty` 仍沿用 pending=委托值、filled=成交值；费用不落库，按
  `engine.matcher.FeeModel` 从成交额重算。
- 修复 G13 的日期缺口；委托价/成交量/费用的独立留存仍待另案。

### v0.4（2026-12-05）
- `openapi.yaml` 从占位补成可校验 schema：`Health` / `DailyRow` / `Breadth` / `Signal` /
  `SignalRunRequest` / `SignalRunResponse` / `Alert` / `AlertList` / `BacktestRun` /
  `PaperAccountDetail` 等，逐字段对齐 `backend/app/` 实际返回。
- `Signal` schema 补齐 `version` / `params`（`GET /signals` 实际返回），并**明确不声明**
  `inputs` / `as_of_rule` / `output` / `sample_gate`——列表接口不返回，声明了就是契约骗人。
- `Breadth` 补齐 `up_count` / `down_count` / `flat_count` / `null_count`（真实涨跌家数）。
- `Alert` 补齐 `alert` 表结构；`severity` 取值域为 `info|low|medium|high`。
- `events.md` 升 v0.2：`alert.triggered.severity` 由 `info|warning|critical` 更正为
  `info|low|medium|high`（v0.1 的取值域从未被任何实现产出）。
- 新增缺口 G13（`paper_order` 一列两义）。
- 无 DDL 改动，向后兼容。

### v0.3（2026-12-05）
- `stock_daily` 新增 `is_st BOOLEAN` 列：逐日历史 ST 标记，来源 Baostock 日线响应的 `isST` 字段。
- 修复 G11：ST 不再只有当前快照，回测可用历史逐日状态，无前视偏差。
- `stock_meta.is_st` 保留，语义收窄为「最新状态」，供列表展示，不用于历史判定。
- 修复 G3：Baostock 回填的 `turnover` 与 `adj_factor` 均已填充（此前旧库迁移段为 NULL）。
- 向后兼容：新增列可空，v0.2 消费方不受影响。

### v0.2（2026-12-05）
- 新增 `stock_meta`（含 `is_st`）与 `stock_industry` 两表，修复 v0.1 下 `exclude_st` 与 `scope=sector` 双双失效的问题。
- 新增缺口 G11（ST 无历史）、G12（行业快照覆盖 94.3%）。
- 其余字段与口径不变，向后兼容：v0.1 的消费方无需改动，只是多了两张可选的表。
