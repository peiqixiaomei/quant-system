# T3 行情落地报告（数据平台 / B1）

> 契约：`contracts/db-schema.sql` v0.1（冻结，未改动）。落库文件：`data/quant.db`（SQLite WAL，不入 git）。
> 生成日期：2026-12-05。执行环境：Python 3.14 / sqlite 3.50.4 / akshare 1.16.95 / baostock。

## 1. 结论

原库 `app-market.db`（只读 `mode=ro`）5 张表已按新契约落到 `stock_daily` / `limit_up_pool` / `fund_flow` /
`sector_daily` / `lhb_seat`，迁移可重复执行（二次运行 0 行写入、主键零重复），缺口用免费源补齐，
涨跌分布 11 档合计 = 当日有效样本数（多日验证通过）。

| 表 | 最终行数 | 日期范围 | 主键重复 |
| --- | ---: | --- | ---: |
| stock_daily | 4,248,731 | 2020-09-30 ~ 2026-12-04 | 0 |
| limit_up_pool | 94,524 | 2023-05-17 ~ 2026-12-04 | 0 |
| fund_flow | 3,727,190 | 2023-11-30 ~ 2026-12-04 | 0 |
| sector_daily | 98,634 | 2026-05-12 ~ 2026-12-04 | 0 |
| lhb_seat | 16,868 | 2026-11-02 ~ 2026-12-04 | 契约无主键 |

## 2. 源库 → 契约映射（实测口径）

| 源表 | 源行数 | 契约表 | 说明 |
| --- | ---: | --- | --- |
| st_stock_daily | 4,248,731 | stock_daily | 1:1，派生 6 个字段（见 §4） |
| st_limit_stock | 94,597 | limit_up_pool | 按 (code,date) 去重 203 组 → 94,394；增量补 130 → 94,524 |
| st_stock_fund_flow | 3,727,190 | fund_flow | 1:1 |
| st_sector_daily | 98,634 | sector_daily | 1:1 |
| st_lhb_seat | 18,844 | lhb_seat | 剔除可转债/B 股 786 行、完全重复 1,190 行 → 16,868 |

### 代码格式统一
源 `code` 为 6 位、`symbol` 为 `sh600000`。统一转 `600000.SH`：
- 显式用源 `market` 字段（`st_stock_universe.market`），前缀兜底规则：`6/900 → SH`、`0/3 → SZ`、
  `4/8/92 → BJ`。实测源库无北交所，BJ 规则为前向兼容。
- 源库代码前缀实测只有 `000/001/002/003/300/301/302/600/601/603/605/688`，无 B 股。

### 成交量单位（关键坑，已归一）
源库 `volume` **单位不统一**：
- 科创板（688/689）：单位 = **股**（与 baostock `volume` 完全一致，比值 1.0）
- 主板/创业板：单位 = **手**（与 baostock 比值恒为 100）

契约 `volume` 要求「股」，迁移时**非科创板 × 100**。实测抽样（2026-12-04）：
`600000` 源 781,019 手 → 落库 78,101,866 股 = baostock 78,101,866；`688001` 源 9,531,204 → 原样保留。

## 3. as_of 口径

统一 **`trade_date 15:30:00`**（A 股 15:00 收盘后 30 分钟，含清算缓冲）。

**不采用源 `created_at`**：原库 `st_limit_stock.created_at` 存在盘中时刻（如 10:48），
若当 as_of 会让「盘中时点」携带收盘封板信息 → 未来函数。全表 as_of 时间部分恒为 `15:30:00`（已验证 distinct=1）。

## 4. 派生字段口径

| 字段 | 口径 | 覆盖率 |
| --- | --- | ---: |
| `pre_close` | 同 code 源序列上一交易行 close；**序列首行 NULL** | 4,243,404 / 4,248,731 |
| `pct_chg` | `(close/pre_close-1)*100`，4 位小数；pre_close 缺失或 ≤0 → NULL | 同上 |
| `is_limit_up` | 涨停池覆盖日取池 `limit_type='up'`；池外按板别阈值 + 收盘=最高 | 40,527 = 1 |
| `is_limit_down` | 同上，取池 `'down'`；池外按阈值 + 收盘=最低 | 18,910 = 1 |
| `turnover` | 源库无流通股本 → **NULL**（增量补口的新行有值） | 迁移行 0 |
| `adj_factor` | 源库无因子 → **NULL**（不臆造） | 0 |

