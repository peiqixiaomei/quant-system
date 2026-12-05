# 数据字典 v0.1（B1 维护，全仓消费）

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
| as_of | TIMESTAMP | 数据可得时点 | 防未来函数 |

### sector_daily（板块日线）
字段：sector_code, sector_name, trade_date, pct_chg, amount, rank, up_count, down_count, as_of。

### fund_flow（资金流）
字段：code, trade_date, main_net_inflow, super_large, large, medium, small, as_of。

### lhb_seat（龙虎榜）
字段：code, trade_date, seat_name, buy_amount, sell_amount, side, as_of。

### limit_up_pool（涨停/连板）
字段：code, trade_date, limit_type, board_count(连板数), first_time, last_time, as_of。

## 财务（Tushare/AkShare）
stock_fina：code, report_date, announce_date, roe, revenue_yoy, profit_yoy, as_of（用 announce_date 而非 report_date 防未来）。**必须按公告日可用。**

## 表间口径
- 涨跌分布 11 档合计 = 当日有效样本数。
- 复权因子口径统一（前复权），切换口径需升 version。
- 停牌日不参与涨跌幅统计。

## 数据源与更新
| 数据集 | 主源 | 校验源 | 频率 |
| --- | --- | --- | --- |
| 日线 | AkShare / Baostock | 东财 / 交易所 | 收盘后 |
| 财务 | Tushare / AkShare | 巨潮(cninfo) | 公告日 |
| 资金流/龙虎榜 | AkShare(东财) | 交易所 | 收盘后 |
| 板块 | AkShare | 东财 | 收盘后 |
