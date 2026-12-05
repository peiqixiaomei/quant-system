# signals 包（B2 / T5 信号框架）

按 `contracts/signal-spec.md` v0.1 落地。首批两个信号 `longtou_shouyin`、`yiyang_chuansixian`，
状态均为 **draft**，输出固定带 `disclaimer="研究参考 · 不可执行 · 未回测"`。

## 目录

| 文件 | 作用 |
| --- | --- |
| `base.py` | 信号基类 `Signal`：强制声明 id/name/version/inputs/params/as_of_rule/output/sample_gate/disclaimer/status；`guard_as_of` 防未来函数 |
| `view.py` | 只读 `MarketView`：所有查询带 `trade_date <= as_of`，SQL + 行级双重校验 |
| `auxdata.py` | 可选补充数据：ST 标记、行业归属（主库无则探测 `--aux-db`） |
| `registry.py` | 注册表 `register` / `get` / `all_signals` |
| `longtou_shouyin.py` | 龙头首阴 |
| `yiyang_chuansixian.py` | 一阳穿四线 |
| `runner.py` | CLI，输出 JSON 或写 `signal_result` 表 |
| `schema.sql` | `signal_result` 表定义（signals 自维护，不改 contracts） |

## 运行

```bash
python -m signals.runner --signal list

# 龙头首阴（默认口径）
python -m signals.runner --signal longtou_shouyin --date 2026-12-04 \
  --db <行情库> --aux-db <旧库（可选，提供 ST/行业）>

# 一阳穿四线
python -m signals.runner --signal yiyang_chuansixian --date 2026-12-04 --db <行情库>

# 覆盖参数
python -m signals.runner --signal longtou_shouyin --date 2026-12-04 \
  --db <行情库> --param min_streak=4 --param scope=market

# 写表（需要可写库）
python -m signals.runner --signal longtou_shouyin --date 2026-12-04 \
  --db <行情库> --out table --result-db <可写库>
```

数据库优先级：`--db` > 环境变量 `QUANT_DB`。均以 `mode=ro` 只读打开。

## longtou_shouyin（龙头首阴）

口径来源：`D:/codefile/Codex/ai-hub/docs/v8-龙头首阴-20261128.md`（只抄口径，不抄代码）。

| 参数 | 默认 | 范围 | 说明 |
| --- | --- | --- | --- |
| `lookback` | 10 | 3–60 | 首阴日期回看多少个交易日 |
| `min_streak` | 3 | 2–20 | 断板前最低连板高度 |
| `max_wait` | 5 | 1–15 | 断板后最多等几个交易日出现首阴 |
| `scope` | `sector` | sector/market/all | 龙头口径 |
| `include_limit_down` | false | bool | 是否把跌停首阴算进来 |
| `exclude_st` | true | bool | 是否排除 ST |

判定：
1. 连板序列**只认 `limit_up_pool(limit_type='up')`**，不用日线复算；连续交易日构成一段。
2. 首阴 = 断板后 `max_wait` 日内第一根「`close < open` 且收跌」的日 K；
   收跌优先 `pct_chg < 0`，缺失退回 `close < pre_close`。
3. **第一根阴线是跌停且未开 `include_limit_down` 时，不跳过它去找后面的阴线**——该轮直接判无首阴。
4. 龙头口径：`sector` = 断板前最后涨停日连板数 ≥ 同行业当日最高；`market` = ≥ 全市场当日最高；`all` = 不筛。
5. 首阴日期须落在 `trade_date` 前 `lookback` 个交易日内。

输出 `reason` 示例：`断板前6连板(断板日2026-12-02)，首阴2026-12-03，开9.91/收9.73，涨跌-5.81%`。

## yiyang_chuansixian（一阳穿四线）

口径来源：`D:/codefile/Codex/ai-hub/docs/回测-一阳穿四线-2026-10-27.md`。

> **原文档结论：不成立。** 核心四条全过的票，之后 20 个交易日跑输同日等权约 1.2pp，四个年份全负。
> 本实现如实实现，`status` 保持 `draft`，**不声称有效**。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `advanced` | false | 是否要求进阶三条全过 |
| `exclude_st` | true | 剔除 ST |
| `min_listed_days` | 120 | 上市天数下限（用日线根数代理） |
| `min_float_mv` | 2e9 | 流通市值下限（元） |
| `max_turnover` | 30.0 | 换手率上限（%） |
| `vol_ratio` | 1.5 | 量比阈值 |
| `body_pct` | 0.05 | 实体涨幅阈值 |