- NULL 共 5,327 行 = 5,327 只 code 的首行（pct/pre_close 同时 NULL），**不补 0**。
- 板别阈值：科创板/创业板 20%，北交所 30%，主板 ST 5%，主板 10%。ST 标记来自源 `st_stock_universe.is_st`。

### 涨跌停派生的已知偏差（必须知道）
源库 OHLC 是**某种前复权序列**（既非交易所原始价，也非 baostock 前复权，除权日附近与两者均有偏差），
因此按价格反推涨跌停会有误差。实测（涨停池覆盖日，价格派生 vs 池）：

| 规则 | 涨停 precision | 涨停 recall | 跌停 precision | 跌停 recall |
| --- | ---: | ---: | ---: | ---: |
| 阈值 ±0.15pp + 收盘=最高/最低 | 0.835 | 0.879 | 0.806 | 0.738 |

**结论：有涨停池的日期（2023-05-17 起）一律以池为准；池外日期（2020-09-30~2023-05-16 的稀疏段）用价格派生，
精度约 0.8，作为「尽力而为」标注，不用于强信号。** 报告不隐瞒该局限。

## 5. 缺口清单

| 字段/数据 | 状态 | 处理 |
| --- | --- | --- |
| `turnover` | 源库无流通股本 | 迁移行 NULL；增量新行从新浪 `outstanding_share` 算出（%） |
| `adj_factor` | 源库无因子 | 全 NULL。源序列复权口径不明，**切换前不可用于跨除权日回测** |
| `is_limit_up/down`（2023-05-17 前） | 无池 | 价格派生，精度 ~0.8 |
| `sector_daily.rank/up_count/down_count` | 源库无 | NULL |
| `sector_daily.amount` | 源 `main_net` 98% 为空 | 仅 2,371 行有值，其余 NULL |
| `fund_flow.medium/small` | 源库无对应列 | NULL（不补 0） |
| `fund_flow.super_large/large` | 仅东财口径 2026-11-06 起有值 | 98,911 行有值，其余 NULL |
| `lhb_seat` 无主键 | 契约如此 | 按日期分片 DELETE+INSERT 保证幂等 |
| 2023-07-20 前数据稀疏 | 源库只有几十~几百只/日 | 原样保留，不伪造；增量只补「该股存续区间内」的空洞 |
| `stock_daily` 689009 | 源库缺失 | 增量可从 baostock 补（单只） |

## 6. 增量补口（data/ingest）

- 主源 **新浪日线**（`ak.stock_zh_a_daily`，前复权，带 volume 股 / amount / turnover / outstanding_share），
  兜底 **baostock**（`adjustflag=2`）。东财 `push2his` 在本机被网络策略拦截，akshare 的 em 系列不可用。
- 只补缺失 (code, trade_date)，**绝不覆盖已有行**（写入前用 `_rows_existing` 过滤）。
- 停牌识别：新浪对停牌日直接缺行，用 baostock「有价无量」行确认停牌，记入 `ingest_state(scope='suspend')`，
  后续不再重抓。停牌日**不写库**，不参与涨跌幅统计。
- 涨停池增量用东财 `stock_zt_pool_em / dtgc / zbgc`，仅最近约 30 个交易日可回溯；更早缺失日期无法补，已在 §5 列明。
- 写入后对受影响 code **重算 pre_close/pct_chg/涨跌停**，且池覆盖日仍以池为准（与迁移同口径）。

