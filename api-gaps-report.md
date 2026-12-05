# 后端接口五项缺口 · 交付报告

PR: https://github.com/peiqixiaomei/quant-system/pull/17
Branch: `feat/backend-api-gaps`
Head：`36e84c7`（rebase 到 master `b1173c7` 后）。关键 commits：`ba276cf`（实现/契约/迁移/测试）、
`f7e698f`（DDL/数据字典同步）、`ad3a389`（/pnl 按估值日重放 + FIFO 口径返工）、
`125cb0a`（契约并入 v0.8.0）、`50f3213`（DDL/字典改记 v0.8）、
`36e84c7`（版本链对齐 + 16 个路由操作全覆盖的契约测试）。
CI: `test (3.11)` pass、`test (3.12)` pass，PR MERGEABLE；本地 `pytest` 802 passed
（master `b1173c7` 基线 772）；`ruff check .` 通过。

## 1. GET /paper/accounts/{id}/pnl
改动：`backend/app/main.py`、`backend/app/business.py`、`backend/app/db.py`、`paper/ledger.py`（仅日期相关）、`tests/backend/test_paper_api.py`。

- 估值日：`date` 可选；缺省取 `stock_daily` 最大 `trade_date`。
- 持仓收盘价：每只 code 取 **不晚于估值日** 的最近 `close`；缺价持仓按成本估值并在 `missing_closes` 列出，不臆造。
- **按估值日重放**：以现金流反推的 `initial_cash` 为起点，只重放 `fill_date <= date` 的 filled 成交，
  得到该日现金、FIFO 剩余批次与已实现；估值日之后的成交不进入结果。
- 成本口径统一 **FIFO**：`realized_pnl` 来自同一批成交的 FIFO 重放，`unrealized_pnl = Σ(qty×close − FIFO 剩余成本)`，
  不再用「总资产 − 本金 − 浮动」残差反推，恒等式由构造保证。
- `positions[].avg_cost` 是 FIFO 剩余批次加权单位成本，新增 `cost_basis`（FIFO 剩余总成本），
  `unrealized_pnl = qty×close − cost_basis`。
- 本金：`initial_cash = 当前现金 + Σ买入(成交额+费用) − Σ卖出(成交额−费用)`，费用用 `FeeModel` 确定性重算。
- 总收益率：`total_assets / initial_cash − 1`，保留 6 位小数。
- 未知账户 404；空仓账户 200 且各金额 0；`date` 非法 422；行情库空 503。

### /pnl 真实账本对账
以下全部用真实 `Ledger` 成交（`submit_order` → `fill_order`，费用由 `FeeModel` 重算），不 mock 金额；
收盘价通过 `db.latest_closes` 注入。先用 `SQL` 核对账本，再调接口比对。

#### 场景一：跨估值日（1 月买入、2 月卖出，查 1 月）
账户本金 100000。成交明细（`paper_order`，status='filled'）：

| code | side | qty | price | order_date | fill_date |
| --- | --- | --- | --- | --- | --- |
| 600000.SH | buy | 1000 | 10.00 | 2024-01-02 | 2024-01-03 |
| 600000.SH | sell | 1000 | 20.00 | 2024-02-01 | 2024-02-02 |

手算（`date=2024-01-05`，收盘 15.00）：
```
买入费用 = max(10000×2.5/1e4, 5) + 10000×0.1/1e4 = 5.00 + 0.10 = 5.10
现金     = 100000 − 10000 − 5.10 = 89994.90        （02-02 卖出不参与）
市值     = 1000 × 15.00 = 15000
FIFO 成本 = 10000 + 5.10 = 10005.10
浮动     = 15000 − 10005.10 = 4994.90
已实现   = 0（估值日前无卖出）
总资产   = 89994.90 + 15000 = 104994.90
```
接口返回：`cash=89994.9, market_value=15000, realized_pnl=0, unrealized_pnl=4994.9, total_assets=104994.9`，
`positions=[{qty:1000, avg_cost:10.0051, cost_basis:10005.1, unrealized_pnl:4994.9}]`。
修复前该接口返回 `cash=109969.7, market_value=0, realized_pnl=9969.7`（把 02-02 卖出算进了 01-05）。

#### 场景二：多批次 FIFO（100@10 / 100@20 / 卖 100@15）
账户本金 100000。成交明细：

