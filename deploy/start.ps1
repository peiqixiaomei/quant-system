# Start the local quant-system stack: backend + built frontend + watchdog.
# By default it also installs/refreshes the close-pipeline and backup tasks.
#
# Exit codes:
#   0  all components running (or already running)
#   1  backend/frontend failed to start or health check timed out
#   2  invalid configuration, missing prerequisite, or task install failed
#   3  port conflict caused by a foreign process
#
# Run once from any directory:
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy/start.ps1
param(
    [switch]$SkipBuild,
    [switch]$SkipWatchdog,
    [switch]$NoSchedule,
    [switch]$InstallSchedule,
    [int]$TimeoutSeconds = 90
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

Initialize-RunDirs
$runDir = Get-RunDir
$logDir = Get-LogDir
$startLog = Join-Path $logDir "start.log"
$backendState = Get-StatePath "backend.json"
$frontendState = Get-StatePath "frontend.json"
$watchdogState = Get-StatePath "watchdog.json"
$stopPath = Get-StatePath "stop.requested"
$backendPort = [int](Get-ConfigValue "QUANT_BACKEND_PORT" "8000")
$frontendPort = [int](Get-ConfigValue "QUANT_FRONTEND_PORT" "4173")
$backendHost = Get-ConfigValue "QUANT_BACKEND_HOST" "127.0.0.1"
$frontendHost = Get-ConfigValue "QUANT_FRONTEND_HOST" "127.0.0.1"
$healthUrl = Get-HealthUrl
$frontendUrl = Get-FrontendUrl
$python = Get-PythonExe
$npm = Get-NpmExe
$node = Get-NodeExe
$repo = Get-RepoRoot
$backendLog = Join-Path $logDir "backend.log"
$backendOutLog = Join-Path $logDir "backend.stdout.log"
$backendErr = Join-Path $logDir "backend.err.log"
$frontendLog = Join-Path $logDir "frontend.log"
$frontendErr = Join-Path $logDir "frontend.err.log"
$watchdogLog = Join-Path $logDir "watchdog.log"

function Fail {
    param([int]$Code, [string]$Message)
    Write-DeployLog -LogPath $startLog -Message $Message -Level ERROR -Echo
    exit $Code
}

function Test-CommandExists {
    param([string]$Name)
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Install-ScheduleTasks {
    if ($NoSchedule) {
        Write-DeployLog -LogPath $startLog -Message "schedule installation skipped (-NoSchedule)"
        return
    }
    if ($InstallSchedule) {
        Write-DeployLog -LogPath $startLog -Message "-InstallSchedule is deprecated; scheduled tasks are installed by default" -Level WARN
    }
    $installer = Join-Path $PSScriptRoot "install-schedule.ps1"
    try {
        & $installer -Action install -CanonicalDb (Get-CanonicalDb) -BusinessDb (Get-BusinessDb) `
            -RunDir $runDir -LogDir $logDir -BackupRoot (Get-BackupRoot)
        $code = $LASTEXITCODE
    } catch {
        Write-DeployLog -LogPath $startLog -Message "scheduled task installation failed: $($_.Exception.Message)" -Level ERROR -Echo
        exit 2
    }
    if ($code -ne 0) {
        Write-DeployLog -LogPath $startLog -Message "scheduled task installation failed code=$code; services remain running" -Level ERROR -Echo
        exit 2
    }
    Write-DeployLog -LogPath $startLog -Message "scheduled tasks installed"
}

Write-DeployLog -LogPath $startLog -Message "start requested repo=$repo run=$runDir" -Echo

if ($NoSchedule -and $InstallSchedule) {
    Fail 2 "-NoSchedule and -InstallSchedule cannot be used together"
}
if (-not (Test-CommandExists $python) -and -not (Test-Path -LiteralPath $python)) {
    Fail 2 "python not found: $python"
}
if (-not (Test-CommandExists $npm) -and -not (Test-Path -LiteralPath $npm)) {
    Fail 2 "npm not found: $npm"
}
if (-not (Test-CommandExists $node) -and -not (Test-Path -LiteralPath $node)) {
    Fail 2 "node not found: $node"
}
if (-not (Test-Path -LiteralPath (Get-CanonicalDb))) {
    Fail 2 "canonical database missing: $(Get-CanonicalDb)"
}

$backend = Read-JsonFile -Path $backendState
$frontend = Read-JsonFile -Path $frontendState
$watchdog = Read-JsonFile -Path $watchdogState
$backendRunning = Test-StateProcess -State $backend -ExpectedFragments @("run_backend.py")
$frontendRunning = Test-StateProcess -State $frontend -ExpectedFragments @("serve.py")
$watchdogRunning = Test-StateProcess -State $watchdog -ExpectedFragments @("watchdog.ps1")

if ($backendRunning -and $frontendRunning -and ($watchdogRunning -or $SkipWatchdog)) {
    $health = Invoke-Health -Url $healthUrl
    Write-DeployLog -LogPath $startLog -Message "already running backend_pid=$($backend.pid) frontend_pid=$($frontend.pid) health=$($health.ok)" -Echo
    Install-ScheduleTasks
    Write-Host "already running: backend=http://${backendHost}:${backendPort} frontend=$frontendUrl"
    exit 0
}

if (Test-Path -LiteralPath $stopPath) {
    Remove-Item -LiteralPath $stopPath -Force
}
$staleBackend = Read-JsonFile -Path $backendState
if ($staleBackend -and -not $backendRunning) {
    Remove-StateFile -Path $backendState
}
$staleFrontend = Read-JsonFile -Path $frontendState
if ($staleFrontend -and -not $frontendRunning) {
    Remove-StateFile -Path $frontendState
}
$staleWatchdog = Read-JsonFile -Path $watchdogState
if ($staleWatchdog -and -not $watchdogRunning) {
    Remove-StateFile -Path $watchdogState
}

if (-not $SkipBuild) {
    if (-not (Test-Path -LiteralPath (Join-Path $repo "web\node_modules"))) {
        Write-DeployLog -LogPath $startLog -Message "installing web dependencies with npm ci"
        $code = Invoke-Native -FilePath $npm -Arguments @("ci") `
            -WorkingDirectory (Join-Path $repo "web") `
            -OnLine { param($line) Write-DeployLog -LogPath $startLog -Message "  $line" }
        if ($code -ne 0) { Fail 1 "npm ci failed" }
    }
    Write-DeployLog -LogPath $startLog -Message "building frontend"
    $code = Invoke-Native -FilePath $npm -Arguments @("run", "build") `
        -WorkingDirectory (Join-Path $repo "web") `
        -OnLine { param($line) Write-DeployLog -LogPath $startLog -Message "  $line" }
    if ($code -ne 0) { Fail 1 "npm run build failed" }
}
if (-not (Test-Path -LiteralPath (Join-Path $repo "web\dist\index.html"))) {
    Fail 2 "web/dist/index.html missing; run without -SkipBuild first"
}

if (-not $backendRunning) {
    if (Test-HttpPort -HostName $backendHost -Port $backendPort) {
        Fail 3 "port $backendPort is already used by another process"
    }
    $sourceDb = Get-CanonicalDb
    $businessDb = Get-BusinessDb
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
        $proc = Start-Process -FilePath $python -ArgumentList @(
            (Join-Path $PSScriptRoot "lib\run_backend.py"),
            "--host", $backendHost, "--port", "$backendPort",
            "--log-file", $backendLog,
            "--log-level", (Get-ConfigValue "QUANT_BACKEND_LOG_LEVEL" "info"),
            "--max-bytes", (Get-ConfigValue "QUANT_LOG_MAX_BYTES" "10485760"),
            "--backups", (Get-ConfigValue "QUANT_LOG_RETENTION_DAYS" "14"),
            "--stop-file", $stopPath
        ) -WorkingDirectory $repo -RedirectStandardOutput $backendOutLog `
            -RedirectStandardError $backendErr -WindowStyle Hidden -PassThru
    } finally {
        foreach ($key in $old.Keys) {
            [Environment]::SetEnvironmentVariable($key, $old[$key])
        }
    }
    $backend = [ordered]@{
        pid = $proc.Id
        start_time = (Get-ProcessStartTimeIso -ProcessId $proc.Id)
        host = $backendHost
        port = $backendPort
        health_url = $healthUrl
        log = $backendLog
        err_log = $backendErr
        started_at = (Get-Date).ToString("o")
        owner = "start"
    }
    Write-JsonFile -Path $backendState -Value $backend
    Write-DeployLog -LogPath $startLog -Message "backend started pid=$($proc.Id) port=$backendPort"
}

$health = Wait-ForHealth -Url $healthUrl -TimeoutSeconds $TimeoutSeconds
if (-not $health.ok) {
    Fail 1 "backend health did not become ready: $($health.error)"
}
Write-DeployLog -LogPath $startLog -Message "backend healthy: $($health.body.status) backend=$($health.body.backend) rows=$($health.body.stock_daily_rows)"

if (-not $frontendRunning) {
    if (Test-HttpPort -HostName $frontendHost -Port $frontendPort) {
        Fail 3 "port $frontendPort is already used by another process"
    }
    $proc = Start-Process -FilePath $python -ArgumentList @(
        (Join-Path $PSScriptRoot "lib\serve.py"),
        "--dist", (Join-Path $repo "web\dist"),
        "--host", $frontendHost,
        "--port", "$frontendPort",
        "--backend", "http://${backendHost}:${backendPort}",
        "--stop-file", $stopPath
    ) -WorkingDirectory $repo -RedirectStandardOutput $frontendLog `
        -RedirectStandardError $frontendErr -WindowStyle Hidden -PassThru
    $frontend = [ordered]@{
        pid = $proc.Id
        start_time = (Get-ProcessStartTimeIso -ProcessId $proc.Id)
        host = $frontendHost
        port = $frontendPort
        url = $frontendUrl
        log = $frontendLog
        err_log = $frontendErr
        started_at = (Get-Date).ToString("o")
        owner = "start"
    }
    Write-JsonFile -Path $frontendState -Value $frontend
    Write-DeployLog -LogPath $startLog -Message "frontend started pid=$($proc.Id) port=$frontendPort"
}

$frontendDeadline = (Get-Date).AddSeconds(30)
$frontendReady = $false
while ((Get-Date) -lt $frontendDeadline) {
    try {
        $response = Invoke-WebRequest -Uri $frontendUrl -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        if ($response.StatusCode -eq 200) { $frontendReady = $true; break }
    } catch {
        Start-Sleep -Milliseconds 500
    }
}
if (-not $frontendReady) {
    Fail 1 "frontend did not become ready at $frontendUrl"
}

if (-not $SkipWatchdog -and -not $watchdogRunning) {
    $watchdogScript = Join-Path $PSScriptRoot "watchdog.ps1"
    $watchdogOut = Join-Path $logDir "watchdog.stdout.log"
    $watchdogErr = Join-Path $logDir "watchdog.err.log"
    $proc = Start-Process -FilePath (Get-PowerShellExe) -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $watchdogScript,
        "-HealthUrl", $healthUrl
    ) -WorkingDirectory $repo -RedirectStandardOutput $watchdogOut `
        -RedirectStandardError $watchdogErr -WindowStyle Hidden -PassThru
    $watchdog = [ordered]@{
        pid = $proc.Id
        start_time = (Get-ProcessStartTimeIso -ProcessId $proc.Id)
        health_url = $healthUrl
        log = $watchdogOut
        started_at = (Get-Date).ToString("o")
        owner = "start"
    }
    Write-JsonFile -Path $watchdogState -Value $watchdog
    Write-DeployLog -LogPath $startLog -Message "watchdog started pid=$($proc.Id)"
}

Install-ScheduleTasks

Write-DeployLog -LogPath $startLog -Message "start complete backend=http://${backendHost}:${backendPort} frontend=$frontendUrl" -Echo
Write-Host ""
Write-Host "backend : http://${backendHost}:${backendPort}"
Write-Host "frontend: $frontendUrl"
Write-Host "health  : $healthUrl"
Write-Host "logs    : $logDir"
exit 0
