# engine — 回测撮合内核（B3 / T6）

回测与模拟盘**共用**一套撮合、账本、费用与防前视闸门。本包**不定义信号**，只消费
B2 按 `contracts/signal-spec.md` 输出的 `(code, trade_date, direction, score)`。

```
engine/
  calendar.py    交易日历（stock_daily 的 distinct trade_date 推导）
  data.py        Bar / DataStore / DataAccess（防前视闸门 + 复权校验）
  limits.py      板别涨跌停幅度与开盘涨跌停判定
  portfolio.py   账户状态：现金、冻结、持仓、T+1 可卖、已实现盈亏
  matcher.py     撮合内核：T+1、涨跌停、费用、滑点、整手、成交量约束
  metrics.py     年化/夏普/最大回撤/胜率/盈亏比/换手（纯函数）
  stats.py       多重检验（Bonferroni/BH）、t/正态 p 值、Newey-West HAC、bootstrap
  robustness.py  参数扰动、分年、起点敏感、股票池 bootstrap、随机选股基准
  costs.py       滑点×佣金敏感性、死亡成本
  methodology.py 日超额显著性、可信度评分、结论判定、前视/多重检验排除检查
  signals.py     信号行校验、目标选择、SignalSource 协议
  backtest.py    单窗口主循环
  walkforward.py 滚动窗口（train/test/step）与样本外拼接
  demo_signals.py 验收用确定性假信号（不是信号定义）
  runner.py      CLI
```

## 1. 执行时序（防未来函数）

```
T 日 15:30 收盘 → 信号生成（as_of = T，只能读 <= T）
T+1 09:30 开盘 → 撮合（只能用开盘价与 T 日及以前的数据）
T+1 收盘       → 盯市、结算（当日买入转可卖）
```

四道闸：

| # | 位置 | 行为 |
| --- | --- | --- |
| 1 | `DataStore.from_rows` | 任一行的 `as_of` 日期晚于 `trade_date` → `FutureDataError` |
| 2 | `DataAccess.get/history/visible_codes` | 请求日期晚于绑定的 `as_of` → `FutureDataError` |
| 3 | `DataAccess.get_open` | 撮合专用视图：`close/high/low/pct_chg/turnover` 为 `None`，收盘派生的 `is_limit_up/down` 强制 `False` |
| 4 | `validate_signal_rows` | 信号的 `trade_date` 晚于决策日 → `FutureDataError`；`score` 越界 → `ValueError` |

`Matcher.execute` 另有一条硬断言：`exec_date <= order.signal_date` 直接抛
`RejectedError`（T+1 违规）。

## 2. 撮合规则

| 规则 | 实现 | 可配置 |
| --- | --- | --- |
| T+1 | 当日买入 `Position.available` 不增加，`settle()` 后转可卖；卖出超过 `available` 拒单 | 固定 |
| 涨停不可买 | 开盘价 `>= 涨停价 - 0.0051` 拒单（板别：主板 10%、创业板/科创板 20%、北交所 30%、主板 ST 5%） | `allow_limit_buy` / `limit_slippage_bps` |
| 跌停不可卖 | 开盘价 `<= 跌停价 + 0.0051` 拒单 | `allow_limit_sell` / `limit_slippage_bps` |
| 佣金 | 万 2.5，最低 5 元 | `FeeModel.commission_bps` / `min_commission` |
| 印花税 | 卖出千 1 | `stamp_duty_bps` |
| 过户费 | 万 0.1，双边 | `transfer_fee_bps` |
| 滑点 | 买入抬价、卖出压价，默认 5bps | `Matcher.slippage_bps` |
| 整手 | 买入向下取整到 100 股；卖出允许零股（清仓） | 固定 |
| 成交量约束 | 单笔不超过当日成交量 × 比例 | `max_participation` |

涨跌停按**开盘价**判定，不用 `stock_daily.is_limit_up/down`（后者由收盘价派生，属于
T 日收盘后才知道的信息，用于开盘撮合即为未来函数）。

## 3. 复权口径

`stock_daily` 的 OHLC 已是前复权（Baostock `adjustflag=2`），撮合与盯市直接用。
`adj_factor` 只做校验，`DataStore.validate_adj_factor(code)` 检查三条：

1. qfq 序列连续：`pre_close_t == close_{t-1}`（容差 0.0051 元）；
2. 原始价可还原：`close_t / adj_factor_t` 为 0.01 元整数倍；
3. 因子单调不减（前复权基准为最新日）。

M1 迁移段 `adj_factor` 为 NULL 时跳过第 2、3 条（不臆造）。实测 120 只全部通过。

## 4. 绩效指标

| 指标 | 公式 |
| --- | --- |
| 年化收益 | `(E_end/E_start)^(252/n) - 1` |
| 夏普 | `mean(r)/std(r) * sqrt(252)`，`rf=0`，`std<1e-12` 视为 0 |
| 最大回撤 | `max(1 - E_t / max_{s<=t} E_s)` |
| 胜率 | 已实现盈亏 > 0 的卖出笔数 / 总卖出笔数 |
| 盈亏比 | 平均盈利 / 平均亏损绝对值 |
| 换手 | **双边**成交额合计（买入 + 卖出）/ 平均净值；单边口径需除以 2（`turnover_side="two-sided"`） |

