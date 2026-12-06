# contracts 变更记录

契约目录（openapi.yaml / db-schema.sql / data-dictionary.md / events.md /
signal-spec.md）的版本变更汇总。逐版明细另见 data-dictionary.md「版本变更」。

## 未发版（2026-12-06，板幅模型沪深主板 ST 同步断点）

- **不升契约版本**：`is_limit_up` / `is_limit_down` 的语义未变（收盘=理论涨跌停价），
  只是此前按「沪市主板 ST 恒 5%」算错的行被纠正。
- 板幅模型：沪深主板 ST 同断点 —— `trade_date < 2026-07-06` 取 5%，之后取 10%。
  依据（canonical 只读，2026-12-06 快照）：沪市主板 ST（`is_st=1`、`adj_factor=1.0`、
  `pre_close>=5`）断点前越过 5% 上限 0 行，断点后约 150 行（实测 151 行 / 17 码，
  随回填漂移），收盘精确封 ±10% 限价 36 行 / 10 码；`limit_up_pool` 同向。
  此前「沪市恒 5%」依据的「SH 仅 5 个码、`is_st=1` 行数为 0」实测不成立（实为 69 码）。
- 影响：`data.limits.limit_band_pct`、`engine.limits.limit_band_pct`、
  `alerts.context.limit_rate`、巡检 `limit_flags` 的 `band_model_stale` 候选范围
  （纳入沪市主板 ST，行数上涨是预期，不是回归）。
- 数据字典无板幅表，无需同步。

## v0.9（2026-12-06，收盘后批量调度 + RBAC）

- `openapi.yaml` 升 `0.9.0`：**只追加** `/batch/runs`（GET）、`/batch/run`（POST）
  两段 paths，以及 `BatchRunRequest` / `BatchRun` / `BatchRunList` /
  `BatchStepOutcome` / `BatchRunResult` 五个 schema；v0.4–v0.8 已有 paths/schema 不重排。
- 新增 `components.securitySchemes.bearerAuth`（HTTP bearer）与全局 `security`，
  新增路由显式声明 `security`；401/403 写进 `/batch/run` 响应。
- 新增路由：
  - `GET /batch/runs`：查询 `batch_run` 运行记录，可按 `trade_date` / `kind` 过滤，
    库/表不存在返回 `count=0`（不是错误）。
  - `POST /batch/run`：触发 signal → alert → report 串行批量，**admin only**。
    已成功步骤安全跳过（`status=skipped`），`force=true` 强制重跑并留痕。
- 新增 `batch_run` 表（`db-schema.sql` + 数据字典）：字段
  `run_id, kind, trade_date, status, started_at, finished_at, error, attempt,
  forced, skip_count, detail_json, updated_at`，幂等键 `UNIQUE(trade_date, kind)`。
  表落在业务库（`QUANT_BUSINESS_DB`，默认 `data/paper.db`），与 `paper_*` 同库。
- RBAC 语义：`admin` 读写全通；`viewer` 只能读（`GET`/`HEAD`/`OPTIONS`），
  任何其他方法返回 403；未带/无效 token 返回 401。认证由环境变量
  `QUANT_AUTH_TOKENS` / `QUANT_AUTH_ADMIN_TOKEN` / `QUANT_AUTH_VIEWER_TOKEN` 控制，
  **默认关闭**：未配置 token 时不校验，行为与 v0.8 完全一致。token 不写日志、不回显。
- 触发方式：默认外部 CLI `python -m backend.jobs.run_daily --trade-date YYYY-MM-DD`
  （退出码 0 全成功/安全跳过，1 任一步失败，2 参数错误）；`--in-process` 可选启用
  APScheduler，默认关闭且 import 不起线程。
- deploy：`close-pipeline.ps1` 保持原样；`install-schedule.ps1` 新增
  `QuantSystem-DailyBatch`，排在 close-pipeline 之后，重复由 `batch_run` 幂等兜住。
- 版本号说明：0.8.0 已由 #17 发布，按「不重排历史、只往前递增」接续为 **0.9.0**。
- 补记（2026-12-06）：`GET /health` 是 liveness，**免鉴权**，加 `security: []`
  覆盖全局 `bearerAuth`；其余路由仍走 bearer。此补记不升版本号，0.9.0 不变。
