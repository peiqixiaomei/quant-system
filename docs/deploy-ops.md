# 本地部署与运维基线（M5/B8）

本文描述在单台 Windows 机器上运行 quant-system 的启动、守护、备份、恢复、回滚和日志策略。
所有脚本兼容 Windows PowerShell 5.1；未使用 PowerShell 7 专属语法。

## 架构

```text
                       +----------------------------------+
   browser  ---------> | static server :4173              |
   /, /signals, ...    |   web/dist + SPA fallback        |
                       |   /api/* reverse proxy ----------+----+
                       +----------------------------------+    |
                                                               v
                       +----------------------------------+  +----------------------+
                       | watchdog.ps1                     |  | uvicorn :8000        |
                       |  GET /health every 10s           |->| backend.app.main:app |
                       |  restart with exponential backoff|  | 1 worker             |
                       +----------------------------------+  +----------+-----------+
                                                                        |
                       +----------------------------------+             |
                       | Task Scheduler                   |             v
                       |  weekdays 15:30 close-pipeline   |  +----------------------+
                       |  daily 16:00 backup              |  | quant.db (read-only) |
                       +----------------------------------+  | data/paper.db        |
                                                             +----------------------+
```

运行态、PID、日志默认在仓库外或 `.run/`，不会进入 git：

| 内容 | 默认路径 | 可覆盖 |
| --- | --- | --- |
| 运行态 | `<repo>/.run/` | `QUANT_RUN_DIR` |
| 日志 | `<repo>/.run/logs/` | `QUANT_LOG_DIR` |
| 备份 | `C:/Users/qiaozhilaoge/orca/quant-data/backups/` | `QUANT_BACKUP_DIR` |
| 后端临时 DuckDB | `<repo>/.run/backend.duckdb` | `QUANT_DB` |

后端不直接写 canonical 库：`QUANT_SOURCE_DB` 只读 attach，业务库单独由 `QUANT_BUSINESS_DB` 管理。
收盘采集任务例外：非 `-DryRun` 的 `close-pipeline.ps1` 会通过既有 `data.pipeline.run` 写 canonical，
这是采集链路的正常设计；逐脚本口径见下文「脚本与 canonical 访问」。

## 前置条件

- Windows 10/11 + Windows PowerShell 5.1（`powershell.exe`）。
- Python 3.11+，仓库根目录已有可用依赖；若没有 `.venv`，先 `python -m venv .venv` 并
  `pip install -e ".[dev]"`。脚本优先使用 `<repo>/.venv/Scripts/python.exe`，也可用 `PYTHON` 覆盖。
- Node.js 与 npm；首次启动会执行 `npm ci`，之后执行 `npm run build`。
- canonical 库默认 `C:/Users/qiaozhilaoge/orca/quant-data/quant.db`；除收盘采集按设计写入外，
  其余部署脚本只读访问。
- 备份磁盘至少预留 2GB；默认备份根目录必须可写。
- 安装计划任务需要当前用户具备 Task Scheduler 权限，且 `Register-ScheduledTask` 可用。

## 端口与环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `QUANT_BACKEND_HOST` | `127.0.0.1` | uvicorn 监听地址 |
| `QUANT_BACKEND_PORT` | `8000` | 后端端口 |
| `QUANT_FRONTEND_HOST` | `127.0.0.1` | 静态服务器监听地址 |
| `QUANT_FRONTEND_PORT` | `4173` | 前端端口 |
| `QUANT_SOURCE_DB` | canonical 路径 | 只读行情库 |
| `QUANT_BUSINESS_DB` | `<repo>/data/paper.db` | 业务库；不存在时备份记为 skipped |
| `QUANT_DB` | `<run>/backend.duckdb` | 后端 DuckDB 目标库 |
| `QUANT_RUN_DIR` | `<repo>/.run` | PID/状态目录 |
| `QUANT_LOG_DIR` | `<run>/logs` | 日志目录 |
| `QUANT_BACKUP_DIR` | `C:/Users/qiaozhilaoge/orca/quant-data/backups` | 备份根目录 |
| `QUANT_CLOSE_TIME` | `15:30` | 工作日收盘任务时间（Asia/Shanghai） |
| `QUANT_BATCH_TIME` | `16:30` | 工作日批量任务时间（排在 close-pipeline 之后） |
| `QUANT_BACKUP_TIME` | `16:00` | 每日备份时间 |
| `QUANT_CLOSE_DATASETS` | 五张行情表 | 收盘任务数据集，逗号分隔 |
| `QUANT_CLOSE_SOURCE` | `akshare` | 收盘采集源；默认不触发 Baostock 长任务 |
| `QUANT_LOG_MAX_BYTES` | `10485760` | 单文件轮转阈值 |
| `QUANT_LOG_RETENTION_DAYS` | `14` | 轮转日志保留天数 |
| `QUANT_WATCHDOG_MAX_RESTARTS` | `10` | watchdog 连续重启预算 |
| `PYTHON` / `NPM_EXE` / `NODE_EXE` | 自动探测 | 工具路径覆盖 |

