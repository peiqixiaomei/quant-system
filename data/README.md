# data —— A 股日频数据平台（B1）

采集 → 落地 → 质量报告。契约只读引用 `contracts/`，不在此处定义字段。

## 目录

```
data/
├── collectors/            采集器（AkShare / Baostock 适配）
│   ├── base.py            统一接口 + 重试/限速/异常分类
│   ├── schema.py          源数据 -> 契约列的纯函数（代码归一化、涨跌停判定）
│   ├── akshare_collector.py
│   └── baostock_collector.py
├── pipeline/
│   ├── landing.py         DataFrame -> 契约表（写 as_of / NULL 不补 0 / 幂等 UPSERT）
│   └── run.py             CLI 编排
├── quality/
│   ├── report.py          质量报告（行数/空值率/日期范围/重复主键/as_of）
│   └── reports/           产物（JSON + Markdown）
├── docs/reuse-inventory.md  原项目数据资产盘点
└── quant.db               SQLite（行情库）
```

## 快速开始

```bash
# 1) Baostock 前复权日线（契约语义正确来源；逐股约 20 分钟全市场）
#    股票池自动复用库中当日已有的 AkShare 快照（query_all_stock 在本网络易超时）
python -m data.pipeline.run --dataset stock_daily --date 2026-12-04 --source baostock

# 2) AkShare 全市场快照（20 秒，未复权，turnover/adj_factor 为 NULL）
python -m data.pipeline.run --dataset stock_daily --date 2026-12-04 --source akshare

# 3) 涨停/炸板/跌停池（AkShare）
python -m data.pipeline.run --dataset limit_up_pool --date 2026-12-04

# 4) 龙虎榜席位（AkShare，逐股取营业部明细，约 1-2 分钟）
python -m data.pipeline.run --dataset lhb_seat --date 2026-12-04

# 5) 多数据集 + 只出质量报告
python -m data.pipeline.run --dataset fund_flow --dataset sector_daily --date 2026-12-04
python -m data.pipeline.run --report-only --date 2026-12-04
```

## 统一接口

```python
from data.collectors.baostock_collector import BaostockCollector
from data.pipeline.landing import Landing, connect, ensure_schema

c = BaostockCollector()
df = c.fetch("stock_daily", "2026-12-04")   # 契约列，不含 as_of
con = connect("data/quant.db"); ensure_schema(con)
Landing(con).write(df, "stock_daily")        # 自动写 as_of，幂等
c.close()
```

`fetch(dataset, date)` 的保证：

| 行为 | 说明 |
| --- | --- |
| 返回列 | 严格等于 `schema.DATASET_COLUMNS[dataset]`（契约列） |
| 缺失值 | 保留 `NaN`/`None`，**绝不补 0** |
| 日期 | 接受 `2026-12-04` / `20261204`，输出统一 `YYYY-MM-DD` |
| 代码 | 统一 `600000.SH` / `000001.SZ` / `920000.BJ` |
| 空结果 | 返回空 DataFrame（列齐全），不抛异常 |
| 非交易日 | `NotTradingDay` |
| 数据源不支持 | `DatasetUnsupported` |
| 网络不可达 | `SourceUnavailable`（已含重试） |
| 源结构变化 | `DataContractError` |

## 数据源矩阵（本机实测）

| dataset | 主源 | 备源 | 实测状态 |
| --- | --- | --- | --- |
| stock_daily | Baostock 前复权（逐股） | AkShare `stock_zh_a_spot` 快照 | 两源均可用 |
| limit_up_pool | AkShare `stock_zt_pool_em` / `_zbgc_em` / `_dtgc_em` | — | 可用，2026-12-04 共 121 行 |
| lhb_seat | AkShare `stock_lhb_detail_em` + `stock_lhb_stock_detail_em` | — | 可用，87 只上榜股 |
| fund_flow | AkShare `stock_fund_flow_individual`（同花顺） | — | 仅总净额，四档 NULL |
| sector_daily | AkShare `stock_board_industry_summary_ths` + `name_ths` | — | 90 个行业板块 |
| stock_fina | AkShare `stock_yjbb_em` | Baostock `query_profit_data` | **契约缺表，落地报错** |

