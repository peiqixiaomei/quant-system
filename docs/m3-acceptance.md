# M3 模拟盘验收记录（T9 账本内核 + T10 组合风控）

- 验收基线：master `b7123aa`（2026-12-06）
- 范围：`paper/`（T9）、`risk/`（T10）、`backend/app/risk_api.py` 接线、`contracts/db-schema.sql` 三表
- 方式：只读代码 + 跑测试 + 口径复核，**未改动任何业务代码**

## 结论总览

| # | 验收项 | 结论 | 遗留问题 |
| --- | --- | --- | --- |
| 1 | 撮合不复制 | 通过 | — |
| 2 | 账本口径 | 实现与契约一致，**文档 `docs/paper-ledger.md` 已过期** | D1、D2 |
| 3 | 风控闸门 | 通过（影子模式止损标记缺失） | D3 |
| 4 | 表结构一致 | 通过 | D4 |
| 5 | 证据 | 通过 | — |

## 1. 撮合不复制

**结论：通过。`paper/` 不存在第二套撮合实现。**

逐文件复用点：

| 文件 | 复用内容 | 位置 |
| --- | --- | --- |
| `paper/broker.py` | `engine.matcher.Matcher` / `Order` / `Fill` / `FeeModel` | `broker.py:18` |
| `paper/broker.py` | `engine.portfolio.Portfolio` / `Position` | `broker.py:19` |
| `paper/broker.py` | `engine.data.DataAccess`（开盘视图 `get_open`） | `broker.py:17,147` |
| `paper/broker.py` | 实际撮合调用 `self.matcher.execute(...)` | `broker.py:147` |
| `paper/ledger.py` | `engine.matcher.FeeModel`，费用只做重算不复制规则 | `ledger.py:30,51-54` |
| `paper/demo.py` | 同上 `Matcher`/`FeeModel` | `demo.py:15,60` |
| `risk/gate.py` | `engine.portfolio.Portfolio` / `Position`（工作组合） | `gate.py:21` |

`paper/` 内检索「滑点 / 涨停价 / 跌停价 / 整手 / 开盘价撮合」仅命中注释与 `Matcher` 构造，
无任何自行实现的定价、涨跌停判定、整手取整或费用公式。涨跌停复用
`engine.limits.open_limit_status`（经 `Matcher._match_one` → `engine/matcher.py:133`），
T+1 由 `Portfolio.available` 强制（`engine/portfolio.py:91-95`），防前视由
`DataAccess.get_open` 把 `close/high/low` 置 `None`（`engine/data.py:211-229`）与
`Matcher` 的 `exec_date > signal_date` 断言（`engine/matcher.py:128-131`）共同保证。

唯一可视为「搬运逻辑」的是 `broker.py:144` 按 `side` 重排 `pairs` 以对齐
`Matcher.execute` 内部的同序排序（`engine/matcher.py:112`）。它不是撮合规则复制，
但两处排序键重复、依赖 `zip(pairs, fills)` 一一对应；若 `Matcher` 排序策略变化会静默错位。
记录为 D5（低）。

## 2. 账本口径

### 2.1 字段语义（代码与契约一致）

`paper/ledger.py:10-20` 与 `contracts/db-schema.sql:93-103` 的口径：

| 字段 | pending | filled |
| --- | --- | --- |
| `order_date` | 决策日（`submit_order` 写入，永不改写） | 决策日 |
| `fill_date` | `NULL` | 成交日 |
| `price` | 委托价（不参与撮合定价） | 成交价（滑点后，全精度） |
| `qty` | 委托数量 | 实际成交量（可缩量） |
| `status` | `pending` | `filled` / `rejected` |

核对：`submit_order` 写 `status='pending'`、`fill_date=NULL`（`ledger.py:103-108`）；
`fill_order` 改写 `status='filled', qty=实际量, price=成交价, fill_date`（`ledger.py:212-216`）；
`reject_order` 只改 `status='rejected'`（`ledger.py:232-234`）。`pending_orders` 用
`order_date < exec_date` 取 T+1 待成交（`ledger.py:120-129`），不使用会被改写的成交日列。

### 2.2 费用确定性重算

`FeeModel` 默认值与文档口径逐项一致（`engine/matcher.py:33-56`）：