不要把这些变量或任何密钥写入脚本；部署脚本不读取、不持久化凭据。

## 启动 / 停止 / 状态

> **注意：同一台机器只能有一个部署目录。**
> `\QuantSystem\QuantSystem-ClosePipeline` 与 `\QuantSystem\QuantSystem-Backup` 是当前用户级
> 全局任务名，不按 worktree 隔离。在第二个 worktree 运行 `.\deploy\start.ps1` 会把任务重指到
> 该 worktree；运行 `.\deploy\stop.ps1` 默认会卸载任务，原部署的收盘/备份调度随之失效。
> 识别与恢复见下文「计划任务全局唯一：同一台机器只能有一个部署目录」。

```powershell
# 一键启动（构建前端 + 后端 + watchdog，并安装/刷新收盘与备份计划任务）
.\deploy\start.ps1

# 跳过前端构建（已有 web/dist 时）
.\deploy\start.ps1 -SkipBuild

# 不启动 watchdog，只起服务和前端
.\deploy\start.ps1 -SkipWatchdog

# 显式跳过计划任务安装（只起进程）
.\deploy\start.ps1 -NoSchedule

# 兼容旧用法：计划任务现在默认安装，-InstallSchedule 等价于默认行为
.\deploy\start.ps1 -InstallSchedule

# 查看状态（含 /health、PID、端口、日志、下次任务时间）
.\deploy\status.ps1
.\deploy\status.ps1 -Json

# 优雅停止（默认同时卸载 QuantSystem 计划任务）
.\deploy\stop.ps1

# 保留计划任务，便于 stop/start 循环后调度继续生效
.\deploy\stop.ps1 -KeepSchedule
```

启动是幂等的：PID 存活且命令行匹配时只报告 `already running`，不会启动第二份。
如果端口被非本部署进程占用，`start.ps1` 返回退出码 3，不杀外部进程。
计划任务安装失败时 `start.ps1` 返回退出码 2；已启动的服务不会被回滚，错误写入 `start.log`。
`-NoSchedule` 与 `-InstallSchedule` 互斥，同时传入返回 2。

计划任务不继承当前 shell 的环境变量覆盖（如 `QUANT_BUSINESS_DB`、`QUANT_CLOSE_*`）。
`install-schedule.ps1` 会把 `-CanonicalDb` / `-BusinessDb` / `-RunDir` / `-LogDir` /
`-BackupRoot` 固化进任务 action；如需覆盖其他 `QUANT_*`（如 `QUANT_CLOSE_DATASETS`），
应设置用户级环境变量，或按需扩展任务参数后重装任务。
`start.ps1` 安装任务时会把当前生效的 canonical/business/run/log/backup 路径写入 action，
避免调度时丢失 shell 覆盖。

前端静态服务器是 `deploy/lib/serve.py`，只用标准库：`/api/*` 反向代理到后端，
其余路径优先返回实际文件，找不到时回退 `web/dist/index.html`，支持 Vue Router history 模式。

### 计划任务全局唯一：同一台机器只能有一个部署目录