### 本机网络限制（重要）

- 东财 `push2.eastmoney.com` / `push2his.eastmoney.com` 全系被网络层拒绝（`RemoteDisconnected`），因此
  `stock_zh_a_hist`、`stock_zh_a_spot_em`、`stock_individual_fund_flow_rank`、`stock_board_industry_name_em` 均不可用。
  同花顺 `datacenter-web`、新浪 `hq.sinajs.cn`、`push2` 之外的东财 datacenter 接口可用。
- 系统代理 `127.0.0.1:7897` 对部分域名失效；采集器不强制绕代理，失败即抛 `SourceUnavailable` 并重试。
- Baostock 是长连接 socket，**默认无超时**，服务端偶发不回包会永久挂起。`BaostockCollector` 已做：
  ① login 后给 socket 设 20s 超时；② 网络类错误码 `10002xxx`、未登录 `10001001`、超时/断连均触发重连重试。
- `query_all_stock` 在本网络常超时（90s+）。CLI 走 Baostock 时会**自动复用库中当日 AkShare 快照的代码池**，
  也可直接构造 `BaostockCollector(universe_codes=[...])`。
- Baostock **不支持北交所**（`bj.` 返回「股票代码未标识sh或sz」），北交所只能走 AkShare 快照。
- 因此单个交易日的 `stock_daily` 可能是**混合口径**：沪深（Baostock 前复权）+ 北交所（AkShare 不复权）。
  契约表没有 source 列，无法从表内区分；落库时请把这一点记在运行记录里。北交所票数约 350 只，占比 ~6%。

## 落地规则

| 规则 | 实现 |
| --- | --- |
| 建表 | 只读执行 `contracts/db-schema.sql`，不私建表 |
| as_of | 每行写数据可得时点，默认 `Asia/Shanghai` 当前时刻；可用 `--as-of` 覆盖 |
| 缺失 | `NaN`/`NaT`/`None` → SQL `NULL`，不补 0 |
| 幂等 | 有主键的表用 `ON CONFLICT DO UPDATE`；`lhb_seat`（契约无主键）按 `(code, trade_date)` 整日整股替换 |
| 契约缺表 | `stock_fina` 在 data-dictionary 有、db-schema 无 → 抛 `ContractTableMissing`，**不私建** |

## 质量报告

```bash
python -m data.pipeline.run --report-only --date 2026-12-04
# -> data/quality/reports/quality_2026-12-04.{json,md}
```

报告字段：行数、日期范围、交易日数、重复主键数、`as_of` 覆盖率、每列空值率、业务检查项
（涨跌停与涨跌幅同向、成交量 > 0）、告警列表。

## 测试

```bash
pytest tests/data -q     # 58 个用例，全部离线（fixture 造源数据）
```

## 已知口径差异

- `stock_daily.is_limit_up / is_limit_down` 由**收盘价是否等于理论涨跌停价**判定（含 ST 5%、主板 10%、
  创业板/科创板 20%、北交所 30%）。与 `limit_up_pool`（东财涨停/炸板/跌停池）口径不同：
  2026-12-04 实测 is_limit_down=70（价格口径）vs 东财跌停池 57 条，差额 13 只中有 8 只是 ST
  （东财跌停池不含 ST），其余为收盘价恰在跌停价的非 ST 股。两套口径**不要混用**：
  涨停/连板分析用 `limit_up_pool`，涨跌停统计用 `stock_daily.is_limit_*`。

## 契约缺口（需决策门）

1. `contracts/data-dictionary.md` 定义了 `stock_fina`，但 `contracts/db-schema.sql` 无此表。采集器可产出，落地器明确拒绝。**需 B0 决策补表。**
2. `lhb_seat` 在 db-schema 中无主键，导致同一席位同日多条无法用 UPSERT；当前用整日替换保证幂等，长期建议契约补主键。
3. `fund_flow` 契约要求四档（super_large/large/medium/small），但免费源（同花顺/东财）在本机均拿不到完整四档，当前留 NULL。
