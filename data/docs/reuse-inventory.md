# 原项目数据资产盘点（ai-hub → quant-system）

> 盘点对象：`D:\codefile\Codex\ai-hub\backend\data\app-market.db`（只读，2026-12-05 统计）。
> 结论口径：**可直接复用** = 列语义与新契约一致、字段完整、无需改写即可迁移；**需转换** = 有数据但需改代码格式/字段名/口径；**需重采** = 字段缺失或口径不符，必须重新采集。
> 新契约以 `contracts/data-dictionary.md` + `contracts/db-schema.sql`（v0.1 冻结）为准。

## 0. 总览

| 项 | 值 |
| --- | --- |
| 数据库 | SQLite，单文件 `app-market.db` |
| 表数量 | 30 张（`schema_migrations` / `sqlite_stat1` 为框架表） |
| 最大表 | `st_stock_daily` 424.9 万行 |
| 代码格式 | 旧库 `code`=6 位数字，`symbol`=`sz000001`；新契约 `code`=`000001.SZ` |
| 时点字段 | 旧库仅 `created_at`（入库时刻），**无 as_of**；新契约每表必须 `as_of` |
| 复权口径 | 旧库 `st_stock_daily` 为**复权价**，但基准与 Baostock 前复权不同（见 §1.1 实测），不可直接混用 |

**关键缺口（影响全部六张目标表）**

1. 全部旧表无 `as_of`，迁移时必须补写（可用旧 `created_at` 折算，但那是入库时刻而非数据可得时点，只适合历史回填）。
2. 代码格式需统一转换：`000001` + `symbol=sz000001` → `000001.SZ`。
3. 旧库无涨跌停布尔标记、无复权因子、无换手率（日线表），这些新契约列无法从旧数据推出。

## 1. 六张目标表逐一对照

### 1.1 `st_stock_daily`（个股日线）

| 项 | 值 |
| --- | --- |
| 行数 | 4,248,731 |
| 日期范围 | 2020-09-30 ~ 2026-12-04，1,496 个交易日（**名义范围，非连续**） |
| 股票数 | 5,327 |
| 实际全市场覆盖 | **2023-07-06 起**；此前 2020-09 ~ 2023-06 只覆盖 2~141 只（观察池子集），日均仅几十~几千行 |
| 全市场日均行数 | 约 5,200（2023-07 起） |
| 覆盖密度 | 2020: 61 日（2~10 只）/ 2021: 243（23~65 只）/ 2022: 242（74~86 只）/ 2023: 242（92~5,046 只）/ 2024: 242 / 2025: 243 / 2026: 223 |

| 旧列 | 新契约列 | 结论 |
| --- | --- | --- |
| `code`(6 位) + `symbol`(sz000001) | `code`(000001.SZ) | 需转换（拼接后缀） |
| `trade_date` | `trade_date` | 可直接复用 |
| `open/high/low/close` | 同名 | **需转换**：旧库为**复权价但基准与 Baostock 前复权不同**，不可直接混用（实测见下） |
| `volume` | `volume` | **需转换（单位）**：旧库是「手」，新契约要求「股」，需 ×100 |
| `amount` | `amount` | 可直接复用（元），但 81,600 行为 NULL |
| — | `pre_close` | **缺**，需重采或由前一日 close 推算 |
| — | `pct_chg` | **缺**，可推算但非源值 |
| — | `turnover` | **缺** |
| — | `adj_factor` | **缺** |
| — | `is_limit_up/is_limit_down` | **缺**，可按板别阈值推算 |
| — | `as_of` | **缺**，迁移时补写 |

**复权口径实测（600000 浦发银行，2023-07-06 ~ 2026-12-04，819 个可比交易日）**

| 日期 | 旧库 close | Baostock 不复权(adjustflag=3) | 旧库/不复权 | Baostock 前复权(adjustflag=2) |
| --- | ---: | ---: | ---: | ---: |
| 2023-07-20 | 5.949 | 7.42 | 0.8018 | — |
| 2024-01-02 | 5.449 | 6.60 | 0.8256 | 5.9002 |
| 2025-01-02 | 9.30 | 10.13 | 0.9181 | — |
| 2026-07-01 | 8.23 | 8.65 | 0.9514 | — |
| 2026-08-03 | 9.63 | 9.63 | 1.0000 | — |
| 2026-12-04 | 10.41 | 10.41 | 1.0000 | 10.41 |

- 旧库**不是不复权价**：2024-01-02 旧库 5.449 ≠ Baostock 不复权 6.6000，也 ≠ 前复权 5.9002。
- 旧库是**另一种复权序列**：`旧库/不复权` 比值从 0.80 单调变到 1.00，锚点（比值首次恒为 1）约在 2026-07-16（600000）／2026-09-24（000001，比值 0.7595→1.0）。即旧库以 2026 年年中为基准向后复权，而 Baostock 前复权以**最新日**为基准。
- 结论：两套复权基准不同，**不可直接混用**；价格列必须重采（Baostock adjustflag=2），旧库价格只能作同序列内部比较。

