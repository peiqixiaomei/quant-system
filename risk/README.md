# risk —— 组合风控（仓位 / 回撤 / 止损）

纯函数风控规则 + 下单闸门。不读库、不写库、无全局状态；所有输入由调用方传入。

## 规则

| id | 条件 | 动作 | 默认阈值 |
| --- | --- | --- | --- |
| `max_single_position` | 单票市值 / 权益 > limit | 拒单 | 20% |
| `max_gross_exposure` | 建仓后总市值 / 权益 > limit | 拒单 | 100% |
| `max_drawdown_halt` | 权益从滚动高点回撤 > limit | 停开仓，允许平仓 | 15% |
| `stop_loss` | 单票浮亏 / 成本 > limit | 标记强平信号，由调用方决定 | 10% |

**20% / 100% / 15% / 10% 是初始值，待回测与实盘数据调参，不是经过验证的最优参数。**

判定用容差比较，恰好等于阈值不触发（`>` 而非 `>=`）。拒单 `reason` 同时包含实际值
与阈值，`checks` 返回全部四条规则的逐条结果供审计。

## 接口

```python
from risk.rules import RiskConfig, check_order, check_portfolio
from risk.gate import gate_orders, evaluate_orders
from risk.config import load_config, save_config
from risk.equity import estimate_high_water

config = load_config()                     # 配置文件；缺省 enabled=False 影子模式
decision = check_order(order, portfolio, config, high_water=None)
decisions = check_portfolio(portfolio, high_water, config)
gate = evaluate_orders(ledger, account_id, exec_date, config)
high_water = estimate_high_water(ledger, account_id, exec_date, access)
```

- `evaluate_orders` 返回 `GateEvaluation`：`rejected`、`shadow_rejections`、
  `stop_loss_flags`、`decisions`。`gate_orders` 等价于 `evaluate_orders(...).rejected`。

- `RiskConfig`：`max_single_position=0.20`、`max_gross_exposure=1.00`、
  `max_drawdown_halt=0.15`、`stop_loss=0.10`、`enabled=False`。
- `check_order(order, portfolio, config, *, high_water=None)`：买入按建仓后仓位评估；
  卖出/减仓只做止损标记，不受单票/总仓位/回撤熔断限制。
- `check_portfolio(portfolio, high_water, config)`：组合级检查，返回触发规则的决策；
  无触发时返回一条 `allowed=True` 的决策。
- `max_drawdown_halt` 只拦**新开仓**，平仓与减仓放行；卖出触发 `stop_loss` 时
  `allowed=True`、`rule_id="stop_loss"`，是否强平由调用方决定。

## 影子模式

`enabled=False` 时一律 `allowed=True`，但 `checks` 仍逐条计算并返回，便于在不改变
交易行为的前提下观察规则会触发哪些单。`gate_orders` 在影子模式下不调用
`reject_order`、不写库。

## 配置来源

- `RiskConfig` 的**唯一开关来源**是 JSON 配置文件：`QUANT_RISK_CONFIG` 环境变量
  指定的路径，否则默认 `data/risk_config.json`。
- `risk.config.load_config()` 在文件不存在时返回 `RiskConfig()`（`enabled=False`，
  影子模式）；JSON 非法或字段非法时记 warning 并回退默认值，不崩溃。
- `risk.config.save_config()` 原子写入（`.tmp` + `os.replace`）；后端
  `PUT /risk/config` 写同一文件。
- `Broker` 每次 `settle` 前重新 `load_config()`，所以改文件或调接口**立即生效**。
- 20% / 100% / 15% / 10% 仍是初始未调参默认值。

## 与 paper 串接

```python
broker = Broker(ledger)                      # 每次 settle 读配置文件
result = broker.settle(account_id, exec_date, access)   # 风控已内置

# 或固定一份配置（测试/回放用），并显式给 high_water
broker = Broker(ledger, risk_config=RiskConfig(enabled=True))
result = broker.settle(account_id, exec_date, access, high_water=120_000.0)
```

- `Broker.settle` 在取 `pending_orders` 之后、构造 `Order`/调用 `Matcher.execute`
  之前调用 `evaluate_orders(...)`；被拒订单不再进入撮合，其明细同时进入
  `SettleResult.risk_rejected` 与 `SettleResult.rejected`（复用现有拒单机制，
  不新建表、不改契约）。
- `SettleResult` 新增 `risk_enabled` / `risk_shadow` / `risk_rejected` /
  `shadow_rejections` / `stop_loss_flags` / `risk_decisions`。`to_dict()` 仅在
  有风控活动时追加 `"risk"` 块；默认关闭且无规则命中时输出与之前完全一致。
- 闸门按**委托日**判定：`risk.gate.order_date(row)` 优先读 `order_date`（契约 v0.5
  起），旧库回退 `trade_date`。`paper_order.trade_date` 在成交后会被改写成成交日，
  不能用来判断一笔委托是否属于 `exec_date` 之前。
- `paper_order` 没有拒单原因字段（G13），因此原因只通过返回值携带，不塞数据库。
- `gate_orders` 四参数调用保持兼容；`portfolio` / `high_water` 是可选仅关键字参数。
- 未注入 `portfolio` 时，闸门用待成交委托价作标记价、其余持仓退回 `avg_cost` 估值，
  仅是下单前近似，不是真实权益。

## high_water 与权益重建

`paper_account.cash` 只有当前现金，契约无 `initial_cash`、无历史权益序列。`high_water`
必须由调用方传入，或通过 `risk.equity.estimate_high_water(ledger, account_id, exec_date,
access)` 重建（取 `access.store.dates` 中**严格早于** `exec_date` 的最近 250 个交易日，
调用 `equity_series` + `high_water_mark`）。

**不含执行日当日收盘**：`Broker.settle` 是开盘撮合，`exec_date` 当天收盘价尚不可知；
窗口用 `d < exec_date`，包含当日收盘即未来函数。

**重建不是真实历史权益**：`paper_position` 只存当前持仓，`equity_series` 只能按
「当前持仓 + 历史收盘价」倒推（现金固定为当前现金）。期间买卖、已实现盈亏与费用
不会还原，持仓与今天不同时序列会偏差。报告与下游展示必须标注这一限制，不得当作
真实业绩曲线。缺 `high_water` 时回撤规则跳过（`applicable=False`），不臆造高点。
