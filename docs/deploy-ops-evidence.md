# 部署与运维基线证据（2026-12-06）

环境：Windows 10，Windows PowerShell 5.1，Python 3.14.7，SQLite 3.50.4，
Node.js v24.14.0。仓库 `C:/Users/qiaozhilaoge/orca/workspaces/quant-system/deploy-ops-baseline`，
开发时基线 `a547de9`，提交前已 rebase 到最新 `origin/master` `cd11dce`。

## 1. 一键启动 / 幂等 / 状态

命令：

```powershell
$env:QUANT_RUN_DIR=".run-final"
$env:QUANT_LOG_DIR=".run-final/logs"
$env:QUANT_BACKEND_PORT="8010"
$env:QUANT_FRONTEND_PORT="4174"
$env:QUANT_DB=".run-final/backend.duckdb"
.\deploy\start.ps1 -SkipBuild
.\deploy\status.ps1
```

输出（2026-12-06 01:44:05）：

```text
2026-12-06 01:44:03 [INFO] backend healthy: ok backend=duckdb rows=8
2026-12-06 01:44:04 [INFO] frontend started pid=44868 port=4174
2026-12-06 01:44:05 [INFO] watchdog started pid=47096
2026-12-06 01:44:05 [INFO] start complete backend=http://127.0.0.1:8010 frontend=http://127.0.0.1:4174

COMPONENT  STATE    PID          PORT             DETAIL
backend    running  37696        8010             status=ok backend=duckdb rows=8
frontend   running  44868        4174             http://127.0.0.1:4174
watchdog   running  47096        -                health supervisor

backend log : .../.run-final/logs/backend.log
frontend log: .../.run-final/logs/frontend.log
watchdog log: .../.run-final/logs/watchdog.log
close task  : not installed
backup task : not installed
```

幂等验证（第二次启动）：

```text
2026-12-06 01:15:06 [INFO] already running backend_pid=35048 frontend_pid=39784 health=True
already running: backend=http://127.0.0.1:8010 frontend=http://127.0.0.1:4174
```

前端 SPA fallback 与 `/api` 代理：

```text
(Invoke-WebRequest http://127.0.0.1:4174/alerts -UseBasicParsing).StatusCode  -> 200
(Invoke-RestMethod  http://127.0.0.1:4174/api/health).status                   -> ok
```

## 2. 健康守护演练

操作：读取 `.run-final/backend.json` 的 PID，直接 `Stop-Process -Force`，然后轮询
`/health` 直到恢复。

命令：

```powershell
$old = (Get-Content .run-final/backend.json -Raw | ConvertFrom-Json).pid
$t0 = Get-Date
Stop-Process -Id $old -Force
# 轮询 /health，记录新 PID 与恢复时间
```

输出（2026-12-06 01:52:10，独立复测；kill 后轮询到 `/health` 恢复）：

```text
killed_at=2026-12-06 01:52:10.570 old_pid=28324 new_pid=34148 recovered_after=10.1s health=ok
```

`watchdog-events.jsonl`：

```json
{"time":"2026-12-06T01:52:17.3920192+08:00","reason":"backend_exited","detail":"process not alive","exit_code":-1,"restarts":0}
{"time":"2026-12-06T01:52:17.3994231+08:00","reason":"restart_scheduled","detail":"in 2s","exit_code":-1,"restarts":0}
```

`watchdog.log`：

```text
2026-12-06 01:52:17 [WARN] backend_exited process not alive exit_code=-1 restarts=0
2026-12-06 01:52:17 [WARN] restart_scheduled in 2s exit_code=-1 restarts=0
2026-12-06 01:52:19 [INFO] started backend pid=34148 port=8010
```

后端日志确认新进程完成启动：

```text
2026-12-06 01:52:20,133 INFO uvicorn.error: Started server process [1812]
2026-12-06 01:52:20,269 INFO uvicorn.error: Application startup complete.
2026-12-06 01:52:20,270 INFO uvicorn.error: Uvicorn running on http://127.0.0.1:8010 (Press CTRL+C to quit)
2026-12-06 01:52:20,669 INFO uvicorn.access: 127.0.0.1:58362 - "GET /health HTTP/1.1" 200
```

恢复后 `status.ps1`（使用同一 `QUANT_RUN_DIR`）：