**结论：需重采**。OHLC 复权基准与新契约（Baostock 前复权）不一致，且缺 6 个契约列。旧库仅可作为「旧复权序列」的内部交叉校验源，或作为 2020-2026 历史量的兜底（使用时须整体换算到新基准）。

### 1.2 `st_limit_stock`（涨停/炸板/跌停池）

| 项 | 值 |
| --- | --- |
| 行数 | 94,597 |
| 日期范围 | 2023-05-17 ~ 2026-12-04，833 个交易日 |
| 日均行数 | 113.6 |
| 分类 | `kind` ∈ {zt: 37,766, zb: 41,054, dt: 15,777}（2026-12-04 当日 zt 37 / zb 27 / dt 57） |

| 旧列 | 新契约列 | 结论 |
| --- | --- | --- |
| `code` | `code` | 需转换（补后缀） |
| `trade_date` | `trade_date` | 可直接复用 |
| `kind`(zt/zb/dt) | `limit_type` | 需转换（改名，值域一致） |
| `streak` / `stat_days` / `stat_count` | `board_count` | 需转换：zt 用 `streak`（= 连板数）；zb 的 `streak` 为 NULL，用 `stat_count`（「涨停统计 6/3」的后半）。实测 000555 zt `streak=2` 与 AkShare 连板数 2 一致 |
| `first_seal_time` / `last_seal_time` | `first_time` / `last_time` | 需转换（改名；旧库格式 HH:MM:SS） |
| 其余 19 列（price/pe/pb/concepts 等） | 无 | 新契约不承载，丢弃 |

**结论：需转换**。语义高度一致，`kind`→`limit_type` 映射明确，`board_count` 取 `streak`（zb 缺则用 `stat_count`）。这是六张表里复用价值最高的一张。

### 1.3 `st_stock_fund_flow`（资金流）

| 项 | 值 |
| --- | --- |
| 行数 | 3,727,190 |
| 日期范围 | 2023-11-30 ~ 2026-12-04，729 个交易日 |
| 股票数 | 5,230 |
| 日均行数 | 5,112.7 |

| 旧列 | 新契约列 | 结论 |
| --- | --- | --- |
| `code` | `code` | 需转换（补后缀） |
| `trade_date` | `trade_date` | 可直接复用 |
| `main_net` | `main_net_inflow` | 需转换（改名） |
| `super_net_em` | `super_large` | 需转换，但 **3,628,279 行为 NULL**（仅 98,911 行有值） |
| `big_net_em` | `large` | 需转换，同样大面积 NULL |
| — | `medium` / `small` | **缺** |
| `big_net`/`main_net_em`/`main_ratio`/`net_amount` 等 | 无 | 新契约不承载 |

**结论：部分可复用，四档明细需重采**。`main_net`（改名 `main_net_inflow`）完整可用；`super_large`/`large` 仅 2.7% 有值，`medium`/`small` 全缺。若新系统需要四档资金流，必须换源重采。

### 1.4 `st_sector_daily`（板块日线）

| 项 | 值 |
| --- | --- |
| 行数 | 98,634 |
| 日期范围 | 2026-05-12 ~ 2026-12-04，142 个交易日 |
| 板块数 | `kind` ∈ {gn: 390（概念）, hy: 90（行业）, hy3: 230（三级行业）}，共 710 个 node |
| 日均行数 | 694.6 |

| 旧列 | 新契约列 | 结论 |
| --- | --- | --- |
| `node`（ths-gn-886112） | `sector_code` | 需转换（旧库带 `ths-{kind}-` 前缀，需剥离/对齐） |
| `name` | `sector_name` | 可直接复用 |
| `trade_date` | `trade_date` | 可直接复用 |
| `change_pct` | `pct_chg` | 需转换（改名） |
| `main_net` | `amount` | **口径不符**：旧库是资金净额，新契约 amount 是成交额 |
| — | `rank` / `up_count` / `down_count` | **缺** |
| `turnover_rate` | 无 | 新契约不承载 |

**结论：需转换 + 部分重采**。`pct_chg` 可用，但 `amount` 语义错误、`rank/up_count/down_count` 缺失。且只有 142 个交易日（2026-05 起），历史深度不足。

### 1.5 `st_lhb_seat`（龙虎榜席位）

| 项 | 值 |
| --- | --- |
| 行数 | 18,844 |
| 日期范围 | 2026-11-02 ~ 2026-12-04，仅 25 个交易日 |
| 股票数 | 702 |
| side 分布 | buy 9,422 / sell 9,422 |

