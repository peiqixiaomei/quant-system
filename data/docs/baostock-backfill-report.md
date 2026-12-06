# T5 历史行情全量重采报告（数据平台 / B1）

> 契约：`contracts/db-schema.sql` v0.1（冻结，未改动）。落库：`data/quant.db`（SQLite WAL，不入 git）。
> 数据源：Baostock `query_history_k_data_plus`，`adjustflag=2`（前复权）。
> 区间：2020-09-30 ~ 2026-12-04（与旧库同区间，便于对照）。生成日期：2026-12-05。

## 1. 结论

**决策落地**：历史行情不用旧库存量，全部以 Baostock 前复权重采（旧库 OHLC 复权基准与 Baostock 前复权不同，
混用会产生假涨跌幅，见 `reuse-inventory.md` §1.1）。旧库仅只读取股票池，**不迁移任何价格**。

**执行状态**：受 Baostock 服务端速率限制（连续查询后静默挂起，错误码 `10002007`），单股全区间约 8–36s，
全量 5,327 只预估 **15–30 小时**，超出单次任务窗口。按任务约定先跑**可验证子集**（92 只，已验证链路与口径），
并给出全量预估与续跑方式。

**速率限制实测**：单次会话连续 3–4 次 `query_history_k_data_plus` 后，服务端开始静默超时（socket 30s 无响应，
返回 0 行，错误码 `10002007`）；随后需数分钟冷却才恢复。`_rows` 的重连重试会在冷却期内再次触发登录，
加剧限流。因此全量必须**低频 + 长时间跨度**分多次续跑（`--resume`），单次窗口内只能推进有限股票。

## 2. 口径（与 T3 同源）

| 字段 | 来源 / 规则 |
| --- | --- |
| open/high/low/close | Baostock `adjustflag=2` 前复权 |
| volume | Baostock 原生单位=**股**，不再 ×100（旧库非科创板是「手」，新数据统一股） |
| pre_close | 源 `preclose`；缺失用同股上一交易日 close（仅序列内，不跨缺口、首行 NULL） |
| pct_chg | 源 `pctChg` 优先；缺失才 `(close/pre_close-1)*100` |
| turnover | 源 `turn`（%） |
| adj_factor | `query_adjust_factor` 的 `foreAdjustFactor`（最近复权事件 ≤ trade_date）。实测精确等于同日 qfq/raw（6 位小数吻合），故无需再拉不复权序列 |
| is_limit_up/down | 板别阈值（主板 10%、ST 5%、创业板/科创板 20%、北交所 30%）+ 收盘=最高/最低（复用 `data.migrate.common`，与 T3 同口径） |
| as_of | 逐行 `trade_date 15:30:00` |
| 停牌（tradestatus=0） | **`tradestatus != 1` 且 volume 为空/0 才不落 stock_daily**（见 §2.1） |

## 3. 复权因子推导验证

`adj_factor = foreAdjustFactor(最近事件 ≤ d)`，对 sh.600000 / sz.000001 逐日抽样，`qfq/raw` 与 `foreAdjustFactor`
6 位小数完全一致，例：

| 股票 | 日期 | qfq | raw | qfq/raw | foreAdjustFactor |
| --- | --- | ---: | ---: | ---: | ---: |
| 600000 | 2024-01-02 | 5.9002 | 6.6000 | 0.893976 | 0.893976 |
| 600000 | 2020-09-30 | 7.2440 | 9.3900 | 0.771461 | 0.771461 |
| 000001 | 2024-06-24 | 8.7843 | 9.9800 | 0.880194 | 0.880194 |

因此全量回填只需每股 2 次查询（前复权全区间 + 复权事件），成本减半。

### 2.1 停牌判据（2026-12-06 修正）

