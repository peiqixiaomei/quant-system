# backend（T4 竖切 + T10 信号接口 + T16 模拟盘/回测记录 · B5）

接口：`GET /health`、`GET /market/daily`（limit/offset 分页）、
`GET /market/latest-trade-date`、`GET /market/breadth`、`GET /signals`、
`POST /signals/{id}/run`、`GET /paper/accounts/{id}/orders`、
`GET /paper/accounts/{id}/pnl`、`POST /backtest/runs`、
`GET /backtest/runs/{runId}`、`GET /alerts`。
契约：`contracts/openapi.yaml`；表结构：`contracts/db-schema.sql`。

v0.9 新增：`GET /batch/runs`、`POST /batch/run`（admin only）与全局 bearer token
RBAC（`admin` / `viewer`）。认证默认关闭，详见下文「收盘后批量调度」与「认证 / RBAC」。

## 结构

```
backend/
  app/
    __init__.py   # from .main import app
    main.py       # FastAPI + 五个路由
    db.py         # 存储层：DuckDB 优先，回退 SQLite；threading.local 连接
    buckets.py    # 11 档边界（左闭右开，合计=样本数）
    signals_api.py# 信号接口适配：读 signals.registry + 复用 signals.runner 取数
  selfcheck.py    # 自检（无 pytest 也能跑）
  requirements.txt
```

## 存储选择

1. 优先 DuckDB：目标库默认 `data/quant.duckdb`（可用 `QUANT_DB` 覆盖）。
2. 源库默认 `data/quant.db`（SQLite，可用 `QUANT_SOURCE_DB` 覆盖）；存在则只读
   `ATTACH (TYPE sqlite, READ_ONLY)` 同步。`stock_daily` 每次启动增量补；`limit_up_pool`/
   `fund_flow`/`sector_daily`/`lhb_seat` 仅在目标表为空时整表灌入。不破坏源库。
   `stock_daily.is_st`（契约 v0.3）同步前先 `PRAGMA table_info` 探测源表：源库已有该列则
   同步 `TRY_CAST(is_st AS BOOLEAN)`，尚未 ALTER 时写 `NULL`，两种源库都能启动。
   旧目标库缺该列时 `init()` 用 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` 补齐。
3. 未安装 DuckDB → 自动回退 SQLite，直接用源库；启动日志会打印选中的 backend。
4. 目标库无数据且无源库 → 写入 8 行最小种子，响应 `source: "seed"`。

`QUANT_DB` 以 `.db/.sqlite` 结尾时按 SQLite 源库处理。

运行时生成的 `quant.duckdb` 不入库（见 `backend/.gitignore`），首次启动自动从源库同步。

响应中的 `backend`（`duckdb|sqlite`）与 `source`（`db|seed`）标明当前口径；
`/health.tables` 给出五张行情表各自行数，便于确认同步结果。

## 信号接口的取数口径

`/signals` 直接读进程内 `signals.registry`（不硬编码清单），`disclaimer` 固定为
`研究参考 · 不可执行 · 未回测`。

`/signals/{id}/run` 用 `signals.view.open_view` + `Signal.run`，与
`python -m signals.runner` **同一实现**；取数走 `QUANT_SOURCE_DB` 指向的 canonical
SQLite 库（`signals.view` 只接受 sqlite3），DuckDB 目标库不参与信号计算。
`QUANT_AUX_DB`（可选）提供 ST/行业补口，等价于 runner 的 `--aux-db`。
库内缺所需数据（如 `limit_up_pool` 为空）时返回 200 + 空 `results` +
`status=no_data` / `meta.reason`，不返回 500。

## 模拟盘 / 回测记录接口（T16）

业务表（`paper_account`/`paper_order`/`paper_position`/`backtest_run`）与行情表分离，
落 `paper.store` 管理的 SQLite 业务库：`QUANT_BUSINESS_DB`（默认 `data/paper.db`，
不入 git）。账本逻辑全部在 `paper/`，后端只做薄适配（`backend/app/business.py`）。

- `GET /paper/accounts/{id}/orders`：`{account, orders, trades, positions}`；未知账户 404。
  委托行用 `order_date`（决策日）与 `fill_date`（成交日）区分两类日期。
- `GET /paper/accounts/{id}/pnl`：按真实成交/持仓与 `stock_daily.close` 重算
  `market_value` / `unrealized_pnl` / `realized_pnl` / `total_return` 等；
  缺收盘价的持仓按成本估值并列在 `missing_closes`，不臆造行情。
- `POST /backtest/runs`：请求体 `{signal_id, params, data_version, metrics}`，把**已算好的**
  metrics 落 `backtest_run`，返回 `{run_id, ...}`。`metrics` 结构同 `engine.report` 的
  run.json。
- `GET /backtest/runs/{runId}`：查结果；未知 run 404。

**为什么 `POST /backtest/runs` 不真跑回测**：一次全量回测要几分钟（`engine.report`
跑 4 信号 × 2 持有期 × 9 窗口），同步 HTTP 请求会超时、且把重计算塞进 API 进程。
因此后端只做**回测结果登记与查询**，重计算留在 CLI（`python -m engine.report`，见
`engine/docs/backtest-report.md`），API 只持久化其 JSON 产物。这样接口契约（建记录 +
查结果）不变，又不复制回测逻辑、不阻塞服务。

## 启动

```powershell
cd backend
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