实测（人为挖洞后回补，2026-12-03）：
```
[ingest] codes_with_gaps=3 missing_pairs=3
  [3/3] 601318.SH: +1 (total 3)
  [recompute] 3 codes, 2457 rows
  [pool][ok] 2026-12-03: 130 rows
[ingest] written=3 codes_touched=3 pool_rows=130
```
回补后 `600519.SH / 000858.SZ / 601318.SH` 的 close 与源库逐行一致（1485.0 / 74.05 / 55.52）。

## 7. 验收证据

### 7.1 真实交易日落库行数
| 日期 | stock_daily 行数 | pct_chg 非空 |
| --- | ---: | ---: |
| 2026-12-04 | 5,219 | 5,219 |
| 2026-12-03 | 5,217 | 5,217 |
| 2024-06-03 | 5,091 | 5,091 |

### 7.2 涨跌分布 11 档合计 = 当日有效样本数
校验脚本：`python -m data.migrate.verify --date 2026-12-04`

```
涨跌分布 2026-12-04：当日行数=5219，有效样本(pct_chg 非空)=5219
  <=-10       85
  -10~-7     527
  -7~-5     1313
  -5~-3     1681
  -3~-1      925
  -1~1       391
  1~3        156
  3~5         66
  5~7         24
  7~10        23
  >=10        28
  合计        5219  合计=样本数: True
checks:
  [PASS] stock_daily_pk_unique: dup_keys=0
  [PASS] limit_up_pool_pk_unique: dup_keys=0
  [PASS] fund_flow_pk_unique: dup_keys=0
  [PASS] sector_daily_pk_unique: dup_keys=0
  [PASS] breadth_sum_equals_sample: sum=5219 sample=5219
```
另在 2026-11-09（5,217）、2024-06-03（5,091）复验，合计均等于样本数。

### 7.3 迁移可重复执行
```
# 二次运行（状态表命中，全部跳过）
[migrate] summary: {"stock_daily": 0, "limit_up_pool": 0, "fund_flow": 0, "sector_daily": 0, "lhb_seat": 0}
[migrate] total 0.1s

# 强制重跑 3 个分片（--reset --limit 3）
-- stock_daily: 473905 rows in 11.1s
# 主键计数
stock_daily 4248731 | limit_up_pool 94394 | fund_flow 3727190 | sector_daily 98634 | lhb_seat 16868
dup stock_daily: 0
```
强制重跑 47 万行后总行数不变、主键零重复 → INSERT OR REPLACE 幂等成立。

## 8. 交付物与运行方式

```
data/migrate/
  schema.py      读 contracts/db-schema.sql 建表 + 内部 ingest_state/ingest_log
  constants.py   口径常量与映射（报告与代码共用）
  common.py      代码归一 / 板别阈值 / 涨跌停价 / as_of / pct
  migrate.py     迁移主程序（--dry-run --limit --only --reset --fresh）
  verify.py      校验（行数/日期/主键/11 档）
data/ingest/
  sources.py     新浪 / baostock / 东财涨停池 最小封装
  ingest.py      增量补口（缺口识别、停牌记账、只补不覆盖、派生重算）
data/docs/landing-report.md   本报告
tests/data/test_migrate.py    30 项
tests/data/test_ingest.py     9 项
```

```bash
python -m data.migrate.migrate --dry-run --limit 2      # 演练
python -m data.migrate.migrate --fresh                  # 全量重建（约 2 分钟）
python -m data.migrate.verify --date 2026-12-04         # 验收
python -m data.ingest.ingest --from 2026-12-01 --to 2026-12-04 --pool
python -m pytest tests/data -q                          # 39 passed
```

## 9. 未做 / 风险

1. **源序列复权口径不明**：`adj_factor` 全 NULL，跨除权日回测不可用，需 B2/B3 决定是否用 baostock 前复权重建价格序列。
2. **2023-05-17 前无涨停池**，涨跌停 flag 精度 ~0.8。
3. **东财 em 接口在本机被拦**，fund_flow / sector_daily 的增量补口暂不可用（迁移数据已全量落地，不影响现有覆盖）。
4. **sector_daily 缺 rank/up_count/down_count**，源库本身没有，需另找源。
5. 北交所（4/8/92）源库完全没有，增量也未覆盖。