- 补记（2026-12-06）：数据字典新增缺口 **G14**「新股序列首端 `adj_factor` 为 NULL」。
  owner 定案**接受为已知残差**，不在派生侧补 1.0 或次行值；巡检 `adj_missing` 保持
  WARN 可见。4 行 / 3 只，全在序列首端，价格链未坏。不改变任何字段定义与口径，
  故不升版本号。

### 文档更正（2026-12-06）

- **G14 计数按全量回填收尾实测重写**：全库 5,327 只中 **55 只 / 78 行**（原为
  01:05 巡检快照的 2,214 只中 3 只 / 4 行），并在数据字典中逐只列出名单
  （首行日期 + 缺失行数）。
- 另有 302132.SZ（中航成飞）1,046 行 `adj_factor` 全 NULL，经核实为与 300114.SZ
  完全重复的未复权基准序列（成交量逐日相等，`300114.close / 302132.close ==
  300114.adj_factor`），属**独立的重复数据缺陷，不计入 G14 口径**，文档中仅作例外标注。
- **补记（2026-12-06，item 74 方案③）**：302132.SZ / 300114.SZ 是同一证券的换代码
  （切换日 `2025-02-17`，映射方向 `300114.SZ → 302132.SZ`）。处置方式 = **下游按
  symbol 映射去重**：映射表、行过滤与拼接重标系数集中在 `data/security_map.py`，
  在 `research/data.py`、`engine/data.py`、`alerts/context.py`、`signals/view.py`
  四处构造股票池/横截面时接入（后者是 `open_view` 的唯一实现，覆盖每日信号、
  后端信号 API 与预警报告信号统计），映射后 302132 为一条连续序列。
  **不改库、不删行、不改 `adj_factor`**；
  `adj_missing` 保持 1,124（其中 1,046 行是换代码继承的真实未复权数据，不是缺失）。
  **不升版本号，`openapi.yaml` 0.9.0 不变**；`db-schema.sql` 无改动。
- **补记（2026-12-06，item 74 第三轮）**：另三处直读 `stock_daily` 的下游接入同一份
  映射与重标——`research/pool_study.py`（`load_returns`，供 `pool_h1`/`pool_report`）、
  `backend/app/db.py`（`daily_page` / `latest_closes` / `pct_chg_values`，即
  `/market/daily`、`/market/breadth` 与持仓估值）、`signals/auxdata.py`（历史 ST 归一
  为 canonical 裸码）。仍不改库、不删行、不改 `adj_factor`，不升版本，0.9.0 不变。
- 证据同步为实测：`pre_close_chain.broken_rows=0`、`adj_switch_unclear_rows=0`；
  1,124 行 `adj_factor IS NULL` 的 pct_chg 与 close/pre_close 复算差全部 ≤0.01pp。
- **口径与结论一字未改**（接受为已知残差、派生侧不兜底、巡检 `adj_missing` 保持
  WARN、要消须升契约版本）；本次仅更正文档数字，**不升版本号**，0.9.0 不变。

## v0.8（2026-12-06，并入 B5 后端接口补齐）

- 本版把 v0.5 的全部内容并入 master 现状（v0.6/v0.7 已合入）：`/paper/accounts/{id}/pnl`、
  `/market/latest-trade-date`、`/market/daily` 分页、`PaperPnl` / `PaperPnlPosition`、
  `LatestTradeDate`、`Health.seed_rows`、`PaperOrder` 的 `order_date`/`fill_date`
  语义、`paper_order` DDL 与旧库迁移规则。
- v0.6 的 `/reports`、`/reports/{date}` 与 `Report` / `ReportBundle` / `ReportList`
  schema 保持不动；v0.7 的 `/risk/config`、`/risk/status` 与 `Risk*` schema 保持不动。
- `/pnl` 返工语义：按估值日重放（只计 `fill_date <= date` 的成交），已实现与浮动
  统一 FIFO 成本口径，`realized_pnl + unrealized_pnl == total_assets - initial_cash`
  由构造保证，不再用残差反推；`positions[].cost_basis` 为 FIFO 剩余总成本。
- 版本号说明：0.7.0 已由 #24 组合风控实际发布到 master，同一版本号不能再装第二批
  paths；按「不重排历史、只往前递增」接续为 **0.8.0**（接续 0.7）。v0.5 的 paths
  在 rebase 时并入，随 v0.8 发布。