`install-schedule.ps1` 固定使用任务路径 `\QuantSystem\` 和任务名
`QuantSystem-ClosePipeline`、`QuantSystem-Backup`。这些名称是机器级/当前用户级的全局名称，
不按 worktree、仓库目录或分支隔离；同一台机器上只会存在一套任务实例。

- 在第二个 worktree 运行 `.\deploy\start.ps1`（默认安装计划任务）会通过
  `Register-ScheduledTask -Force` 覆盖同名任务，把两个任务重指到第二个 worktree，
  并把当时生效的 canonical/business/run/log/backup 路径固化进 action。原部署不再收到
  收盘采集与备份调度。
- 在第二个 worktree 运行 `.\deploy\stop.ps1` 默认会卸载这两个任务（`-KeepSchedule` 可保留），
  原部署的调度会直接消失。
- 复制或移动 worktree 不会迁移任务；action 里的脚本路径和 `WorkingDirectory` 仍指向安装时的
  目录，必须在目标目录重新安装/刷新任务。

#### 识别任务指向

`.\deploy\status.ps1` 能看到 `close task` / `backup task` 是否存在及 `NextRunTime`，
但不显示 action 指向的目录。需要核对目录时运行：

```powershell
Get-ScheduledTask -TaskPath "\QuantSystem\" | ForEach-Object {
    [pscustomobject]@{
        Name    = $_.TaskName
        State   = $_.State
        WorkDir = $_.Actions.WorkingDirectory
        Args    = $_.Actions.Arguments
    }
} | Format-List
```

或：

```powershell
schtasks /query /tn "\QuantSystem\QuantSystem-ClosePipeline" /v /fo list
```

看 “Task To Run” / “Start In”。`Args` 中 `-File` 后的脚本路径和 `WorkingDirectory`
即为当前任务指向的部署目录；两者应指向同一个目标 worktree。

#### 恢复目标部署目录的调度

回到目标部署目录后重新安装/刷新任务（`start.ps1` 默认会重装）：

```powershell
Set-Location <目标部署目录>
.\deploy\start.ps1
```

也可显式重装：

```powershell
.\deploy\install-schedule.ps1 -Action install `
  -CanonicalDb <目标 canonical> -BusinessDb <目标 business> `
  -RunDir <目标 run dir> -LogDir <目标 log dir> -BackupRoot <目标备份根>
```

然后用 `.\deploy\status.ps1` 与上面的 `Get-ScheduledTask` 查询确认 `close task` /
`backup task` 存在，且 action 已指回目标目录。`install-schedule.ps1` 会把 action 参数
固化在安装时，换目录后必须重装/刷新任务，不能只复制 worktree。

#### 在第二个 worktree 临时验证

只想临时验证、不碰全局调度时：

```powershell
# 只起进程，不安装/不改写计划任务
.\deploy\start.ps1 -NoSchedule

# 停止时保留现有任务，避免卸载原部署的调度
.\deploy\stop.ps1 -KeepSchedule
```

`-NoSchedule` 只跳过安装，`-KeepSchedule` 只跳过卸载；两者配合用于隔离验证。

## 收盘定时任务

`deploy/close-pipeline.ps1` 复用仓库现有 CLI，不重写采集/预警逻辑：

1. `python -m data.pipeline.run --date <date> --db <canonical> --source akshare --dataset ...`
2. `python -m alerts.runner run --date <date> --db <canonical> --out <run>/alerts.sqlite`

默认每个工作日 15:30（Asia/Shanghai）执行。安装/卸载/查看：

```powershell
.\deploy\install-schedule.ps1 -Action install -Time 15:30
.\deploy\install-schedule.ps1 -Action install -CanonicalDb C:\...\quant.db -BusinessDb C:\...\paper.db
.\deploy\install-schedule.ps1 -Action show
.\deploy\install-schedule.ps1 -Action uninstall