```text
backend    running  34148        8010             status=ok backend=duckdb rows=8
frontend   running  36508        4174             http://127.0.0.1:4174
watchdog   running  46036        -                health supervisor
STATUS_EXIT=0
```

## 3. 优雅停止

命令：

```powershell
.\deploy\stop.ps1
```

输出（2026-12-06 01:44:21）：

```text
2026-12-06 01:44:21 [INFO] stop requested
2026-12-06 01:44:21 [INFO] frontend exited gracefully
2026-12-06 01:44:21 [INFO] backend exited gracefully
2026-12-06 01:44:22 [INFO] stop complete
```

后端日志：

```text
2026-12-06 01:44:21,669 INFO quant.deploy: stop file detected
2026-12-06 01:44:21,712 INFO uvicorn.error: Shutting down
2026-12-06 01:44:21,821 INFO uvicorn.error: Waiting for application shutdown.
2026-12-06 01:44:21,821 INFO uvicorn.error: Application shutdown complete.
```

## 4. 收盘调度演练

不真实抓数，仅验证命令拼装与 CLI 可用性：

```powershell
.\deploy\close-pipeline.ps1 -Date 2026-12-04 -DryRun
```

输出：

```text
2026-12-06 01:39:18 [INFO] close pipeline start date=2026-12-04 dry_run=True datasets=stock_daily,limit_up_pool,fund_flow,sector_daily,lhb_seat source=akshare
2026-12-06 01:39:18 [INFO] dry-run: python -m data.pipeline.run --date 2026-12-04 --db C:\Users\qiaozhilaoge\orca\quant-data\quant.db --source akshare --dataset stock_daily ...
2026-12-06 01:39:19 [INFO] dry-run: python -m alerts.runner run --date 2026-12-04 --db C:\Users\qiaozhilaoge\orca\quant-data\quant.db --out .../.run-final/alerts.sqlite
2026-12-06 01:39:19 [INFO] close pipeline end failed=0
```

计划任务安装/查看/卸载：

```text
installed QuantSystem-ClosePipeline
installed QuantSystem-Backup
close task runs weekdays at 15:30 (Asia/Shanghai); backup daily at 16:00

Name                      State NextRunTime
QuantSystem-ClosePipeline Ready 2026/12/7 15:30:30
QuantSystem-Backup        Ready 2026/12/6 16:00:00

removed QuantSystem-ClosePipeline
removed QuantSystem-Backup
```

演练结束后已卸载临时计划任务。

## 5. 在线备份（双库）

业务库使用 `.run-final/paper-evidence.db`（由 `paper.store` 建表，含 1 个账户、1 笔订单、
1 个持仓、1 个回测记录），canonical 仍为生产库只读源。

命令：

```powershell
$env:QUANT_BUSINESS_DB="$PWD\.run-final\paper-evidence.db"
.\deploy\backup.ps1 -BackupRoot "C:/Users/qiaozhilaoge/orca/quant-data/backups"
```

输出（2026-12-06 01:45:57 → 01:46:15）：

```text
canonical: ok size=906465280 sha256=a98788f8d2a4e021dcdc9dd12aa96d16f930b61281ee7907fa30f13ddd7d0cc4 elapsed=17.438s
business: ok size=110592 sha256=20c2ad946740a56bd503f871b251c0d930fccf5c22fafd3fe3f3bc6db1d264f5 elapsed=0.027s
{"backup_dir": "C:\\Users\\qiaozhilaoge\\orca\\quant-data\\backups\\20261206-014557", "exit_code": 0, "pruned": []}
```

manifest 关键字段：

```json
{
  "sqlite_version": "3.50.4",
  "retention": {"daily": 7, "weekly": 4},
  "databases": {
    "canonical": {"status": "ok", "size_bytes": 906465280, "elapsed_seconds": 17.438},
    "business": {"status": "ok", "size_bytes": 110592, "elapsed_seconds": 0.027}
  }
}
```

业务库不存在时（默认 `data/paper.db` 尚未创建）输出：

```text
business: skipped (missing .../data/paper.db)
{"exit_code": 0}
```

## 6. 恢复演练与对照

命令：

```powershell
.\deploy\restore-drill.ps1 `
  -BackupRoot "C:/Users/qiaozhilaoge/orca/quant-data/backups" `
  -BackupDir "C:/Users/qiaozhilaoge/orca/quant-data/backups/20261206-014557" `
  -ReportPath ".run-final/final-drill.json"
