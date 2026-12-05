# Show the state of every component.
#
# Exit codes: 0 everything healthy, 1 degraded/stopped, 2 state unreadable.
param(
    [switch]$Json
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

Initialize-RunDirs
$runDir = Get-RunDir
$logDir = Get-LogDir
    $backendState = Get-StatePath "backend.json"
$frontendState = Get-StatePath "frontend.json"
$watchdogState = Get-StatePath "watchdog.json"
$backend = Read-JsonFile -Path $backendState
$frontend = Read-JsonFile -Path $frontendState
$watchdog = Read-JsonFile -Path $watchdogState
$backendPort = if ($backend -and $backend.port) {
    [int]$backend.port
} else {
    [int](Get-ConfigValue "QUANT_BACKEND_PORT" "8000")
}
$backendHost = if ($backend -and $backend.host) {
    [string]$backend.host
} else {
    Get-ConfigValue "QUANT_BACKEND_HOST" "127.0.0.1"
}
$frontendPort = if ($frontend -and $frontend.port) {
    [int]$frontend.port
} else {
    [int](Get-ConfigValue "QUANT_FRONTEND_PORT" "4173")
}
$frontendHost = if ($frontend -and $frontend.host) {
    [string]$frontend.host
} else {
    Get-ConfigValue "QUANT_FRONTEND_HOST" "127.0.0.1"
}
$healthUrl = "http://${backendHost}:${backendPort}/health"
$frontendUrl = "http://${frontendHost}:${frontendPort}"
$backendRunning = Test-StateProcess -State $backend -ExpectedFragments @("run_backend.py")
$frontendRunning = Test-StateProcess -State $frontend -ExpectedFragments @("serve.py")
$watchdogRunning = Test-StateProcess -State $watchdog -ExpectedFragments @("watchdog.ps1")
$health = Invoke-Health -Url $healthUrl
$frontendOk = $false
if ($frontendRunning) {
    try {
        $r = Invoke-WebRequest -Uri $frontendUrl -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        $frontendOk = $r.StatusCode -eq 200
    } catch { $frontendOk = $false }
}

$nextClose = $null
$nextBackup = $null
try {
    $close = Get-ScheduledTask -TaskName "QuantSystem-ClosePipeline" -TaskPath "\QuantSystem\" -ErrorAction SilentlyContinue
    if ($close) {
        $nextClose = (Get-ScheduledTaskInfo -TaskName "QuantSystem-ClosePipeline" -TaskPath "\QuantSystem\").NextRunTime
    }
    $backupTask = Get-ScheduledTask -TaskName "QuantSystem-Backup" -TaskPath "\QuantSystem\" -ErrorAction SilentlyContinue
    if ($backupTask) {
        $nextBackup = (Get-ScheduledTaskInfo -TaskName "QuantSystem-Backup" -TaskPath "\QuantSystem\").NextRunTime
    }
} catch { }

$report = [ordered]@{
    backend = [ordered]@{
        running = [bool]$backendRunning
        pid = if ($backendRunning) { $backend.pid } else { $null }
        port = $backendPort
        health_ok = [bool]$health.ok
        health = $health.body
        health_error = $health.error
        log = Join-Path $logDir "backend.log"
        err_log = Join-Path $logDir "backend.err.log"
    }
    frontend = [ordered]@{
        running = [bool]$frontendRunning
        http_ok = [bool]$frontendOk
        pid = if ($frontendRunning) { $frontend.pid } else { $null }
        port = $frontendPort
        url = $frontendUrl
        log = Join-Path $logDir "frontend.log"
    }
    watchdog = [ordered]@{
        running = [bool]$watchdogRunning
        pid = if ($watchdogRunning) { $watchdog.pid } else { $null }
        log = Join-Path $logDir "watchdog.log"
        stdout_log = Join-Path $logDir "watchdog.stdout.log"
        err_log = Join-Path $logDir "watchdog.err.log"
        events = Join-Path $logDir "watchdog-events.jsonl"
    }
    schedule = [ordered]@{
        close_next_run = $nextClose
        backup_next_run = $nextBackup
    }
    logs = $logDir
    run_dir = $runDir
}

if ($Json) {
    $report | ConvertTo-Json -Depth 8
} else {
    $healthDetail = if ($health.ok -and $backendRunning) {
        "status=$($health.body.status) backend=$($health.body.backend) rows=$($health.body.stock_daily_rows)"
    } elseif ($health.ok) {
        "backend not running (port may be served by another process)"
    } else {
        "error=$($health.error)"
    }
    $nextCloseText = if ($nextClose) { $nextClose.ToString("yyyy-MM-dd HH:mm") } else { "not installed" }
    $nextBackupText = if ($nextBackup) { $nextBackup.ToString("yyyy-MM-dd HH:mm") } else { "not installed" }
    Write-Host ("{0,-10} {1,-8} {2,-12} {3,-16} {4}" -f "COMPONENT", "STATE", "PID", "PORT", "DETAIL")
    Write-Host ("{0,-10} {1,-8} {2,-12} {3,-16} {4}" -f "backend", $(if ($backendRunning) { "running" } else { "stopped" }), $(if ($backendRunning) { $backend.pid } else { "-" }), $backendPort, $healthDetail)
    Write-Host ("{0,-10} {1,-8} {2,-12} {3,-16} {4}" -f "frontend", $(if ($frontendRunning) { "running" } else { "stopped" }), $(if ($frontendRunning) { $frontend.pid } else { "-" }), $frontendPort, $frontendUrl)
    Write-Host ("{0,-10} {1,-8} {2,-12} {3,-16} {4}" -f "watchdog", $(if ($watchdogRunning) { "running" } else { "stopped" }), $(if ($watchdogRunning) { $watchdog.pid } else { "-" }), "-", "health supervisor")
    Write-Host ""
    Write-Host "backend log : $(Join-Path $logDir 'backend.log')"
    Write-Host "frontend log: $(Join-Path $logDir 'frontend.log')"
    Write-Host "watchdog log: $(Join-Path $logDir 'watchdog.log')"
    Write-Host "close task  : $nextCloseText"
    Write-Host "backup task : $nextBackupText"
}

if ($backendRunning -and $frontendRunning -and $watchdogRunning -and $health.ok -and $frontendOk) {
    exit 0
}
exit 1