walkforward 的样本外指标：净值按窗口归一拼接后算年化/夏普/回撤；胜率与盈亏比汇总
全部样本外卖出；换手逐窗口算再取均值（归一化净值量纲不同，不能直接合并）。

## 5. CLI

```bash
# 单窗口（内置确定性动量轮换信号）
python -m engine.runner --signal demo_rotation --start 2021-01-04 --end 2026-12-04 \
    --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db

# 消费 B2 的信号表（CSV: code,trade_date,direction,score）
python -m engine.runner --signal-file signals.csv --start ... --end ... --db ...

# walkforward（默认 train 250 / test 60 / step 60；--lookbacks 是参数网格）
python -m engine.runner --signal demo_rotation --walkforward --lookbacks 10,20,40 ...
```

常用参数：`--cash`（默认 100 万）、`--top-n`（默认 5）、`--rebalance-every`（默认 20）、
`--slippage-bps`（默认 5）、`--out`（完整 JSON 落盘）。

stdout 一行 JSON，含 `metrics`、`trades`、`rejected`、`fingerprint`（日期+净值+成交的
sha256，用于可复现性比对）。退出码 0 正常、2 数据/参数错误。

## 6. 与模拟盘共用的接口约定

模拟盘（B4）应复用同一组对象，不要另写撮合：

```python
from engine.data import DataStore
from engine.matcher import FeeModel, Matcher, Order
from engine.portfolio import Portfolio

store = DataStore.from_db(db_path, start, end)
access = store.access(today)                 # as_of = today
pf = Portfolio(initial_cash=1_000_000)
matcher = Matcher(fees=FeeModel(), slippage_bps=5)

fills = matcher.execute(orders, today, access, pf)
pf.settle()                                   # 收盘后
```

约定：

- 订单用 `Order(code, side, qty, signal_date)`；模拟盘 `signal_date` 填下单日。
- 撮合只接受 `exec_date > signal_date`，模拟盘用同一断言防止当日回买。
- 账本状态以 `Portfolio.snapshot()` 为准，可直接落 `paper_account/paper_position`。
- 费用/滑点/涨跌停规则只在 `matcher.py` / `limits.py` 里实现一份，模拟盘不得复制。
- `Portfolio.freeze_cash/release_cash` 供模拟盘预挂单冻结，回测不使用。

## 7. 信号回测（T7）

`signals/`（B2）与 `engine/`（B3）的接口不同，用 `engine/signal_adapter.py` 适配，
**不改 `signals/**`**：

| signals 侧 | engine 侧 |
| --- | --- |
| `Signal.run(view, date, params)` | `SignalSource.generate(access, date)` |
| `MarketView`（SQLite，as_of 硬约束） | `StoreView`（内存 `DataStore`，同语义） |
| `SignalResult` | `SignalRow`（`trade_date` 取决策日） |

`engine/cohort.py` 实现「信号日建仓、持有 H 个交易日」的队列回测：

```
T 收盘生成信号 → T+1 开盘等权买入 → T+1+H 开盘整批卖出
预算 = 当日收盘净值 / H，稳态最多 H 个队列在场
```

`python -m engine.report --db <quant.db> --out-json run.json [--out-md report.md]`
跑完整套（两个信号 × min_streak 2/3/4 × 持有 5/20 日 + 等权基准），
输出含每组的指标、指纹与 `content_hash`，两次运行的 hash 相同即逐位可复现。

报告见 `engine/docs/backtest-report.md`。

## 9. 结论可信度方法论

`engine.report.run_suite()` 现在除了指标，还会生成 `payload["evidence"]`：

- **多重检验**：对报告里全部配置（主表 + ST 对照）的日超额收益做双侧 HAC t 检验，
  同时给 Bonferroni 与 Benjamini-Hochberg 校正 p 值，并显式输出测试数 `N`、
  `alpha` 与 `expected_false_positives = N*alpha`。
- **稳健性**：每个信号的代表配置做参数 ±20% 单参数扰动、分年、移动起点、
  随机 80% 股票池 bootstrap、随机 5 股 Monte Carlo 基准。
- **成本**：滑点 0/5/10/20bps × 佣金 1×/2×，输出死亡成本。
- **可信度**：样本/显著性/稳健性各 0-3 分，合计 0-9，评级低/中/高。

随机基准与 bootstrap 的 seed 固定为 `EVIDENCE_SEED` 并写入 JSON/Markdown；
同一数据快照两次运行，分布与 `content_hash` 都应逐位一致。

结论判定规则：只有「BH 校正后显著为正 + 参数稳健 + 随机基准百分位 ≥95% +
成本后仍为正 + 随机 80% 股票池 ≥95% 为正」同时成立，才可判为推翻原结论；
否则为「原结论更强」或「方向混杂」。报告开头必须先列多重检验与前视两项排除检查。

## 8. 已知边界

- 数据仍在回填：2023-07-20 起才有全市场日线（~5000 只），涨停池 2023-07-10 起
  但早期每日仅 1~26 行，**报告结论不具备统计意义**，只用于验证链路可复现。
- 停牌日无行情 → 订单拒单，不做跨停牌的补单重试。
- 不做盘中撮合、不做部分成交队列，按开盘价一次全额成交（受成交量比例约束）。
- 信号当日为空不等同清仓：无信号时保持现有持仓。