## v0.7（2026-12-06，组合风控接入）

- `openapi.yaml` 升 `0.7.0`：**只追加** `/risk/config`（GET/PUT）、`/risk/status`
  三段 paths，以及 `RiskConfigResponse` / `RiskConfigPatch` / `RiskRule` /
  `RiskDecision` / `RiskAccountStatus` / `RiskStatus` 六个 schema。
  v0.4–v0.6 已有的 paths 与 schema 一律未改动（不重排、不改写），避免与其他分支 rebase 冲突。
- 版本号说明：接续 v0.6。`v0.5` 已由 B5 的后端接口补齐占用，其内容最终以 v0.8
  合入 master；本版在其上接续为 v0.7。
- 新增路由：
  - `GET /risk/config`：返回开关（`enabled`）、模式（`shadow`/`enforce`）、四条规则阈值、
    配置来源 `source` 与 `source_exists`。
  - `PUT /risk/config`：接受五字段的部分更新（未知字段 422，阈值 `[0, 10]`，`enabled`
    必须 bool），原子写入 JSON 配置文件并返回与 GET 相同的结构。
  - `GET /risk/status?account_id=<可空>`：返回配置模式与四条规则声明；传 `account_id`
    时附带账户级近似权益、总暴露与组合级决策。未知账户 404。
- 开关来源：风控默认关闭（`enabled=false`，影子模式）。开关与阈值只有一个来源：JSON
  配置文件（`QUANT_RISK_CONFIG` 或默认 `data/risk_config.json`）。`PUT /risk/config` 与
  `paper.Broker.settle` 读写同一文件，改文件/调接口立即生效。
- 账户级 `equity` / `gross_exposure` 用「现金 + 持仓成本」估算，不是实时估值
  （`paper_position` 无最新价，行情库与业务库分离），契约中已标注。
- 无 DDL 改动，向后兼容。

## v0.6（2026-12-05，B7 收盘复盘与研究报告）

- `openapi.yaml` 升 `0.6.0`：**只追加** `/reports`、`/reports/{date}` 两段 paths，
  以及 `Report` / `ReportBundle` / `ReportList` 三个 schema。
  v0.4 已有的 paths 与 schema 一律未改动（不重排、不改写），避免与平台后端分支 rebase 冲突。
- 版本号说明：原计划使用 v0.5，但 v0.5 已被 B5 的后端接口补齐占用
  （`/paper/accounts/{id}/pnl`、`/market/latest-trade-date`、`/market/daily` 分页、
  `paper_order` 拆 `order_date`/`fill_date`），为避免撞号，本版接续为 v0.6。
- 接口语义：`GET /reports/{date}` 读某交易日已落库的报告（`daily_review` 收盘复盘 /
  `research` 研究报告），`GET /reports` 列已落库报告。两者**只读取落库内容，不在请求时重算**。
- `Report.content` 为确定性内容（稳定排序、无时间戳），`generated_at` 独立字段，
  同输入重跑内容逐字节一致；`report` 表主键 `(trade_date, report_type)`，同日重跑覆盖同一行。
- `Report.disclaimer` 固定「研究参考 · 不可执行 · 未回测」，`data_as_of` 恒等于 `trade_date`；
  研究报告的 t 值只引用 `alerts/replay.py` 的按日聚类 `t_cluster`，不引用 iid t。
- 无 DDL 改动（`report` 表由 `alerts/reports_schema.sql` 自维护，不进 `db-schema.sql`），向后兼容。

## v0.5（2026-12-06，B5 后端接口补齐）

### 新增路由
- `GET /paper/accounts/{id}/pnl`：按 `paper_ledger` 的真实成交与持仓重算市值、
  浮动盈亏、已实现盈亏、总收益率。账户不存在 404；空仓账户返回 0 值。
  缺收盘价的持仓按成本估值，并在 `missing_closes` 列出。
  **按估值日重放**：以成交现金流反推的 `initial_cash` 为起点，只重放
  `fill_date <= date` 的 filled 成交，估值日之后的成交不进入现金/持仓/已实现。
  已实现与浮动统一 **FIFO** 成本口径（含费用），`realized_pnl + unrealized_pnl
  == total_assets - initial_cash` 由构造保证，不再用残差反推。
  `date` 缺省取最新交易日；估值日晚于等于最新成交日时，`cash`/`total_assets`
  与账本当前状态一致。