## curl 示例

```bash
# 健康检查：{status, db, backend, stock_daily_rows, source}
curl "http://127.0.0.1:8000/health"

# 日线：无数据返回 404
curl "http://127.0.0.1:8000/market/daily?code=600000.SH"
curl "http://127.0.0.1:8000/market/daily?code=600000.SH&start=2026-12-01&end=2026-12-31"

# 分页：total 是过滤后总数，count 是本页行数；不传 limit 时不分页
curl "http://127.0.0.1:8000/market/daily?code=600000.SH&limit=100&offset=0"

# 库内最新交易日：库空返回 has_data=false，不是 500
curl "http://127.0.0.1:8000/market/latest-trade-date"

# 涨跌分布：11 档 + 真实涨跌家数（up/down/flat/null），sum_matches_sample 由实算得出
curl "http://127.0.0.1:8000/market/breadth?date=2026-12-04"

# 信号列表：返回 Signal[]（id/name/status/version/params/disclaimer）
curl "http://127.0.0.1:8000/signals"

# 运行信号：date 必填，params 可选覆盖默认参数
curl -X POST "http://127.0.0.1:8000/signals/longtou_shouyin/run" \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-12-04"}'

# 覆盖参数（scope=sector 需行业映射；无 aux 库时降级为 market）
curl -X POST "http://127.0.0.1:8000/signals/longtou_shouyin/run" \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-12-04","params":{"scope":"all"}}'

# 模拟盘账户委托/成交/持仓（未知账户 404）
curl "http://127.0.0.1:8000/paper/accounts/acc_xxx/orders"

# 模拟盘盈亏：缺省用最新交易日，可传 date 指定估值日
curl "http://127.0.0.1:8000/paper/accounts/acc_xxx/pnl"
curl "http://127.0.0.1:8000/paper/accounts/acc_xxx/pnl?date=2026-12-04"

# 回测记录：登记已算好的 metrics，再按 runId 查
curl -X POST "http://127.0.0.1:8000/backtest/runs" \
  -H "Content-Type: application/json" \
  -d '{"signal_id":"longtou_shouyin","params":{"min_streak":3},"data_version":"sha256:...","metrics":{"annualized_return":-0.44}}'
curl "http://127.0.0.1:8000/backtest/runs/run_xxx"

# 收盘后批量预警：只读 alerts 引擎落库的 alert 表
curl "http://127.0.0.1:8000/alerts?date=2026-12-04&limit=20"
```

运行信号前建议指定 canonical 库与可选补口库：

```powershell
$env:QUANT_SOURCE_DB="C:/Users/qiaozhilaoge/orca/quant-data/quant.db"
$env:QUANT_AUX_DB="D:/codefile/Codex/ai-hub/backend/data/app-market.db"  # 可选，提供 ST/行业
```

## 预警接口（/alerts）

`GET /alerts` 只读 `alerts` 引擎落库的 SQLite（`QUANT_ALERTS_DB`，
默认 `data/alerts.sqlite`，后缀已被 `.gitignore` 覆盖）。库/表不存在时返回
200 + `count=0` + `source=missing`，不建库不写库。参数：`date` / `start` / `end`
（YYYY-MM-DD，非法 422）、`rule_id`、`symbol`、`limit`。
响应 schema 待升契约，详见 `alerts/README.md`「待升契约」。

## 涨跌家数（/market/breadth 新增字段）

`GET /market/breadth` 在原有 11 档 `buckets` 之外，新增四个字段，给前端 KPI 用
**真实 >0 / <0 / =0 计数**（不是「涨超 1% 的家数」）：

- `up_count`：`pct_chg > 0` 的只数
- `down_count`：`pct_chg < 0` 的只数
- `flat_count`：`pct_chg = 0` 的只数
- `null_count`：`pct_chg IS NULL` 的只数（不计入 `sample`，也不进任何一档）