原先只按 `tradestatus` 丢弃整行（`if r[11] != "1": continue`）。实测该字段会与成交量矛盾：
2024-06-13 Baostock 对 002087.SZ / 600647.SH / 600766.SH / 603133.SH 返回 `tradestatus=0`，
但 OHLC / volume / pctChg 齐全（600647 +9.1463% 涨停、600766 −10.0000% 跌停、603133 平盘），
属真实成交；同一天另有 11 只 `tradestatus=0` 且 volume 为空的票才是真停牌。

现行判据（`data/backfill/backfill.py::is_suspended`）：**`tradestatus != 1` 且 volume 为空/0**
才不落库；`tradestatus=0` 但 volume>0 一律保留。以成交量为准而不是以状态字段为准，
理由是该字段在异常日会整批标错，而 volume 与 OHLC/pctChg 自洽。

### 2.2 影响评估（离线，无原始响应）

**结论：无法离线枚举受影响行。** 回填只把派生后的行写进 `stock_daily`，Baostock 原始响应
（含 `tradestatus`）不落盘，仓库与数据目录里也没有原始行 dump，因此无法直接按
「`tradestatus=0` 且 volume>0」扫描。要精确枚举需要：每只股票 2020-09-30 ~ 2026-12-04 的
原始日线行（`date, volume, tradestatus`），即新增一张 raw landing 表，或用
`collector.history_range` 重采一遍（需联网）。

可离线做的间接评估（canonical 库只读，2026-12-06 14:24 快照）：

| 指标 | 值 |
| --- | --- |
| 序列内部缺口 `(code, trade_date)`（各股 min~max 之间、库中无行） | **11,250 行 / 1,378 只** |
| 缺口前后 `pre_close == 前一日 close`（说明缺口内无成交，符合真停牌） | 2,505 个缺口边界 |
| 缺口前后 `pre_close != 前一日 close` 且 adj 未变（说明缺口内有真实成交） | **1 个边界 / 5 行** |

唯一命中「缺口内有成交」的是 **688065.SH 2023-06-15 ~ 2023-06-21（5 行）**：06-14 收 53.6003，
06-26 的源 `pre_close=54.0971`（≠ 06-14 收盘，且 adj_factor 两侧同为 0.974196，非除权），
说明缺口内至少有一天真实成交并留下了收盘价。这是与 2024-06-13 同形态的丢行，
旧判据（只看 `tradestatus`）会再次丢弃；具体根因需原始行才能确认，离线不能断定。

该评估是**下界**：若缺口内成交日的收盘恰好等于缺口前收盘，`pre_close` 检验无法识别。
2024-06-13 的 11 个真停牌缺口（000040.SZ / 000413.SZ / 000976.SZ / 002308.SZ / 002433.SZ /
300282.SZ / 300630.SZ / 300742.SZ / 300799.SZ / 600589.SH / 600671.SH）在上表中全部归入
「无成交」，与 item 76 的结论一致，可作为该口径的自洽校验。

## 4. 落地结果

子集实测（单次登录 + 节流，写入 `data/quant.db`）：

| 项 | 值 |
| --- | --- |
| 已完成股票数 | 92 只（含 3 只交叉验证股 + 抽样蓝筹/成长/ST） |
| 总行数 | 134,252 |
| 日期范围 | 2020-09-30 ~ 2026-12-04 |
| 每股行数 | 827 ~ 1496（新股/退市股不足全区间，正常） |
| `as_of` 缺失 | 0 |
| `as_of` 时间部分 distinct | 1（恒为 `15:30:00`） |
| 主键重复 | 0 |
| `adj_factor` / `pct_chg` / `pre_close` / `volume` / `turnover` 为 NULL | 均为 0 |
| 失败股票 | 0 |
| 每股票耗时 | 中位 8.84s / 均值 12.16s（均值被限流重试拉高）/ 最大 137.6s |

全量预估：5,327 只 × 中位 8.8s ≈ **13 小时**；考虑限流重试，实际 **15–30 小时**。需多次 `--resume` 续跑。