核心四条（全过才命中）：
1. `close > max(MA5, MA10, MA20, MA60)`，**均线含当日收盘**；
2. `open < min(MA5, MA10, MA20, MA60)`，**均线含当日收盘**；
3. `volume / 前5日均量 >= 1.5`，**均量不含当日**（前 5 个交易日）；
4. `(close - open) / open >= 5%`。

进阶三条（`advanced=true` 时全过）：
- 趋势向好：**前一交易日** `MA20 > MA60`；
- 横盘突破：**前 10 日（不含当日）** 振幅 ≤ 20%，振幅 = `(max(high) - min(low)) / min(low)`；
- 创出新高：当日 `high > 前 30 日最高`（不含当日）。

排雷：
- 剔除 ST / 停牌（当日无日线不参与）；
- 上市不足 120 日：**库里无上市日期，用「截至当日的日线根数 >= 120」作代理判据**
  （与原回测脚本同口径，前 6 个月偏严）；
- 流通市值 > 20 亿：`volume * close * 100 / turnover` 反算（turnover 单位 %，volume 单位股）；
  `turnover` 缺失时该条无法判，计入 `skipped.no_float_mv` 并放行；
- 换手率 ≤ 30%。

输出 `reason` 示例：`穿四线(MA5=18.76/MA10=18.55/MA20=19.01/MA60=18.28)，开18.28/收19.50，实体6.67%，量比2.49`。

## ST 判定：逐日历史（契约 v0.3）

`exclude_st` 不再用当前快照，而是读 `stock_daily.is_st` 的**当日**值（Baostock `isST` 逐日），
**无前视偏差**：

- `Aux.is_st(code, date)`：该日历史标记优先；该日无历史覆盖（未重采/停牌）时降级
  `stock_meta.is_st` 快照；两者都无数据返回 `None`（未知，不剔除）。
- `Aux.st_by_date`：`{trade_date: {裸码}}`，只收录 `is_st` **全覆盖**的交易日
  （`COUNT(is_st)=COUNT(*)`），半覆盖日期不参与历史判定，避免把未重采的股票误判为非 ST。
- 信号 meta 的 `st_source` 取该日实际来源：`stock_daily.is_st`（历史）或
  `stock_meta` / `aux:*`（快照降级）；`st_snapshot_source` 恒为快照来源。
- `longtou_shouyin` 用**首阴日**的 ST 状态判定，`yiyang_chuansixian` 用**决策日**。
- `exclude_st=false` 与「完全无 ST 数据」的降级路径行为不变。

## 防未来函数

- `MarketView` 每个 SQL 都拼 `trade_date <= as_of`；返回行再过 `guard_as_of`。
- `Signal.run` 要求 `view.as_of == trade_date`，不一致直接抛 `AsOfViolation`。
- 所有「前 N 日」窗口定义在类文档与本文档写清「是否含当日」，与原文档一致。
- 测试 `tests/signals/test_*.py::test_future_data_*` 构造 `trade_date` 之后的数据，证明被拒绝/不影响结果。

## 已知限制

1. **canonical 库 `C:/Users/qiaozhilaoge/orca/quant-data/quant.db` 目前只有 95 只股票且 `limit_up_pool` 为空**
   （T5 回填只覆盖 `stock_daily`）。龙头首阴需要涨停池，必须指向含 `limit_up_pool` 的库
   （当前为 `m1-t3-landing/data/quant.db`，9.45 万条涨停池，2023-05-17 起）。
2. **ST 与行业映射**。契约 v0.3 起 `stock_daily.is_st` 提供逐日历史 ST（首选）；
   未重采的股票/日期降级 `stock_meta.is_st` 快照，仍可用 `--aux-db` 读旧库
   `st_stock_universe.is_st`。行业通过 `stock_industry` 或 `--aux-db` 的
   `st_sector_member + st_sector_daily(kind='hy')` 补口；都没有时 `st_source=none`
   （ST 不剔除，meta 标注）、`scope=sector` 降级为 `market`。
3. **`turnover` 在迁移段几乎全 NULL**（G3）：一阳穿四线的流通市值/换手率排雷在历史段实际不生效，
   只在新增量行可用。meta 的 `skipped.no_float_mv` 会体现。
4. **涨停池 `board_count` 与 `is_limit_up` 口径不同**（G10）：龙头首阴只用池，一阳穿四线只用日线，两者不混用。
5. 一阳穿四线按原文档结论**不可执行**；`signal_result` 表的 `status` 恒为 `draft`。
