# Health-check supervisor for the local backend.
#
# Exit codes:
#   0  stopped intentionally (stop.requested present) or backend state removed
#   1  watchdog configuration/startup error
#   2  restart budget exhausted; backend left stopped for manual inspection
#
# This script is normally started by deploy/start.ps1, not by hand.
param(
    [string]$HealthUrl = "",
    [int]$IntervalSeconds = 10,
    [int]$FailuresBeforeRestart = 3,
    [int]$BackoffBaseSeconds = 2,
    [int]$BackoffMaxSeconds = 60,
    [int]$StartupGraceSeconds = 20
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

Initialize-RunDirs
$runDir = Get-RunDir
$logDir = Get-LogDir
$watchdogLog = Join-Path $logDir "watchdog.log"
$eventLog = Join-Path $logDir "watchdog-events.jsonl"
    $statePath = Get-StatePath "backend.json"
$watchdogStatePath = Get-StatePath "watchdog.json"
$stopPath = Get-StatePath "stop.requested"
$script:Child = $null
$script:Failures = 0
$script:Restarts = 0
$script:Backoff = $BackoffBaseSeconds
$script:SelfLog = $watchdogLog

if (-not $HealthUrl) { $HealthUrl = Get-HealthUrl }

function Write-Event {
    param([string]$Reason, [string]$Detail = "", [int]$ExitCode = -1)
    $entry = [ordered]@{
        time = (Get-Date).ToString("o")
        reason = $Reason
        detail = $Detail
        exit_code = $ExitCode
        restarts = $script:Restarts
    }
    $json = ($entry | ConvertTo-Json -Compress)
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    Rotate-LogIfNeeded -Path $eventLog
    [System.IO.File]::AppendAllText($eventLog, $json + [Environment]::NewLine, $utf8)
    Write-DeployLog -LogPath $watchdogLog -Message "$Reason $Detail exit_code=$ExitCode restarts=$($script:Restarts)" -Level WARN
}

function Start-Backend {
    $python = Get-PythonExe
    $backendPort = [int](Get-ConfigValue "QUANT_BACKEND_PORT" "8000")
    $backendHost = Get-ConfigValue "QUANT_BACKEND_HOST" "127.0.0.1"
    $sourceDb = Get-CanonicalDb
    $businessDb = Get-BusinessDb
    $outLog = Join-Path $logDir "backend.log"
    $errLog = Join-Path $logDir "backend.err.log"
    $argsList = @(
        (Join-Path $PSScriptRoot "lib\run_backend.py"),
        "--host", $backendHost,
        "--port", "$backendPort",
        "--log-file", $outLog,
        "--log-level", (Get-ConfigValue "QUANT_BACKEND_LOG_LEVEL" "info"),
        "--max-bytes", (Get-ConfigValue "QUANT_LOG_MAX_BYTES" "10485760"),
        "--backups", (Get-ConfigValue "QUANT_LOG_RETENTION_DAYS" "14"),
        "--stop-file", $stopPath
    )
    $envMap = @{
        QUANT_SOURCE_DB = $sourceDb
        QUANT_BUSINESS_DB = $businessDb
        QUANT_DB = (Get-ConfigValue "QUANT_DB" (Join-Path $runDir "backend.duckdb"))
        QUANT_BACKEND_PORT = "$backendPort"
        PYTHONUNBUFFERED = "1"
    }
    $old = @{}
    foreach ($key in $envMap.Keys) {
        $old[$key] = [Environment]::GetEnvironmentVariable($key)
        [Environment]::SetEnvironmentVariable($key, $envMap[$key])
    }
    try {
        $proc = Start-Process -FilePath $python -ArgumentList $argsList `
            -WorkingDirectory (Get-RepoRoot) -RedirectStandardOutput $outLog `
            -RedirectStandardError $errLog -WindowStyle Hidden -PassThru
    } finally {
        foreach ($key in $old.Keys) {
            [Environment]::SetEnvironmentVariable($key, $old[$key])
        }
    }
    $state = [ordered]@{
        pid = $proc.Id
        start_time = (Get-ProcessStartTimeIso -ProcessId $proc.Id)
        host = $backendHost
        port = $backendPort
        health_url = $HealthUrl
        log = $outLog
        err_log = $errLog
        started_at = (Get-Date).ToString("o")
        owner = "watchdog"
    }
    Write-JsonFile -Path $statePath -Value $state
    Write-DeployLog -LogPath $watchdogLog -Message "started backend pid=$($proc.Id) port=$backendPort"
    $script:Child = $proc
    return $proc
}

function Stop-Backend {
    param([int]$TimeoutSeconds = 10)
    $state = Read-JsonFile -Path $statePath
    if ($state) {
        Stop-StateProcess -State $state -TimeoutSeconds $TimeoutSeconds -Log {
            param($m) Write-DeployLog -LogPath $watchdogLog -Message $m
        } | Out-Null
    }
    Remove-StateFile -Path $statePath
}

function Update-WatchdogState {
    param([string]$Status)
    $state = [ordered]@{
        pid = $PID
        status = $Status
        health_url = $HealthUrl
        interval_seconds = $IntervalSeconds
        failures = $script:Failures
        restarts = $script:Restarts
        updated_at = (Get-Date).ToString("o")
    }
    Write-JsonFile -Path $watchdogStatePath -Value $state
}

$exitCode = 0
try {
    Write-DeployLog -LogPath $watchdogLog -Message "watchdog started pid=$PID health=$HealthUrl"
    if ($env:QUANT_WATCHDOG_MAX_RESTARTS) {
        $script:MaxRestarts = [int]$env:QUANT_WATCHDOG_MAX_RESTARTS
    } else {
        $script:MaxRestarts = 10
    }
    $child = $null
    $state = Read-JsonFile -Path $statePath
    if ($state -and (Test-StateProcess -State $state -ExpectedFragments @("run_backend.py"))) {
        $child = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
    } else {
        $child = Start-Backend
    }
    $startedAt = Get-Date
    Update-WatchdogState -Status "running"

    while ($true) {
        for ($tick = 0; $tick -lt $IntervalSeconds; $tick++) {
            if (Test-Path -LiteralPath $stopPath) { break }
            Start-Sleep -Seconds 1
        }
        if (Test-Path -LiteralPath $stopPath) {
            Write-DeployLog -LogPath $watchdogLog -Message "stop requested; waiting for backend exit"
            $live = Read-JsonFile -Path $statePath
            if ($live -and (Test-PidAlive -ProcessId ([int]$live.pid))) {
                $deadline = (Get-Date).AddSeconds(15)
                while ((Get-Date) -lt $deadline -and (Test-PidAlive -ProcessId ([int]$live.pid))) {
                    Start-Sleep -Milliseconds 250
                }
            }
            Remove-StateFile -Path $statePath
            Update-WatchdogState -Status "stopped"
            $exitCode = 0
            break
        }
        $state = Read-JsonFile -Path $statePath
        $alive = $state -and (Test-StateProcess -State $state -ExpectedFragments @("run_backend.py"))
        $health = Invoke-Health -Url $HealthUrl -TimeoutSeconds 3
        if (-not $health) {
            $health = @{ ok = $false; body = $null; error = "health check returned no result" }
        }
        $grace = ((Get-Date) - $startedAt).TotalSeconds -lt $StartupGraceSeconds
        if (-not $alive) {
            $code = -1
            if ($state) {
                try {
                    $p = Get-Process -Id ([int]$state.pid) -ErrorAction Stop
                    $code = $p.ExitCode
                } catch {
                    $code = -1
                }
            }
            Write-Event -Reason "backend_exited" -Detail "process not alive" -ExitCode $code
            $script:Failures = [int]$FailuresBeforeRestart
        } elseif (-not $health.ok -and -not $grace) {
            $script:Failures++
            Write-DeployLog -LogPath $watchdogLog -Message "health failed ($($script:Failures)/$FailuresBeforeRestart): $($health.error)" -Level WARN
        } else {
            if ($script:Failures -gt 0) {
                Write-DeployLog -LogPath $watchdogLog -Message "health recovered"
            }
            $script:Failures = 0
            $script:Backoff = $BackoffBaseSeconds
        }
        if ($script:Failures -lt $FailuresBeforeRestart) {
            Update-WatchdogState -Status "running"
            continue
        }
        if ($script:Restarts -ge $script:MaxRestarts) {
            Write-Event -Reason "restart_budget_exhausted" -Detail "$($script:MaxRestarts) restarts" -ExitCode 2
            Stop-Backend
            Update-WatchdogState -Status "failed"
            $exitCode = 2
            break
        }
        $delay = [Math]::Min($BackoffMaxSeconds, $script:Backoff)
        Write-Event -Reason "restart_scheduled" -Detail "in ${delay}s" -ExitCode -1
        for ($tick = 0; $tick -lt $delay; $tick++) {
            if (Test-Path -LiteralPath $stopPath) { break }
            Start-Sleep -Seconds 1
        }
        if (Test-Path -LiteralPath $stopPath) { continue }
        Stop-Backend -TimeoutSeconds 5
        $script:Restarts++
        $script:Backoff = [Math]::Min($BackoffMaxSeconds, [Math]::Max(1, $script:Backoff * 2))
        try {
            $child = Start-Backend
        } catch {
            Write-Event -Reason "restart_failed" -Detail $_.Exception.Message -ExitCode -1
            continue
        }
        $startedAt = Get-Date
        $script:Failures = 0
        Update-WatchdogState -Status "running"
    }
} catch {
    Write-DeployLog -LogPath $watchdogLog -Message "fatal: $($_.Exception.Message)" -Level ERROR
    Write-Event -Reason "watchdog_error" -Detail $_.Exception.Message -ExitCode 1
    Update-WatchdogState -Status "failed"
    $exitCode = 1
} finally {
    if ($exitCode -ne 0) {
        Stop-Backend -TimeoutSeconds 5
    }
    Write-DeployLog -LogPath $watchdogLog -Message "watchdog exiting code=$exitCode"
}
exit $exitCode