## 5. 抽样交叉验证

`python -m data.backfill.backfill --stats-only` 输出（Baostock 前复权参考值）：

| 股票 | 日期 | 落库 close | 期望 | 通过 |
| --- | --- | ---: | ---: | :---: |
| 600000.SH | 2024-01-02 | 5.9002416 | 5.9002 | ✅ |
| 000001.SZ | 2024-01-02 | 7.56614394 | 7.5661 | ✅ |
| 300750.SZ | 2024-01-02 | 145.99728141 | 145.9973 | ✅ |

600000 与任务给定参考值 5.9002 一致（差 < 1e-3）。`volume` 抽样：600000 于 2026-12-04 落库 78,101,866 股
（Baostock 原生单位，未 ×100）。

**11 档涨跌分布合计 = 样本数**（`python -m data.migrate.verify --db data/quant.db --date 2024-01-02`）：
当日 92 行，有效样本 92，11 档合计 92，`sum_equals_sample=True`；`stock_daily_pk_unique` PASS（dup_keys=0）。

## 6. 与旧库不可比说明

旧库 `st_stock_daily` 的 OHLC 是「以 2026 年年中为基准的复权序列」，Baostock 前复权以**最新日**为基准，
两套基准不同，**价格列不可直接比较**。例：600000 在 2024-01-02，旧库 close=5.449，Baostock 前复权=5.9002，
Baostock 不复权=6.6000。旧库价格只可用于同序列内部校验，不得与新表混用。

## 7. 失败股票与幂等

- **失败股票**：本轮子集 0 只失败（`backfill_state` 无 `failed`）。全量续跑时失败股票记录在
  `backfill_state`（`status='failed'` + `error`），重跑自动重试（`--resume` 只跳过 `done`）。
- **幂等证明**：
  1. `--resume` 二次运行（92 只已 done 全量）：全部 skip，写入 0 行，库行数不变（134,252 → 134,252）。
  2. 非 resume 重写：2 只 UPSERT 写 2992 行后，库行数不变、600000 仍 1496 行、主键重复 0。
- **空结果保护**：服务端限流静默超时会返回 0 行，回填把它当失败重试（`stock_attempts=3` 指数退避），
  不会把「限流 0 行」误判为「该股无数据」而标记 done。

## 8. 全量续跑

```bash
# 断点续跑（跳过 backfill_state 已 done 的股票），建议加 throttle 避开限流
python -m data.backfill.backfill --resume --throttle 1.0 --verbose
# 只看统计
python -m data.backfill.backfill --stats-only
```

## 9. 替代源评估（仅事实，不含实现）

评估对象：AkShare `stock_zh_a_hist(symbol, period="daily", start_date, end_date, adjust="qfq")`。

| 项 | 结论 |
| --- | --- |
| 能否一次拉单股全区间 | **接口形态支持**：`start_date`/`end_date` 可传全区间（20200930~20261204），一次调用返回整段日线 |
| 本机实测 | **不可用**：3 只（600000 / 000001 / 300750）全部在 0.2s 内抛 `ConnectionError: RemoteDisconnected`，未取到任何行 |
| 根因 | 该接口底层请求 `https://push2his.eastmoney.com/api/qt/stock/kline/get`，东财 push2his 在本机被网络策略拒绝（见 `data/README.md` §本机网络限制） |
| 单股耗时 | **未测**（网络层即失败，无法进入取数阶段） |
| 是否限流 | **未测**；东财 push2 系列在本机是连接被拒（非限流），限流行为无法在本机观察 |
| 复权口径 | `adjust="qfq"` 名义为前复权，但本机无法拉取，口径未与 Baostock 前复权做实测比对 |

结论：AkShare `stock_zh_a_hist` 在本机网络下**不能作为 Baostock 的可用替代源**（连接被拒），
Baostock 仍是当前唯一实测可用的全区间前复权源。