```

输出（2026-12-06 01:46:19 → 01:46:38；应用更严格的恢复校验后于 01:55:56 复跑，退出码 0）：

```text
canonical: backup_sha256 == restored_sha256 == a98788f8d2a4e021dcdc9dd12aa96d16f930b61281ee7907fa30f13ddd7d0cc4
business : backup_sha256 == restored_sha256 == 20c2ad946740a56bd503f871b251c0d930fccf5c22fafd3fe3f3bc6db1d264f5
{"ok": true, "temp_cleaned": true}
```

### 备份前 / 恢复后逐表对照

canonical（`PRAGMA integrity_check=ok`）：

| 表 | 备份 manifest | 恢复后 | 一致 |
| --- | ---: | ---: | --- |
| `stock_daily` | 2291207 | 2291207 | 是 |
| `limit_up_pool` | 94524 | 94524 | 是 |
| `fund_flow` | 3727190 | 3727190 | 是 |
| `sector_daily` | 98634 | 98634 | 是 |
| `lhb_seat` | 16868 | 16868 | 是 |

业务库（`PRAGMA integrity_check=ok`）：

| 表 | 备份 manifest | 恢复后 | 一致 |
| --- | ---: | ---: | --- |
| `paper_account` | 1 | 1 | 是 |
| `paper_order` | 1 | 1 | 是 |
| `paper_position` | 1 | 1 | 是 |
| `backtest_run` | 1 | 1 | 是 |
| `paper_trade` | 不存在 | 不存在 | 是（可选表） |

关键口径：

```text
stock_daily 主键重复 = 0
stock_daily as_of 空值 = 0
stock_daily (code, trade_date, as_of) 重复组 = 0
limit_up_pool / fund_flow / sector_daily / lhb_seat as_of 空值 = 0
业务库 orphan_orders = 0, orphan_positions = 0, backtest_run_null_run_id = 0
```

11 档 bucket（交易日 `2026-12-04`，恢复后样本 1556）：

| 档位 | 数量 |
| --- | ---: |
| `<=-10` | 18 |
| `-10~-7` | 127 |
| `-7~-5` | 338 |
| `-5~-3` | 540 |
| `-3~-1` | 319 |
| `-1~1` | 106 |
| `1~3` | 57 |
| `3~5` | 22 |
| `5~7` | 7 |
| `7~10` | 13 |
| `>=10` | 9 |
| **合计** | **1556** |

`sum_matches_sample=true`。

## 7. 回滚演练

完整命令与输出见 [`docs/rollback.md`](rollback.md) 第 3 节。摘要：

```text
pre_tree=c52833e7a9c4bbbfe774e106fcf81d57ae19e80a
merged_tree=997607eb72d281ab82e273cb4f81897d22dd52fb
post_tree=c52833e7a9c4bbbfe774e106fcf81d57ae19e80a
pre_matches_post=True

rollback branch: rollback/contracts-v0.4
head=65fc8f4 tag=f859ab9
head_tree=e840fd5f5665c2cfa328ae9782f32472fb265784
tag_tree=e840fd5f5665c2cfa328ae9782f32472fb265784
```

临时 worktree/分支已清理，`master` 仍为 `d7f910a`（演练时基线；本次开发分支基于
最新 `origin/master` `a547de9`）。

## 8. 日志轮转

```powershell
.\deploy\logs.ps1
```

输出：

```text
checked backend.err.log
checked backend.log
checked backend.stdout.log
checked backup.log
checked close-pipeline.log
checked frontend.err.log
checked frontend.log
checked start.log
checked stop.log
checked watchdog.err.log
checked watchdog-events.jsonl
checked watchdog.log
checked watchdog.stdout.log
```

后端 `backend.log` 由 `RotatingFileHandler(maxBytes=10MB, backupCount=14)` 写入；
watchdog/调度/备份日志与 `watchdog-events.jsonl` 由 PowerShell 助手按 10MB 轮转，保留 14 天。

## 9. 仓库检查

```text
python -m ruff check . -> All checks passed
python -m pytest tests --junitxml=.run-final\junit-rebased.xml
  tests=707 failures=0 errors=0 skipped=0 time=71.026
ruff check . -> All checks passed