| 旧列 | 新契约列 | 结论 |
| --- | --- | --- |
| `code` | `code` | 需转换（补后缀） |
| `trade_date` | `trade_date` | 可直接复用 |
| `dept_name` | `seat_name` | 需转换（改名） |
| `buy` | `buy_amount` | 需转换（改名） |
| `sell` | `sell_amount` | 需转换（改名） |
| `side` | `side` | 可直接复用（buy/sell 一致） |
| `rank`/`dept_code`/`is_institution`/`net`/`reason` 等 | 无 | 新契约不承载 |

**结论：需转换，但历史太短（25 天）**。字段映射干净，可直接迁移这 25 天；更早历史需重采。

### 1.6 `st_stock_fundamental`（财务）

| 项 | 值 |
| --- | --- |
| 行数 | 92,610 |
| 报告期范围 | 2023-12-31 ~ 2026-09-30，12 个报告期 |
| 股票数 | 10,412（含北交所/B股） |
| 公告日范围 | 2024-01-19 ~ 2026-11-27，无 NULL |

| 旧列 | 新契约列 | 结论 |
| --- | --- | --- |
| `code` | `code` | 需转换（补后缀） |
| `report_date` | `report_date` | 可直接复用 |
| `notice_date` | `announce_date` | 需转换（改名），**关键防未来字段，旧库完整** |
| `roe` | `roe` | 可直接复用，但存在 NULL |
| `revenue_yoy` | `revenue_yoy` | 可直接复用 |
| `net_profit_yoy` | `profit_yoy` | 需转换（改名） |
| `basic_eps`/`net_profit` | 无 | 新契约不承载 |

**结论：需转换，价值高**。字段几乎一一对应，`notice_date` 完整（防未来函数的关键）。**但新契约 `db-schema.sql` 没有 `stock_fina` 表**，迁移前必须先走契约决策门补表。

## 2. 其余可复用资产（非六张目标表，供后续里程碑参考）

| 表 | 行数 | 说明 | 复用建议 |
| --- | --- | --- | --- |
| `st_stock_universe` | 5,327 | 股票池（code/symbol/name/board/is_st） | 需转换，可作为股票池冷启动 |
| `st_stock_main` | 3,194 | 主股票清单 | 需转换，与 universe 重叠 |
| `st_index_daily` | 1,900 | 指数日线（2 个指数） | 需转换，指数覆盖太少，建议重采 |
| `st_fund_daily` | 72,945 | ETF/基金日线（2,107 只） | 契约无对应表，M1 不用 |
| `st_block_trade` | 2,065 | 大宗交易（26 日） | 契约无对应表 |
| `st_etf_holding` | 13,964 | ETF 持仓 | 契约无对应表 |
| `st_sector_member` | 79,714 | 板块成分股 | 契约无对应表，但板块分析需要 |
| `st_sector_fund_daily` | 513,829 | 板块资金流（2023-11 起） | 契约无对应表 |
| `st_market_daily` | 266 | 市场情绪（涨停/跌停/炸板数） | 契约无对应表，但涨跌分布口径可参考 |
| `st_market_benchmark` | 103 | 全市场中位数涨跌 | 契约无对应表 |
| `st_rotation_mainline` | 9,960 | 轮动主线 | 派生数据，不迁移 |
| `st_signal_backtest` | 716 | 信号回测结果 | 旧系统产物，不迁移 |
| `st_analysis_snapshot` / `st_screener_snapshot` | 0 | 快照 | 空表，忽略 |

## 3. 迁移优先级建议（供 T3）

| 优先级 | 表 | 理由 |
| --- | --- | --- |
| P0 | `st_limit_stock` → `limit_up_pool` | 字段映射最干净，833 天历史，新契约直接可用 |
| P0 | `st_stock_fundamental` → `stock_fina` | 字段几乎一一对应，`notice_date` 完整；**先补契约表** |
| P1 | `st_lhb_seat` → `lhb_seat` | 映射干净但仅 25 天，先迁现有再补采 |
| P1 | `st_stock_fund_flow` → `fund_flow` | 仅 `main_net_inflow` 可用，四档需重采 |
| P2 | `st_sector_daily` → `sector_daily` | `amount` 口径不符，缺 3 列，仅 142 天 |
| P2 | `st_stock_daily` → `stock_daily` | 复权口径冲突 + 缺 6 列，建议整体重采（本 T2 已打通 Baostock 前复权通道） |

## 4. 与新采集框架的关系

- 本 T2 交付的 `data/collectors/` 已能重采：`stock_daily`（Baostock 前复权 / AkShare 快照）、`limit_up_pool`、`lhb_seat`、`fund_flow`（仅总净额）、`sector_daily`（行业板块）。
- 旧库**不应作为新系统的主数据源**，仅作：① 历史量兜底；② 口径回归的 golden reference（对照新旧同一交易日的行数/字段分布）。
- 所有迁移必须补写 `as_of`；旧库 `created_at` 只能近似（入库时刻 ≠ 数据可得时点），需在迁移报告中显式标注。
