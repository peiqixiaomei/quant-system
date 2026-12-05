# 模拟盘账本内核（T16 / B4 · M3）

代码：`paper/`（`ledger.py` / `broker.py` / `verify.py` / `store.py` / `demo.py`）。
表：`contracts/db-schema.sql` 的 `paper_account` / `paper_order` / `paper_position`，**不私建表**。
撮合：**完全复用** `engine.matcher.Matcher` / `engine.portfolio.Portfolio` /
`engine.limits` / `engine.data.DataAccess`，`paper/` 不复制任何撮合规则。

## 1. 账本口径

### 表与字段语义（契约无成交列，故约定如下）

| 字段 | pending | filled |
| --- | --- | --- |
| `paper_order.trade_date` | 委托日（决策日） | **成交日** |
| `paper_order.price` | 委托价（仅记录，不参与撮合定价） | **成交价**（滑点后，全精度） |
| `paper_order.qty` | 委托数量 | **实际成交量**（撮合可能缩量） |
| `paper_order.status` | `pending` | `filled` / `rejected` |

- 费用不落库：按 `engine.matcher.FeeModel` 从成交额**确定性重算**（佣金万 2.5 最低 5 元、
  卖出印花税千 1、过户费万 0.1 双边）。
- 拒单原因不落库（契约无字段），由 `Broker.settle()` 的返回值携带。
- `paper_account.cash` 只存**当前现金**；契约无 `initial_cash` 列，现金重放校验需调用方
  传入初始资金。

### 撮合与 T+1

- 下单：`Ledger.submit_order(...)` → `status=pending`，`trade_date=决策日`。
- 撮合：`Broker.settle(account_id, exec_date, access)` 只取 `trade_date < exec_date` 的
  待成交委托，交给 `Matcher.execute(orders, exec_date, access, portfolio)`。
- 撮合前把持仓装入 `Portfolio`，`available = 持仓 - 当日已买入`，落实 T+1。
- 成交价 = **T+1 开盘价 ×(1 ± 滑点)**。`DataAccess.get_open` 把 `close/high/low` 置 None、
  收盘派生的涨跌停标记置 False，从源头杜绝用当日收盘撮合。
- `Matcher` 硬断言 `exec_date > signal_date`，T 日委托不可能 T 日成交。
- 涨跌停/停牌拒单复用 `engine.limits.open_limit_status`（按开盘价判定）。

### P·L 口径

- **持仓市值** = 数量 × 当日收盘价（`stock_daily.close`，前复权）。
- **浮动盈亏** = (收盘 − 成本) × 数量；成本 `paper_position.avg_cost` **含买入费用**。
- **已实现盈亏** = 卖出净额 − 卖出部分成本，成本按**先进先出（FIFO）**，费用含在成本/净额里。
- **总资产** = 现金 + 持仓市值；**总盈亏** = 已实现 + 浮动。
- 缺收盘价的持仓退回收盘=成本（不臆造行情），并在 `pnl()["missing_closes"]` 列出。

金额一律按分（2 位小数）取整；成交价全精度存储，避免「分位取整 × 数量」导致现金重放偏差。

## 2. 自洽校验 `paper/verify.py`

| 校验 | 说明 |
| --- | --- |
| 现金 + 持仓市值 = 总资产 | 误差 < 0.01 |
| 持仓 = 成交净额 | 逐票 买量 − 卖量 = `paper_position.qty` |
| 每笔成交可对上持仓变动 | 重放成交无卖超 |
| 成交字段合法 | qty/price 为正、side 合法、费用可重算 |
| 现金重放 | `初始资金 + Σ(卖出净额) − Σ(买入总额) = 当前现金`（需传 `initial_cash`） |

```bash
python -m paper.verify --db data/paper.db --account acc_xxx --as-of 2026-12-04 \
  --market-db C:/Users/qiaozhilaoge/orca/quant-data/quant.db --initial-cash 100000
```

## 3. 端到端演示

```bash
python -m paper.demo --market-db <quant.db> --business-db /tmp/paper-demo.db
```

建账户 → 下单 → T+1 开盘成交 → 持仓/收盘估值 → 卖出 → P·L → 自洽校验，一次跑完。

## 4. 后端接口

- `GET /paper/accounts/{id}/orders`：返回 `{account, orders, trades, positions}`；
  账户不存在 → 404。业务库路径 `QUANT_BUSINESS_DB`（默认 `data/paper.db`）。
- `POST /backtest/runs` + `GET /backtest/runs/{runId}`：**只接受已算好的 metrics 落库**，
  不真跑回测（见 `backend/README.md` 的选择理由）。

## 5. 测试

```bash
pytest tests/paper -q     # 账本/撮合/拒单/T+1/资金不足/P·L/防前视
pytest tests/backend -q   # 契约接口
pytest tests -q           # 全量
```