口径：`up_count + down_count + flat_count == sample`，再加 `null_count` 等于当日
`stock_daily` 全部行数。`sample`、`buckets`、`sum_matches_sample` 语义不变；11 档仍把
`0~1` 与 `-1~0` 归入「-1~1」档，所以**旧「正档合计」会小于 `up_count`**。

**契约待补**：`contracts/openapi.yaml` 目前只定义 `buckets`，上述四字段为 v0.4 待补，
本次实现先行，不改 `contracts/**`。

## 收盘后批量调度（v0.9）

调度在系统内可跑，不依赖 Orca 自动化。默认走外部 CLI（简单、可观测、不引入常驻线程）：

```powershell
python -m backend.jobs.run_daily --trade-date 2026-12-04
python -m backend.jobs.run_daily --trade-date 2026-12-04 --dry-run
python -m backend.jobs.run_daily --trade-date 2026-12-04 --force
```

按 **signal → alert → report** 串行执行，前一步失败时后续步骤不跑。复用现有实现：

- 信号：`backend/app/signals_api.run_signal`（与 `POST /signals/{id}/run` 同源）。
- 预警：`alerts.runner run`（`alert` 表主键去重；当日已有预警时安全跳过）。
- 报告：`alerts.report_runner.build_and_store`（`report` 表主键
  `(trade_date, report_type)`，同日重跑覆盖同一行）。

幂等与重试落在业务库 `batch_run`（`UNIQUE(trade_date, kind)`）：

- 同一 `trade_date` 连跑两次，第二步全部 `skipped`，预警/报告行数不变；
- 失败记录 `attempt` 递增、`error` 非空；重试只重跑失败步骤；
- `--force` 强制重跑并留痕（`forced=true`、`attempt+1`），不静默覆盖。

退出码：`0` 全部成功或安全跳过；`1` 任一步失败；`2` 参数/配置错误。
`--in-process` 是可选 APScheduler 路径（默认关闭，import 不起线程，需要可选依赖
`apscheduler`），生产默认用外部 CLI + Windows Task Scheduler。

相关环境变量：`QUANT_SOURCE_DB`（canonical，只读）、`QUANT_BUSINESS_DB`（`batch_run`
与业务表）、`QUANT_ALERTS_DB`、`QUANT_REPORTS_DB`。

## 认证 / RBAC（v0.9）

全局依赖 `backend/app/auth.py`，按请求方法判定读写：`GET`/`HEAD`/`OPTIONS` 是读，
其余一律是写，因此覆盖现有与将来的所有写路由，不需要逐路由手写。

| 角色 | 读 | 写（POST/PUT/PATCH/DELETE，含 `/signals/{id}/run`、`/backtest/runs`、`PUT /risk/config`、`/batch/run`） |
| --- | --- | --- |
| `admin` | 200 | 200 |
| `viewer` | 200 | **403** |

认证开关（**默认关闭**，未配置任何 token 时与 v0.8 行为完全一致）：

```powershell
# 方式一：role:token 逗号列表
$env:QUANT_AUTH_TOKENS="admin:<admin-token>,viewer:<viewer-token>"
# 或 JSON：$env:QUANT_AUTH_TOKENS='{"admin":"...","viewer":"..."}'
# 方式二：两个独立变量
$env:QUANT_AUTH_ADMIN_TOKEN="<admin-token>"
$env:QUANT_AUTH_VIEWER_TOKEN="<viewer-token>"
```

请求头 `Authorization: Bearer <token>`。未带/无效 token 返回 401，viewer 写操作返回
403；token 只在请求头比较，不写日志、不回显，401 响应不含任何有效 token 片段。

`GET /health` 是 liveness 探针，**始终免鉴权**（deploy 健康检查与前端都不带 token，
否则 watchdog 会反复重启）。其余路由（含 `GET /signals`）开启认证后必须带 token：
本版只提供后端校验，前端与 deploy 的健康检查还需自行注入 token。

## 自检

```powershell
cd backend
python selfcheck.py
```

校验 11 档边界（左闭右开、无重叠无空隙）、三接口 200、无数据 404、
`sum(buckets) == sample` 且 `sum_matches_sample == true`；并校验 `/signals` 两条
draft + disclaimer、`/signals/{id}/run` 字段齐全（未知信号 404 / 未知参数 422）。
设置 `QUANT_SOURCE_DB` 后自检会跑真实数据；未设置且无源库时该步接受 503。