# 只安装备份任务
.\deploy\install-schedule.ps1 -Action install -BackupOnly
```

这两个任务名是当前用户级全局名称，不按 worktree 隔离；在第二个 worktree 安装会覆盖并重指
同名任务，卸载则会让原部署失去调度。识别与恢复见上文
「计划任务全局唯一：同一台机器只能有一个部署目录」。

### 批量调度任务（QuantSystem-DailyBatch）

`close-pipeline.ps1` 原样保留（采集 + 预警）。在其之后再排一个独立任务：

```powershell
.\deploy\install-schedule.ps1 -Action install
```

会安装三个任务：`QuantSystem-ClosePipeline`（工作日 `-Time`，默认 15:30）、
`QuantSystem-DailyBatch`（工作日 `-BatchTime`，默认 16:30）与 `QuantSystem-Backup`（每日）。

`QuantSystem-DailyBatch` 调用：

```text
python -m backend.jobs.run_daily --trade-date <当日>
```

串行执行 signal → alert → report；退出码原样透传（0 全成功/安全跳过，1 任一步失败，
2 参数/库错误）。与 close-pipeline 的预警重复由 `batch_run` 幂等兜住：同日已成功步骤
直接跳过，预警/报告行数不变。

演练（只打印计划，不落数）：

```powershell
.\deploy\daily-batch.ps1 -Date 2026-12-04 -DryRun
.\deploy\install-schedule.ps1 -Action install -DryRun
```

`-NoSchedule` 只跳过新增的 `QuantSystem-DailyBatch`：采集任务 `QuantSystem-ClosePipeline`
与 `QuantSystem-Backup` 照旧安装，与既有开关语义一致。

演练时不要真实抓数：用 `-DryRun` 只打印命令并执行 `--help`：

```powershell
.\deploy\close-pipeline.ps1 -Date 2026-12-04 -DryRun
```

Windows 任务计划程序的 `Weekly` 触发器本身不识别交易所节假日；非交易日采集 CLI 会返回
`not_trading_day`，任务按安全方式跳过。需要严格交易日判断时，应在计划任务前增加交易日历检查。

### 脚本与 canonical 访问

| 脚本 | canonical 访问 | 说明 |
| --- | --- | --- |
| `start.ps1` / `watchdog.ps1` / `status.ps1` / `stop.ps1` | 不写 | 只读 attach（`QUANT_SOURCE_DB`）或只读探测；启动/守护/状态/停止不改数据 |
| `backup.ps1` / `restore-drill.ps1` / `db-check.ps1` | 只读 | 在线备份、临时恢复演练、完整性/行数校验；均不写 canonical |
| `restore.ps1` | 会覆盖目标库 | 需停服并显式 `-Force`；默认拒绝覆盖，不主动写 canonical 除非显式恢复 |
| `close-pipeline.ps1` | `-DryRun` 不写；非 DryRun 写 | 非 DryRun 通过现有 `data.pipeline.run` 写 canonical，属于收盘采集的正常设计 |

部署脚本本身不做业务数据 `UPDATE/INSERT/DELETE`；唯一例外是收盘采集链路按设计写入行情。

## 健康检查与进程守护

`deploy/watchdog.ps1` 默认每 10 秒请求 `GET /health`，超时 3 秒：

- 后端进程消失：记录 `backend_exited`，下一个检查周期进入重启流程；实测从 kill 到
  `/health` 恢复约 10–14s（含 10s 巡检间隔与 2s 退避）。
- 连续 3 次健康失败：记录原因，按 2s、4s、8s… 指数退避（上限 60s）重启。
- 默认最多重启 10 次；预算耗尽后停止后端并以退出码 2 结束，等待人工检查。
- 重启成功后在 `watchdog-events.jsonl` 记录时间、原因、退出码；`watchdog.log` 记录过程。

后端由 `deploy/lib/run_backend.py` 启动，使用 `RotatingFileHandler` 写 `backend.log`。
因此无论 start 还是 watchdog 重启，后端日志都按大小轮转。

### 退出码语义

| 脚本 | 退出码 | 含义 |
| --- | --- | --- |
| `start.ps1` | 0 | 全部组件已运行（含幂等场景） |
| | 1 | 构建/启动/健康检查失败 |
| | 2 | 配置错误、前置条件缺失或计划任务安装失败 |
| | 3 | 端口被外部进程占用 |
| `stop.ps1` | 0 | 全部组件已停止 |
| | 1 | 有进程无法停止 |
| `status.ps1` | 0 | 后端、前端、watchdog、健康检查均正常 |
| | 1 | 降级或有组件停止 |
| `watchdog.ps1` | 0 | 收到停止请求或状态已移除，正常退出 |
| | 1 | watchdog 自身配置/运行错误 |
| | 2 | 重启预算耗尽，后端已停止待人工处理 |
| `close-pipeline.ps1` | 0 | 全部步骤成功或安全跳过 |
| | 1 | 采集/预警步骤失败 |
| | 2 | 日期/库配置错误 |
| `daily-batch.ps1` | 0 | 批量全部成功或安全跳过 |
| | 1 | 任一步失败（后续步骤未跑） |
| | 2 | 日期/库配置错误 |
| `backup.ps1` | 0 | 备份完成（业务库 skipped 不算失败） |
| | 1 | 至少一个数据库备份失败 |
| | 2 | 配置错误或磁盘空间不足 |
| `restore.ps1` | 0 | 恢复并校验通过 |
| | 1 | 恢复/校验失败 |
| | 2 | 找不到备份或参数错误 |
| | 3 | 未提供 `-Force`，拒绝覆盖生产库 |
| `restore-drill.ps1` | 0 | 临时恢复、哈希/行数/11 档校验全部通过 |
| | 1 | 校验失败（临时目录保留供排查） |
| | 2 | 找不到备份 |
| `db-check.ps1` | 0 | 校验通过 |
| | 1 | 校验失败 |
| | 2 | 数据库不存在 |
| `install-schedule.ps1` | 0 | 安装/卸载/查看成功 |
| | 1 | 计划任务注册失败 |
| | 2 | 时间参数非法 |

## 备份

`deploy/backup.ps1` 调用 `deploy/lib/db_tool.py`，使用 Python
`sqlite3.Connection.backup` 做在线一致备份，**不直接复制 WAL 库文件**。

```powershell
.\deploy\backup.ps1
.\deploy\backup.ps1 -BackupRoot D:\quant-backups -KeepDaily 7 -KeepWeekly 4
```

每次输出：

```text
<backup-root>/<yyyyMMdd-HHmmss>/
  canonical.db
  business.db          # 业务库存在时
  manifest.json
  backup.log
