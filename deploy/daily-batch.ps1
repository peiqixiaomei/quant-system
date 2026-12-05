# Run the in-system post-close batch: signal -> alert -> report.
#
# Exit codes (pass-through from backend.jobs.run_daily):
#   0  all steps succeeded or skipped safely
#   1  a step failed (later steps were not run)
#   2  invalid arguments / missing canonical database
#
# -DryRun only prints the planned steps and their idempotency decision; it never
# writes data. close-pipeline.ps1 is left untouched; this task runs after it and
# the duplicate alert/report work is absorbed by batch_run idempotency.
param(
    [string]$Date = "",
    [string]$CanonicalDb = "",
    [string]$BusinessDb = "",
    [string]$AlertsDb = "",
    [string]$ReportsDb = "",
    [string]$RunDir = "",
    [string]$LogDir = "",
    [switch]$Force,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

if ($RunDir) { $env:QUANT_RUN_DIR = $RunDir }
if ($LogDir) { $env:QUANT_LOG_DIR = $LogDir }
Initialize-RunDirs
$logDir = Get-LogDir
$jobLog = Join-Path $logDir "daily-batch.log"
$python = Get-PythonExe
$repo = Get-RepoRoot

$canonical = if ($CanonicalDb) {
    [System.IO.Path]::GetFullPath($CanonicalDb)
} else {
    Get-CanonicalDb
}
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

$env:QUANT_SOURCE_DB = $canonical
if ($BusinessDb) { $env:QUANT_BUSINESS_DB = [System.IO.Path]::GetFullPath($BusinessDb) }
if ($AlertsDb) { $env:QUANT_ALERTS_DB = [System.IO.Path]::GetFullPath($AlertsDb) }
if ($ReportsDb) { $env:QUANT_REPORTS_DB = [System.IO.Path]::GetFullPath($ReportsDb) }

$batchArgs = @("-m", "backend.jobs.run_daily", "--trade-date", $Date)
if ($Force) { $batchArgs += "--force" }
if ($DryRun) { $batchArgs += "--dry-run" }

Write-DeployLog -LogPath $jobLog -Message "daily batch start date=$Date dry_run=$DryRun force=$Force pid=$PID" -Echo
Write-DeployLog -LogPath $jobLog -Message "run: $python $($batchArgs -join ' ')" -Echo
$code = Invoke-Native -FilePath $python -Arguments $batchArgs -WorkingDirectory $repo `
    -OnLine { param($line) Write-DeployLog -LogPath $jobLog -Message "  $line" -Echo }
Write-DeployLog -LogPath $jobLog -Message "daily batch end exit=$code" -Echo
exit $code