python -m pytest deploy/tests -q -> 6 passed
python -m ruff check deploy -> All checks passed
```

运行态与备份均在 `.run-final/` / 仓库外，`git status --short` 不包含数据库、日志或备份。

## 跟进复验（2026-12-06）

针对 item 43 的三处残余复验：默认安装调度、计划任务真触发、日志轮转实测。
环境：Windows 10，Windows PowerShell 5.1，Python 3.14.7，SQLite 3.50.4；
仓库 `C:/Users/qiaozhilaoge/orca/workspaces/quant-system/deploy-ops-hardening`，
基线 `origin/master` `8f28f61`。

### 10.1 一键启动默认安装调度 / 幂等 / 停止语义

命令（备用端口与独立 run dir）：

```powershell
$env:QUANT_RUN_DIR="$PWD\.run-start"
$env:QUANT_LOG_DIR="$PWD\.run-start\logs"
$env:QUANT_BACKEND_PORT="8021"
$env:QUANT_FRONTEND_PORT="4181"
$env:QUANT_DB="$PWD\.run-start\backend.duckdb"
.\deploy\start.ps1 -SkipBuild -SkipWatchdog
.\deploy\status.ps1
```

输出：

```text
2026-12-06 02:18:14 [INFO] start requested repo=...\deploy-ops-hardening run=...\.run-start
installed QuantSystem-ClosePipeline
installed QuantSystem-Backup
close task runs weekdays at 15:30 (Asia/Shanghai); backup daily at 16:00
2026-12-06 02:18:21 [INFO] scheduled tasks installed
2026-12-06 02:18:21 [INFO] start complete backend=http://127.0.0.1:8021 frontend=http://127.0.0.1:4181

COMPONENT  STATE    PID          PORT             DETAIL
backend    running  45220        8021             status=ok backend=duckdb rows=8
frontend   running  12916        4181             http://127.0.0.1:4181
watchdog   stopped  -            -                health supervisor
close task  : 2026-12-07 15:30
backup task : 2026-12-06 16:00
```

本次用 `-SkipWatchdog` 只验证进程与调度，因此 `watchdog` 显示 stopped、`status.ps1` 退出码 1
符合预期；完整三组件启动沿用原有基线证据。

第二次启动（幂等，仍会刷新任务）：

```text
2026-12-06 02:18:25 [INFO] start requested repo=... run=...\.run-start
2026-12-06 02:18:26 [INFO] already running backend_pid=45220 frontend_pid=12916 health=True
installed QuantSystem-ClosePipeline
installed QuantSystem-Backup
2026-12-06 02:18:26 [INFO] scheduled tasks installed
already running: backend=http://127.0.0.1:8021 frontend=http://127.0.0.1:4181
START2_EXIT=0
```

`-InstallSchedule` 旧用法仍可用，并提示已 deprecated：

```text
2026-12-06 02:22:43 [WARN] -InstallSchedule is deprecated; scheduled tasks are installed by default
2026-12-06 02:22:44 [INFO] scheduled tasks installed
```

`stop.ps1 -KeepSchedule` 保留任务：

```text
2026-12-06 02:18:28 [INFO] stop requested
2026-12-06 02:18:29 [INFO] frontend exited gracefully
2026-12-06 02:18:29 [INFO] backend exited gracefully
2026-12-06 02:18:29 [INFO] scheduled tasks kept (-KeepSchedule)
2026-12-06 02:18:29 [INFO] stop complete
STOP_KEEP_EXIT=0
```

`-NoSchedule` 只起进程；随后默认 `stop.ps1` 卸载任务：

```text
2026-12-06 02:18:36 [INFO] schedule installation skipped (-NoSchedule)
START_NOSCHED_EXIT=0
removed QuantSystem-ClosePipeline
removed QuantSystem-Backup
STOP_EXIT=0
```

### 10.2 计划任务真触发（close dry-run + backup）

安装任务（close 任务加 `-DryRun`；backup 为真实备份）：

```powershell
$env:QUANT_RUN_DIR="$PWD\.run-drill-final"
$env:QUANT_LOG_DIR="$PWD\.run-drill-final\logs"
.\deploy\install-schedule.ps1 -Action install -DryRun `
  -CanonicalDb "C:/Users/qiaozhilaoge/orca/quant-data/quant.db" `
  -BusinessDb "$PWD\.run-drill-final\paper-drill.db" `
  -RunDir "$PWD\.run-drill-final" -LogDir "$PWD\.run-drill-final\logs"
Start-ScheduledTask -TaskName QuantSystem-ClosePipeline -TaskPath "\QuantSystem\"
```