| code | side | qty | price | order_date | fill_date | 费用 |
| --- | --- | --- | --- | --- | --- | --- |
| 600000.SH | buy | 100 | 10.00 | 2024-01-02 | 2024-01-03 | 5.01 |
| 600000.SH | buy | 100 | 20.00 | 2024-01-04 | 2024-01-05 | 5.02 |
| 600000.SH | sell | 100 | 15.00 | 2024-01-08 | 2024-01-09 | 6.51 |

（费用 = max(成交额×2.5/1e4, 5) + 成交额×0.1/1e4 + 卖出印花税 成交额×10/1e4，逐项取分。）

手算（`date=2024-01-10`，收盘 15.00）：
```
现金     = 100000 − (1000+5.01) − (2000+5.02) + (1500−6.51) = 98483.46
FIFO：卖出 100 股来自 10 元批次，成本 1005.01
已实现   = (1500−6.51) − 1005.01 = 488.48
剩余批次 = 100@(2000+5.02)/100 = 20.0502，成本 2005.02
市值     = 100 × 15 = 1500
浮动     = 1500 − 2005.02 = −505.02
总资产   = 98483.46 + 1500 = 99983.46
恒等式   = 488.48 + (−505.02) = −16.54 = 99983.46 − 100000 ✓
```
接口返回：`realized_pnl=488.48, unrealized_pnl=-505.02, total_assets=99983.46, initial_cash=100000`，
`positions=[{avg_cost:20.0502, cost_basis:2005.02, unrealized_pnl:-505.02}]`，与 `ledger.fifo_realized()=488.48` 一致。
修复前 `realized_pnl=-11.53`、`unrealized_pnl=-5.01`（移动加权平均口径），恒等式差 500.01。

估值日 = 最新成交日（2024-01-09）时，接口 `cash=98483.46`、持仓与 `ledger.cash()`/`ledger.positions()` 当前状态逐项一致。
单测：`tests/paper/test_ledger.py` 4 个新用例 + `tests/backend/test_paper_api.py` 3 个新用例（均为真实 Ledger 成交）。

#### 补充：原演示账户（真实 `data/paper.db` 副本 + `quant-data/quant.db`）

账户 A `acc_13e515...`：买 1000@10.48524（费用 5.10），卖 1000@10.284855（费用 15.38）。
```
买入成本 = round(1000×10.48524,2)+5.10 = 10485.24+5.10 = 10490.34
卖出净额 = round(1000×10.284855,2)−15.38 = 10284.85−15.38 = 10269.47
已实现   = 10269.47−10490.34 = -220.87
现金     = 100000−10490.34+10269.47 = 99779.13
总资产   = 99779.13（空仓）
收益率   = 99779.13/100000−1 = -0.002209
```
接口：`cash=99779.13, market_value=0, realized_pnl=-220.87, total_pnl=-220.87, initial_cash=100000, total_return=-0.002209`。

账户 B `acc_e53de9...`：买 2000@10.68534（费用 5.55），买 3000@12.456225（费用 9.71）。
```
成本1 = 21370.68+5.55 = 21376.23；单位成本 10.688115
成本2 = 37368.68+9.71 = 37378.39；单位成本 12.4594633
现金   = 200000−21376.23−37378.39 = 141245.38（接口 141245.39，差 0.01 为库里 cash 已按分独立取整）
市值   = 2000×10.41 + 3000×12.19 = 20820 + 36570 = 57390
浮动   = (10.41−10.688115)×2000 + (12.19−12.4594633)×3000 = -556.23 + -808.39 ≈ -1364.62
总资产 = 141245.39+57390 = 198635.39
收益率 = 198635.39/200000−1 = -0.006823
```
接口：`cash=141245.39, market_value=57390, unrealized_pnl=-1364.61, total_pnl=-1364.61, initial_cash=200000, total_return=-0.006823`。两项数字与账本手算一致（≤0.01 分位取整差）。

## 2. GET /market/latest-trade-date
改动：`backend/app/db.py`、`backend/app/main.py`、`tests/backend/test_market_api.py`。

返回 `{trade_date, has_data, is_closed, as_of, source}`：
- `trade_date = MAX(stock_daily.trade_date)`；库空 `trade_date=null, has_data=false`，HTTP 200。
- `as_of = MAX(as_of)`（该交易日）；`is_closed = as_of 的时刻 >= 15:00:00`，沿用仓库 `data/quality/checks/as_of.py` 的 15:00 收盘口径；无 as_of 为 false。
- 真实库验证：`trade_date=2026-12-04, is_closed=true, as_of=2026-12-04 15:30:00`。
- 单测覆盖：15:30 已收盘、14:59:59 未收盘、空库、真实 DuckDB 路径。