- `GET /market/latest-trade-date`：返回 `stock_daily` 最大 `trade_date`；
  `is_closed` 依据该日最晚 `as_of` 是否 >= 15:00 判定。库空返回
  `has_data=false` / `trade_date=null`，不返回 500。

### 新增字段
- `Health.seed_rows`：`stock_daily` 中 `source='seed'` 的兜底行数；v0.4
  实现已返回但契约漏声明，本次补齐。`Health.source` 取值域收窄为 `db|seed`。
- `DailyResponse.total`：过滤条件下总行数，不受分页影响。
- `DailyResponse.limit` / `DailyResponse.offset`：本次生效的分页参数。
- `PaperPnl`：`market_value` / `unrealized_pnl` / `realized_pnl` / `total_pnl` /
  `total_return` / `initial_cash` / `positions` / `missing_closes` 等。
- `PaperPnlPosition.cost_basis`：FIFO 剩余批次总成本（含费用）；
  `unrealized_pnl = qty * close - cost_basis`。`avg_cost` 同步改为 FIFO 剩余批次
  加权单位成本（不再是 `paper_position` 的移动加权平均）。
- `LatestTradeDate`：`trade_date` / `has_data` / `is_closed` / `as_of` / `source`。

### 分页参数
- `GET /market/daily` 支持 `limit`（1..10000）与 `offset`（>=0）。
- 向后兼容：不传 `limit` 时不分页，返回区间内全部行，响应 `limit=null`、
  `offset=0`；只传 `offset` 时 `limit` 缺省 10000。`total` 始终返回。
- 排序固定为 `trade_date ASC, code ASC`，分页跨页稳定。

### 字段语义变更
- `PaperPnl` / `PaperPnlPosition`：`/pnl` 按估值日重放，FIFO 口径统一。
  `realized_pnl` 改为估值日前成交的 FIFO 已实现，`unrealized_pnl` 用 FIFO 剩余
  成本计算；`positions[].avg_cost` 由移动加权平均改为 FIFO 剩余批次单位成本，
  并新增 `cost_basis` 供前端自证 `unrealized_pnl`。
- `PaperOrder` 移除 `trade_date`，改为 `order_date`（决策日，永不改写）+
  `fill_date`（成交日，pending/rejected 为 null）。旧库由
  `paper.migrations.migrate_order_dates` 迁移：filled 行 `fill_date=原 trade_date`，
  `order_date` 取 `created_at` 日期且不得晚于 `fill_date`，否则 null；pending 行
  `order_date=原 trade_date`、`fill_date=null`。
- `contracts/db-schema.sql` 的 `paper_order` DDL 同步为 `order_date DATE` +
  `fill_date DATE`，与迁移结果一致。
- `contracts/data-dictionary.md` G13 记为 v0.5 已修复日期部分。

### 版本号
- v0.5 为分支内草稿（曾把 `info.version` 从 0.4.0 提到 0.5.0），实际随
  v0.8.0 发布；不单独占用已发布的 0.5.0。

## v0.4（2026-12-05）

- `openapi.yaml` 从占位补成可校验 schema（`Health` / `DailyRow` / `Breadth` / `Signal` /
  `Alert` / `AlertList` / `BacktestRun` / `PaperAccountDetail` 等），逐字段对齐实现。
- `Breadth` 补 `up_count` / `down_count` / `flat_count` / `null_count`。
- `Alert.severity` 取值域定为 `info|low|medium|high`；`events.md` 升 v0.2 同步更正。

## v0.3（2026-12-05）

- `stock_daily` 新增 `is_st BOOLEAN` 逐日历史 ST 标记，修复 G11（ST 前视偏差）。

## v0.2（2026-12-05）

- 新增 `stock_meta`（含 `is_st`）与 `stock_industry` 两表，修复 `exclude_st` 与
  `scope=sector` 失效；登记缺口 G11、G12。

## v0.1（2026-12-05）

- 地基版：`db-schema.sql`、`data-dictionary.md`、`events.md`、`signal-spec.md`、
  `openapi.yaml` 初版；登记 M1 已知缺口 G1–G10。