| 项 | 文档 | 实现 |
| --- | --- | --- |
| 佣金 | 万 2.5，最低 5 元 | `commission_bps=2.5`，`min_commission=5.0` |
| 印花税 | 千 1，仅卖出 | `stamp_duty_bps=10.0`，`side=="sell"` 才计 |
| 过户费 | 万 0.1，双边 | `transfer_fee_bps=0.1`，买卖均计 |

费用不落库：`fill_order` 用 `_fee_amount` 由成交额重算/采用 matcher breakdown
（`ledger.py:166,421-428`），`pnl` 重放时再次重算（`ledger.py:326`），`verify` 独立重算
（`verify.py:125,137`）。三处同源于 `FeeModel`，口径自洽。

### 2.3 P·L 口径

文档第 36-44 行与实现一致：持仓市值=数量×收盘（`ledger.py:381`）、浮动=(收盘−成本)×数量
（`ledger.py:382`）、已实现按 FIFO（`ledger.py:334-344`）、总资产=现金+市值
（`ledger.py:396`）、缺收盘价退回收盘=成本并列入 `missing_closes`（`ledger.py:377-379`）、
金额取分、成交价全精度（`ledger.py:211`）。单测手算覆盖：`tests/paper/test_ledger.py:12-134`。

### 2.4 遗留问题

- **D1（文档过期，中）**：`docs/paper-ledger.md:14`、`:27`、`:28` 仍写
  `paper_order.trade_date`，而契约 v0.8 已拆为 `order_date` / `fill_date`（见
  `contracts/db-schema.sql:4-9,93-99` 与 `paper/migrations.py`）。文档表格本身语义
  （pending=委托日、filled=成交日）正确，但列名指向已不存在的字段，需更新为
  `order_date` / `fill_date` 两列。
- **D2（费用模型耦合，中）**：`Ledger` 与 `Broker` 各自持有 `FeeModel`。若调用方用非默认
  费率的 `Matcher` 构造 `Broker`，`fill_order` 按 matcher 费率扣现金，而 `pnl`/`verify`
  重放固定用 `Ledger.fees`（默认费率），导致现金重放对不上。已复现：Broker 用
  `commission_bps=10` 时账本现金 `89989.90`、verify 重放 `89994.90`，差 5.00。
  默认构造（`Broker()` / `Ledger()`）一致，不影响现有测试。建议 `Ledger` 从 matcher
  注入同一 `FeeModel`，或在 `fill_order` 落一份费率指纹。

## 3. 风控闸门

**结论：通过。** 阈值来源单一、决策门顺序明确、影子模式不写库。

- 阈值来源：`RiskConfig`（`risk/rules.py:13-19`）默认 20% / 100% / 15% / 10%；
  唯一开关来源是 JSON 文件（`risk/config.py:33-37,79-100`），`QUANT_RISK_CONFIG` 优先，
  否则 `data/risk_config.json`；文件缺失/非法回退 `enabled=False` 影子模式。
- 规则声明：`RULES` 四条，`RiskRuleSpec.validate()` 在导入时自校验（`rules.py:67-107`）。
- 决策门：`check_order`（`rules.py:233-308`）先判单票集中度、总仓位、回撤熔断，
  任一触发即拒单；止损只置 `rule_id="stop_loss"` 且放行（由调用方决定强平）；
  容差比较 `>`，恰好等于阈值不触发（`EPS=1e-9`）。
- 下单闸门：`evaluate_orders`（`gate.py:121-176`）按**委托日** `order_date` 再筛一次
  （`gate.py:109-118,140-141`），`enabled=True` 时调用 `Ledger.reject_order`；
  `enabled=False` 时不写库、用 `enabled=True` 配置重算写入 `shadow_rejections`。
- 接线：`Broker.settle` 每次重新 `load_config()` 后调 `evaluate_orders`
  （`broker.py:110-129`）；后端 `PUT /risk/config` 写同一文件（`risk_api.py:83-99`），
  `GET /risk/status` 附账户级 `check_portfolio`（`risk_api.py:119-154`）。改文件/调接口立即生效。
- 回撤高点：`estimate_high_water` 窗口严格 `d < exec_date`，不含执行日收盘
  （`risk/equity.py:79-101`），防未来函数；重建不出返回 `None`、规则 `applicable=False`。

### 遗留问题

