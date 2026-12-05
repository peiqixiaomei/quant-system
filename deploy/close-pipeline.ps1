# Scheduled post-close job runner.
#
# Exit codes:
#   0  all requested steps succeeded or skipped safely
#   1  a collection/alert step failed
#   2  invalid configuration or missing database
#
# Intended to be invoked by Windows Task Scheduler (see deploy/install-schedule.ps1)
# or by ``deploy/start.ps1``.  It never writes to canonical data when -DryRun is
# used; without -DryRun it writes through data.pipeline.run by design.
param(
    [string]$Date = "",
    [string]$CanonicalDb = "",
    [string]$RunDir = "",
    [string]$LogDir = "",
    [switch]$DryRun,
    [switch]$SkipCollect,
    [switch]$SkipAlerts
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

if ($RunDir) { $env:QUANT_RUN_DIR = $RunDir }
if ($LogDir) { $env:QUANT_LOG_DIR = $LogDir }
Initialize-RunDirs
$runDir = Get-RunDir
$logDir = Get-LogDir
$jobLog = Join-Path $logDir "close-pipeline.log"
$python = Get-PythonExe
$repo = Get-RepoRoot
$canonical = if ($CanonicalDb) {
    [System.IO.Path]::GetFullPath($CanonicalDb)
} else {
    Get-CanonicalDb
}
$alertsDb = Get-ConfigValue "QUANT_ALERTS_DB" (Join-Path (Get-RunDir) "alerts.sqlite")
$datasets = (Get-ConfigValue "QUANT_CLOSE_DATASETS" "stock_daily,limit_up_pool,fund_flow,sector_daily,lhb_seat") -split "," |
    ForEach-Object { $_.Trim() } | Where-Object { $_ }
$source = Get-ConfigValue "QUANT_CLOSE_SOURCE" "akshare"

if (-not $Date) {
    $Date = (Get-Date).ToString("yyyy-MM-dd")
}
try {
    [datetime]::ParseExact($Date, "yyyy-MM-dd", $null) | Out-Null
} catch {
    Write-DeployLog -LogPath $jobLog -Message "invalid -Date '$Date' (expected YYYY-MM-DD)" -Level ERROR -Echo
    exit 2
}
if (-not (Test-Path -LiteralPath $canonical)) {
    Write-DeployLog -LogPath $jobLog -Message "canonical database missing: $canonical" -Level ERROR -Echo
    exit 2
}

Write-DeployLog -LogPath $jobLog -Message "close pipeline start date=$Date dry_run=$DryRun datasets=$($datasets -join ',') source=$source pid=$PID run=$runDir" -Echo
$failed = 0

if (-not $SkipCollect) {
    $collectArgs = @("-m", "data.pipeline.run", "--date", $Date, "--db", $canonical, "--source", $source)
    foreach ($dataset in $datasets) {
        $collectArgs += @("--dataset", $dataset)
    }
    if ($DryRun) {
        Write-DeployLog -LogPath $jobLog -Message "dry-run: $python $($collectArgs -join ' ')" -Echo
        Invoke-Native -FilePath $python -Arguments @("-m", "data.pipeline.run", "--help") `
            -WorkingDirectory $repo -OnLine { param($line) Write-DeployLog -LogPath $jobLog -Message "  $line" } | Out-Null
    } else {
        Write-DeployLog -LogPath $jobLog -Message "collect: $python $($collectArgs -join ' ')" -Echo
        $code = Invoke-Native -FilePath $python -Arguments $collectArgs -WorkingDirectory $repo `
            -OnLine { param($line) Write-DeployLog -LogPath $jobLog -Message "  $line" }
        if ($code -ne 0) {
            $failed = 1
            Write-DeployLog -LogPath $jobLog -Message "collect exit=$code" -Level ERROR -Echo
        }
    }
}

if (-not $SkipAlerts) {
    $alertArgs = @("-m", "alerts.runner", "run", "--date", $Date, "--db", $canonical, "--out", $alertsDb)
    if ($DryRun) {
        Write-DeployLog -LogPath $jobLog -Message "dry-run: $python $($alertArgs -join ' ')" -Echo
        Invoke-Native -FilePath $python -Arguments @("-m", "alerts.runner", "--help") `
            -WorkingDirectory $repo -OnLine { param($line) Write-DeployLog -LogPath $jobLog -Message "  $line" } | Out-Null
    } else {
        Write-DeployLog -LogPath $jobLog -Message "alerts: $python $($alertArgs -join ' ')" -Echo
        $code = Invoke-Native -FilePath $python -Arguments $alertArgs -WorkingDirectory $repo `
            -OnLine { param($line) Write-DeployLog -LogPath $jobLog -Message "  $line" }
        if ($code -ne 0) {
            $failed = 1
            Write-DeployLog -LogPath $jobLog -Message "alerts exit=$code" -Level ERROR -Echo
        }
    }
}

Write-DeployLog -LogPath $jobLog -Message "close pipeline end failed=$failed" -Echo
exit $failed