## 3. GET /market/daily 分页
改动：`backend/app/db.py`、`backend/app/main.py`、`tests/backend/test_market_api.py`。

- `limit`（1..10000）、`offset`（>=0），响应新增 `total`、`limit`、`offset`。
- 向后兼容：不传 limit 时不分页，返回区间全部行，`limit=null, offset=0`；只传 offset 时 limit 默认 10000。
- 排序固定 `trade_date ASC, code ASC`，跨页稳定。
- 无数据仍 404；页码超过末尾返回 200 + 空 rows（total 仍为真实总数）。
- 单测覆盖默认全量、limit+offset、仅 offset、越界、未知 code、total。

## 4. openapi v0.8 逐路由对齐
改动：`contracts/openapi.yaml`、`contracts/CHANGELOG.md`、`contracts/db-schema.sql`、`contracts/data-dictionary.md`。

下表由 `tests/backend/test_contract_live.py` 的真实输出支撑：该测试用 `TestClient` 实跑每个路由，
把响应 JSON 的键与 `components.schemas` 的 `required`/`properties` 逐项比对（允许可选字段缺席，
响应缺 required 或出现未声明字段即失败，并打印路由名与差异）。临时删掉 `PaperPnl.total_return`
声明后该测试报 `GET /paper/accounts/{id}/pnl: 缺 required 字段 total_return`，证明能抓契约漂移。
覆盖范围是契约里的**全部** 15 条 paths / 16 个 method+path 操作（含 master 的 `/reports`、
`/reports/{date}`、`/risk/config` GET/PUT、`/risk/status`），并断言「测试覆盖集合 == 契约操作集合」；
对 `RiskStatus` 删字段同样能报 `GET /risk/status: 缺 required 字段 enabled`。

| 路由 | 契约定义 | 实现返回 | 结论 |
| --- | --- | --- | --- |
| GET /health | `Health`（status/db/backend/stock_daily_rows/source/seed_rows/source_db/tables） | `db.health()` 同 8 字段 | 已对齐（补 `seed_rows`） |
| GET /market/daily | `DailyResponse`（code/count/total/limit/offset/source/rows），limit/offset 参数 | `market_daily()` 同字段 | 已对齐 |
| GET /market/latest-trade-date | `LatestTradeDate`（trade_date/has_data/is_closed/as_of/source） | `db.latest_trade_date()` 同字段 | 新增并对齐 |
| GET /market/breadth | `Breadth`（date/sample/source/buckets/sum_matches_sample/up_count/down_count/flat_count/null_count） | `market_breadth()` 同字段 | 已对齐 |
| GET /signals | `Signal[]`（id/name/status/version/params/disclaimer） | `signals_api.list_signals()` 同字段 | 已对齐 |
| POST /signals/{id}/run | `SignalRunRequest`；`SignalRunResponse`（9 字段） | `signals_api.run_signal()` 同字段 | 已对齐 |
| GET /alerts | `AlertList`；`Alert` 11 字段 | `alerts_api.list_alerts()` 同字段 | 已对齐 |
| POST /backtest/runs | `BacktestRunRequest`；`BacktestRun` 6 字段 | `business.create_backtest_run()` 同字段 | 已对齐 |
| GET /backtest/runs/{runId} | `BacktestRun` | `business.get_backtest_run()` 同字段 | 已对齐 |
| GET /paper/accounts/{id}/orders | `PaperAccountDetail`（account/orders/trades/positions）；`PaperOrder` 用 order_date/fill_date | `business.account_orders()` 同字段 | 已对齐 |
| GET /paper/accounts/{id}/pnl | `PaperPnl`（12 字段）+ `PaperPnlPosition`（7 字段，含 `cost_basis`） | `business.account_pnl()` 同字段 | 新增并对齐 |
| GET /reports | `ReportList`（count/source/store/disclaimer/reports） | `reports_api.list_reports()` | master v0.6，未改动 |
| GET /reports/{date} | `ReportBundle`（trade_date/count/source/store/disclaimer/reports） | `reports_api.get_report()` | master v0.6，未改动 |
| GET /risk/config | `RiskConfigResponse`（8 字段） | `risk_api.get_risk_config()` | master v0.7，未改动 |
| PUT /risk/config | `RiskConfigPatch` -> `RiskConfigResponse` | `risk_api.put_risk_config()` | master v0.7，未改动 |
| GET /risk/status | `RiskStatus`（enabled/mode/source/source_exists/config/rules[/account]） | `risk_api` 路由 | master v0.7，未改动 |