- **D3（影子模式止损标记缺失，中）**：`gate.py:130` 的注释称「两种模式下
  `rule_id=="stop_loss"` 且放行的决策都写入 `stop_loss_flags`」，但影子模式下
  `check_order` 返回 `_disabled()`，`rule_id` 恒为 `None`（`rules.py:229-230,299-300`），
  该分支永不命中。已复现：同一笔亏损卖单，`enabled=True` 时 `stop_loss_flags=1`，
  `enabled=False` 时 `stop_loss_flags=0`。即影子模式无法观察止损命中，与注释不符。
- **D4（业务库被灌入行情表，低）**：`paper/store.py:37` 直接 `executescript` 整个
  `contracts/db-schema.sql`，而该文件同时声明 `stock_daily` / `sector_daily` 等行情表
  （`db-schema.sql:14-77`）。实测业务库建出 13 张表，含全部行情表，与
  `paper/store.py:1-5`「业务库只放业务表」的说明不符。不影响 paper_* 三表，但属契约卫生问题。
- **D5（撮合排序键重复，低）**：见第 1 节，`broker.py:144` 与 `engine/matcher.py:112`
  两处独立维护同一排序规则，靠 `zip` 对齐，存在静默错位风险。

## 4. 表结构一致

**结论：通过。三表字段、类型、约束与 `contracts/db-schema.sql` 完全一致，无私有表。**

实测 `PRAGMA table_info`（由 `paper/store.py` 执行契约建表后）：

```
paper_account   account_id TEXT PK, name TEXT, cash REAL, created_at TIMESTAMP
paper_order     order_id TEXT PK, account_id TEXT, code TEXT, side TEXT,
                qty INTEGER, price REAL, status TEXT, order_date DATE,
                fill_date DATE, created_at TIMESTAMP
paper_position  account_id TEXT, code TEXT, qty INTEGER, avg_cost REAL,
                PRIMARY KEY(account_id, code)
```

与 `db-schema.sql:90-103` 逐字段一致；`paper_position` 复合主键一致。
`paper/` 内无 `CREATE TABLE` 持久表；`paper/migrations.py:27-33` 的
`paper_order_new` 是迁移期临时表，迁移后 `RENAME TO paper_order`（`migrations.py:89-90`），
不新增持久表。契约版本未改动。

## 5. 证据

### 单测

```
$ python -m pytest tests/paper tests/risk -q
45 passed

$ python -m pytest tests/paper tests/risk tests/backend/test_risk_api.py tests/backend/test_paper_api.py -q
68 passed

$ python -m pytest tests -q
971 passed, 1 warning
```

分文件：`tests/paper` 26（broker 7 / broker_risk 7 / ledger 9 / migrations 3）；
`tests/risk` 19（equity 3 / gate 5 / rules 11）；`tests/backend` 风控 7 + 模拟盘 13。

### 端到端演示（真实行情库只读，业务库临时文件）

```
$ python -m paper.demo --market-db <quant.db> --business-db <tmp>/paper-demo.db
# 建账户 → T 日下单 → T+1 开盘成交 → 收盘估值 → 卖出 → P·L → 校验
账本校验 account=acc_... PASS
  [ok] 账户存在
  [ok] 现金 + 市值 = 总资产: 99779.13 + 0.00 = 99779.13（差 0.0000）
  [ok] 持仓 = 成交净额: 一致
  [ok] 每笔成交可对上持仓变动: 2 笔已成交
  [ok] 成交字段合法: 全部合法
  [ok] 现金重放: 重放=99779.13 账本=99779.13（差 0.0000）
```

### 口径复核复现（遗留问题证据）

- D2：`Broker(Matcher(fees=FeeModel(commission_bps=10)))` 下单后，
  `ledger.cash=89989.90`，`verify` 现金重放 `89994.90`，差 5.00 → FAIL。
- D3：同一亏损卖单，`RiskConfig(enabled=True)` 下 `stop_loss_flags=1`；
  `enabled=False` 下 `stop_loss_flags=0`。
- D1：`docs/paper-ledger.md` 中 `trade_date` 在实现里已不存在（实测列名
  `order_date` / `fill_date`）。

## 6. 未覆盖 / 后续建议

- D1 建议随本次验收文档一并修正 `docs/paper-ledger.md` 的列名。
- D2/D3 属实现缺陷，按约束未修复，是否修复由架构指挥决定。
- 未在真实 `data/paper.db` 上跑 `paper.verify`（仓库无该库、且约束禁止写 canonical 库）；
  端到端链路已用临时库验证。
