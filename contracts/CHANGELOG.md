# contracts 变更记录

契约目录（`openapi.yaml` / `db-schema.sql` / `data-dictionary.md` / `events.md` /
`signal-spec.md`）的版本变更汇总。逐版明细另见 `data-dictionary.md`「版本变更」。

## v0.7（2026-12-06，组合风控接入）

- `openapi.yaml` 升 `0.7.0`：**只追加** `/risk/config`（GET/PUT）、`/risk/status`
  三段 paths，以及 `RiskConfigResponse` / `RiskConfigPatch` / `RiskRule` /
  `RiskDecision` / `RiskAccountStatus` / `RiskStatus` 六个 schema。
  v0.4–v0.6 已有的 paths 与 schema 一律未改动（不重排、不改写），避免与其他分支 rebase 冲突。
- 版本号说明：接续 v0.6。`v0.5` 已由 B5 的后端接口补齐占用（尚未合入 master），
  本版在其上接续为 v0.7。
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

## v0.5（由 B5 的后端接口补齐占用，未在本分支）

- `/paper/accounts/{id}/pnl`、`/market/latest-trade-date`、`/market/daily` 分页、
  `paper_order` 拆 `order_date`/`fill_date`。本分支不涉及，仅登记版本占用事实。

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
