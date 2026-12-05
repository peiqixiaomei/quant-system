# Restore the latest backup into a temporary directory and verify it.
#
# Exit codes:
#   0  drill passed (row counts, hashes, integrity, 11 buckets)
#   1  drill verification failed
#   2  no backup or invalid arguments
param(
    [string]$BackupRoot = "",
    [string]$BackupDir = "",
    [string]$TempDir = "",
    [string]$ReportPath = ""
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

Initialize-RunDirs
$logDir = Get-LogDir
$drillLog = Join-Path $logDir "restore-drill.log"
if (-not $BackupRoot) { $BackupRoot = Get-BackupRoot }
if (-not $ReportPath) {
    $ReportPath = Join-Path (Get-RunDir) ("restore-drill-" + (Get-Date).ToString("yyyyMMdd-HHmmss") + ".json")
}
$python = Get-PythonExe
$argsList = @(
    (Join-Path $PSScriptRoot "lib\db_tool.py"), "restore-drill",
    "--backup-root", $BackupRoot
)
if ($BackupDir) { $argsList += @("--backup-dir", $BackupDir) }
if ($TempDir) { $argsList += @("--temp-dir", $TempDir) }
$argsList += @("--report", $ReportPath)

Write-DeployLog -LogPath $drillLog -Message "restore drill start root=$BackupRoot" -Echo
$code = Invoke-Native -FilePath $python -Arguments $argsList `
    -WorkingDirectory (Get-RepoRoot) -OnLine {
        param($line)
        Write-DeployLog -LogPath $drillLog -Message "  $line"
        Write-Host $line
    }
Write-DeployLog -LogPath $drillLog -Message "restore drill end code=$code" -Echo
exit $code
