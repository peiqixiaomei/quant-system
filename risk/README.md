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
from risk.gate import gate_orders

config = RiskConfig()                      # enabled=False，默认关闭
decision = check_order(order, portfolio, config, high_water=None)
decisions = check_portfolio(portfolio, high_water, config)
```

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

## 与 paper 串接

```python
rejected = gate_orders(ledger, account_id, exec_date, config,
                       portfolio=None, high_water=None)
result = broker.settle(account_id, exec_date, access)   # Broker.settle 不变
```

- `gate_orders` 在 `Broker.settle` 之前过滤 `exec_date` 前待成交委托；被拒订单调用
  `Ledger.reject_order(order_id, reason)` 写 `status='rejected'`，不新建表、不改契约。
- `paper_order` 没有拒单原因字段（G13），因此原因只通过返回的被拒清单携带，由调用方
  展示或记录，不塞数据库。
- 四参数调用保持兼容；`portfolio` / `high_water` 是可选仅关键字参数，不改变默认行为。
- 未注入 `portfolio` 时，闸门用待成交委托价作标记价、其余持仓退回 `avg_cost` 估值，
  仅是下单前近似，不是真实权益。

## high_water 与权益重建

`paper_account.cash` 只有当前现金，契约无 `initial_cash`、无历史权益序列。`high_water`
必须由调用方传入，或通过 `risk.equity.equity_series(ledger, account_id, dates, access)`
重建。

**重建不是真实历史权益**：`paper_position` 只存当前持仓，`equity_series` 只能按
「当前持仓 + 历史收盘价」倒推（现金固定为当前现金）。期间买卖、已实现盈亏与费用
不会还原，持仓与今天不同时序列会偏差。报告与下游展示必须标注这一限制，不得当作
真实业绩曲线。缺 `high_water` 时回撤规则跳过（`applicable=False`），不臆造高点。