```

`manifest.json` 包含源路径、文件大小、sha256、SQLite 版本、耗时、逐表行数、
`integrity_check`、保留策略和日志。业务库不存在时明确写 `status: "skipped"`，不视为失败。

保留策略：按目录名时间倒序保留最近 7 个日备份，并额外保留最近 4 个不同 ISO 周的最新备份；
同一备份同时满足两类时只算一份。清理前先读 `manifest.json`，不会删最新备份。

定时备份默认每日 16:00，由 `install-schedule.ps1` 注册；保留数量可用
`-KeepDaily` / `-KeepWeekly` 覆盖。

## 恢复

正式恢复默认拒绝覆盖，必须显式 `-Force`：

```powershell
# 先停服务，再恢复最近备份（会自动为现有库做 pre-restore 安全副本）
.\deploy\stop.ps1
.\deploy\restore.ps1 -Force

# 指定备份目录/只恢复业务库
.\deploy\restore.ps1 -BackupDir C:\...\backups\20261206-011651 -Target business -Force

# 恢复后启动并检查
.\deploy\start.ps1
Invoke-RestMethod http://127.0.0.1:8000/health
```

恢复使用已校验备份的逐字节复制（`shutil.copyfile` + fsync），并在恢复后重新执行
`PRAGMA integrity_check`、manifest sha256、逐表 count、主键/`as_of` 唯一性、11 档合计与
业务引用完整性；任一项不通过即返回 1。恢复前默认把现有生产库在线备份为
`<db>.pre-restore-<timestamp>`；可用 `-NoSafetyCopy` 跳过。

恢复演练不碰生产库：

```powershell
.\deploy\restore-drill.ps1
.\deploy\restore-drill.ps1 -BackupDir C:\...\backups\20261206-011651 -ReportPath .\drill.json
```

演练会把备份复制到临时目录，校验通过后自动清理临时目录；失败时保留临时目录并返回 1。

### 校验口径

- `PRAGMA integrity_check` 必须为 `ok`。
- canonical：`stock_daily`、`limit_up_pool`、`fund_flow`、`sector_daily`、`lhb_seat`
  逐表行数与备份 manifest 一致。
- 业务库按实际表名：`paper_account`、`paper_order`、`paper_position`、`backtest_run`
  为必查表；`paper_trade` 若存在也校验。逐表行数一致，缺失的必查表会明确列出。
- `stock_daily` 主键重复数为 0。
- 所有行情表 `as_of` 非空；`stock_daily` 的 `(code, trade_date, as_of)` 不出现重复组。
- 取 `stock_daily` 最新交易日，11 档 `pct_chg` bucket 合计必须等于非空样本数。
- 业务表引用完整性：订单/持仓的 `account_id` 必须存在于 `paper_account`；
  若存在 `paper_trade`，其 `account_id`/`order_id` 也必须能关联到对应表。
  `backtest_run.run_id` 非空。

## 回滚

完整命令见 [`docs/rollback.md`](rollback.md)。核心原则：优先 `git revert -m 1 <merge_sha>` 保留历史；
硬回滚只切部署目录或临时分支到上一个 tag，绝不在 master 上 reset。

## 日志轮转

| 日志 | 写入者 | 轮转方式 | 默认保留 |
| --- | --- | --- | --- |
| `backend.log` | `deploy/lib/run_backend.py` | 10MB，RotatingFileHandler | 14 个文件 |
| `watchdog.log` / `watchdog-events.jsonl` | `watchdog.ps1` | 10MB，PowerShell 轮转 | 14 天 |
| `close-pipeline.log` | `close-pipeline.ps1` | 10MB | 14 天 |
| `backup.log` / `restore*.log` | 对应脚本 | 10MB | 14 天 |
| `start.log` / `stop.log` | 启动/停止脚本 | 10MB | 14 天 |

调整：设置 `QUANT_LOG_MAX_BYTES` 与 `QUANT_LOG_RETENTION_DAYS`，或运行
`.\deploy\logs.ps1` 主动轮转超限日志、清理过期轮转文件，并逐项打印
`rotated ...` / `removed ...` / `checked ...` 结果。PowerShell 轮转文件名形如
`watchdog.log.20261206-011500` 或 `watchdog-events.jsonl.20261206-011500`；
后端 Python handler 使用 `backend.log.1` 等编号文件。

## 故障排查

1. `status.ps1` 显示 stopped：先看 `start.log`，再确认端口是否被外部进程占用。
2. `/health` 失败：看 `backend.err.log`、`backend.log`；确认 canonical 库路径存在且可读。
3. 前端 404/空白：确认 `web/dist/index.html` 存在；重新运行 `npm run build`。
4. `/api` 502：静态服务器无法连后端；检查 `QUANT_BACKEND_PORT` 是否与前端代理目标一致。
5. watchdog 反复重启：看 `watchdog-events.jsonl` 的 `reason`/`exit_code`；修复后重新 `start.ps1`。
6. 备份慢：860MB 库约 15–20 秒属正常；确认备份盘剩余空间 ≥2GB。
7. 计划任务未触发：`install-schedule.ps1 -Action show` 查看 `NextRunTime`，并确认机器未休眠；
   若时间正常仍未执行，按「计划任务全局唯一」核对 action 指向的部署目录（`status.ps1` 不显示该路径）。
8. 恢复后校验失败：不要删除 `.pre-restore-*` 安全副本，先保留现场并检查 `restore.log`。

## 安全注意事项

- 不把 token、数据库口令、API key 写进仓库或脚本；本基线只使用本机 SQLite 与本地端口。
- 服务默认只监听 `127.0.0.1`；如改为 `0.0.0.0`，必须自行加防火墙/反向代理认证。
- 备份包含行情/业务数据，应放在受控目录并限制 ACL；不要把备份提交到 git。
- 正式恢复前必须停服，确认目标路径，并保留安全副本；默认拒绝无 `-Force` 的覆盖。
- 除收盘采集外，部署脚本不对 canonical 执行 `UPDATE/INSERT/DELETE`；`close-pipeline.ps1`
  的非 DryRun 写入是采集链路设计，详见「脚本与 canonical 访问」。