版本：v0.5 为分支内草稿；rebase 到 master 时 0.7.0 已被 #24 组合风控发布，按
「已发布版本号不追加路由」接续为 **`info.version: 0.8.0`**。CHANGELOG 保留 master
全史（v0.7 风控、v0.6 报告、一份 v0.5 实体段、v0.4 及更早），顶部加 v0.8 摘要，
记录新增路由、`seed_rows`、分页参数、`total/limit/offset`、`PaperPnl`、
`LatestTradeDate`、`PaperOrder` 日期语义变更与版本号。

## 5. paper_order 拆分 order_date / fill_date
改动：`contracts/db-schema.sql`、`paper/migrations.py`、`paper/store.py`、`paper/ledger.py`、`paper/broker.py`、`paper/verify.py`、`tests/paper/test_migrations.py`、`tests/paper/conftest.py`、`tests/risk/test_gate.py`。

- DDL：`paper_order(order_id, account_id, code, side, qty, price, status, order_date DATE, fill_date DATE, created_at)`，移除 `trade_date`。
- 语义：`order_date` = 决策日，永不改写；`fill_date` = 成交日；pending/rejected 的 `fill_date=null`。
- 迁移规则（`paper.migrations.migrate_order_dates`，`paper.store.connect()` 自动执行且幂等）：
  - filled：`fill_date = 原 trade_date`；`order_date = date(created_at)`，且必须 `<= fill_date`，否则 NULL（推不出不臆造）。
  - pending/rejected：`order_date = 原 trade_date`，`fill_date = NULL`。
  - 部分迁移库已有 `order_date/fill_date` 时保留已有值，只补空值。
- 迁移单测：造旧 schema 库（filled / pending / rejected / created_at 晚于成交日），迁移后逐行断言；另测幂等与部分迁移库保留值。`tests/paper/test_migrations.py` 3 个用例全部通过。
- `paper/**` 仅改日期相关：查询/写入字段、T+1 判定用 `fill_date`、FIFO 排序用 `fill_date`；未重构其他逻辑。

## 测试与 CI
- 基线：master `b1173c7`（含 #18~#26，含 #24 组合风控）全仓 `772 passed`（自行复跑确认）。
- 本 PR rebase 后：全仓 `802 passed, 1 warning`（`pytest -o addopts='' -q`，无失败；
  warning 为既有 Starlette/httpx 弃用提示），比基线 +30。
- `ruff check .`：All checks passed。
- PR #17：`test (3.11)` / `test (3.12)` 见 PR checks。

冲突解决清单（第二次 rebase 到 `b1173c7`）：
- `contracts/openapi.yaml`：`info.version` 取 master 的 0.7.0 后升 **0.8.0**；description 保留
  master 的 v0.6/v0.7 段，追加 v0.8 段；paths/schemas 取并集（`/risk/*` + `Risk*` 与
  `/pnl`、`/market/latest-trade-date`、分页、`PaperPnl*`、`LatestTradeDate`）。
- `contracts/CHANGELOG.md`：保留 master 全史（v0.7 风控、v0.6 报告、v0.4 及更早）；
  顶部加 v0.8 摘要；`## v0.5` 占位换成一份真实实体段（无重复）。
- `backend/app/main.py`：保留 master 的 `risk_api` import/router，`app.version` 写 0.8.0，
  `/reports`、`/risk/*` 与 `/pnl` 等路由并存。
- `paper/broker.py`：保留 master 的风控前置与 `SettleResult` 扩展字段，只保留本 PR 的
  `_fill_dict` 用 `fill_date`、`Order(signal_date=row["order_date"])`。
- `contracts/db-schema.sql` / `contracts/data-dictionary.md`：以 master 为底，补
  `paper_order` 的 `order_date`/`fill_date` DDL 与迁移规则；文件头与 G13 记 **v0.8**。
- 无语义冲突：#24 的 `/risk` 与本次分页/`/pnl` 互不依赖。

## 剩余
无代码阻塞项；PR 等待 owner 决定合并。