`Get-ScheduledTaskInfo`（轮询到 Ready 后再取一次；`LastRunTime` 记录的是任务启动时间，
日志时间可能滞后数秒，两者不要求相同）：

```text
state=Ready last_run=2026-12-06 02:27:27 last_result=0
```

`close-pipeline.log` 本次关键行（PID 即计划任务拉起的 PowerShell 进程）：

```text
2026-12-06 02:27:37 [INFO] close pipeline start date=2026-12-06 dry_run=True datasets=stock_daily,limit_up_pool,fund_flow,sector_daily,lhb_seat source=akshare pid=44096 run=...\.run-drill-final
2026-12-06 02:27:38 [INFO] close pipeline end failed=0
```

触发 backup 任务：

```powershell
Start-ScheduledTask -TaskName QuantSystem-Backup -TaskPath "\QuantSystem\"
```

备份任务 action 固化了 `-BackupRoot C:\Users\qiaozhilaoge\orca\quant-data\backups`
（仓库外），不继承当前 shell 的 `QUANT_BACKUP_DIR`。

```text
state=Ready last_run=2026-12-06 02:27:27 last_result=0
2026-12-06 02:27:48 [INFO] backup start root=C:\Users\qiaozhilaoge\orca\quant-data\backups canonical=C:/Users/qiaozhilaoge/orca/quant-data/quant.db business=...\.run-drill-final\paper-drill.db pid=30896 run=...\.run-drill-final
2026-12-06 02:28:19 [INFO] canonical: ok size=965767168 sha256=111a4ae8728a8c36a176ff8bd9a9463bb7f1339148336b24445dbf7172a8735c elapsed=30.396s
2026-12-06 02:28:19 [INFO] business: ok size=110592 sha256=332f0a2ebe4c3787f84472395f1ed8bec52a5a33d79641824d25c580a0ffeb0d elapsed=0.167s
2026-12-06 02:28:19 [INFO] backup end code=0
```

新备份目录 `C:\Users\qiaozhilaoge\orca\quant-data\backups\20261206-022748`：

```text
Name             Length
backup.log          732
business.db      110592
canonical.db  965767168
manifest.json      3577

canonical status=ok integrity=ok size=965767168 sha=111a4ae8728a8c36a176ff8bd9a9463bb7f1339148336b24445dbf7172a8735c
business  status=ok integrity=ok size=110592 sha=332f0a2ebe4c3787f84472395f1ed8bec52a5a33d79641824d25c580a0ffeb0d
stock_daily=2554760 fund_flow=3727190
```

演练后清理：

```text
removed QuantSystem-ClosePipeline
removed QuantSystem-Backup
UNINSTALL_EXIT=0
```

### 10.3 日志轮转实测

临时目录 `.run-rotation2`，`QUANT_LOG_MAX_BYTES=10485760`、`QUANT_LOG_RETENTION_DAYS=14`。
造 11,000,000 字节的 `rotation-test.log`、15 天前的 `old.log.20261101-000000`、
1 天前的 `recent.log.20261205-000000` 后运行（`logs.ps1` 先清理过期文件，再轮转当前超限日志）。
前后状态：

```text
BEFORE
old.log.20261101-000000                 15 2026/11/21 2:17:48
recent.log.20261205-000000              18 2026/12/5 2:17:48
rotation-test.log                 11000000 2026/12/6 2:17:47
rotation-test.log.20261206-021744 11000000 2026/12/6 2:17:44
```

命令与输出：

```powershell
$env:QUANT_RUN_DIR="$PWD\.run-rotation2"
$env:QUANT_LOG_DIR="$PWD\.run-rotation2"
$env:QUANT_LOG_MAX_BYTES="10485760"
$env:QUANT_LOG_RETENTION_DAYS="14"
.\deploy\logs.ps1
```

```text
rotated rotation-test.log size=11000000 -> rotation-test.log.20261206-021748 size=11000000
removed old.log.20261101-000000 last_write=2026-11-21 02:17:48 (retention=14d)
EXIT=0

AFTER
recent.log.20261205-000000              18 2026/12/5 2:17:48
rotation-test.log.20261206-021744 11000000 2026/12/6 2:17:44
rotation-test.log.20261206-021748 11000000 2026/12/6 2:17:47
```

结论：超限文件被移为带时间戳的轮转文件；15 天前的轮转文件被删除，1 天前的保留。
