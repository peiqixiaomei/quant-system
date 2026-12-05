# Restore a backup into the production database paths.
#
# Exit codes:
#   0  restore verified
#   1  restore/verification failed
#   2  no backup or invalid arguments
#   3  -Force not supplied (refuses to overwrite)
param(
    [string]$BackupRoot = "",
    [string]$BackupDir = "",
    [ValidateSet("all", "canonical", "business")]
    [string]$Target = "all",
    [string]$CanonicalDb = "",
    [string]$BusinessDb = "",
    [switch]$Force,
    [switch]$NoSafetyCopy
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

Initialize-RunDirs
$logDir = Get-LogDir
$restoreLog = Join-Path $logDir "restore.log"
if (-not $BackupRoot) { $BackupRoot = Get-BackupRoot }
if (-not $CanonicalDb) { $CanonicalDb = Get-CanonicalDb }
if (-not $BusinessDb) { $BusinessDb = Get-BusinessDb }
$python = Get-PythonExe

if (-not $Force) {
    Write-DeployLog -LogPath $restoreLog -Message "refusing restore without -Force" -Level ERROR -Echo
    exit 3
}
if (-not $BackupDir) {
    $latest = Get-ChildItem -LiteralPath $BackupRoot -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "manifest.json") } |
        Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) {
        Write-DeployLog -LogPath $restoreLog -Message "no backup found under $BackupRoot" -Level ERROR -Echo
        exit 2
    }
    $BackupDir = $latest.FullName
}
if (-not (Test-Path -LiteralPath (Join-Path $BackupDir "manifest.json"))) {
    Write-DeployLog -LogPath $restoreLog -Message "manifest missing in $BackupDir" -Level ERROR -Echo
    exit 2
}

Write-DeployLog -LogPath $restoreLog -Message "restore start backup=$BackupDir target=$Target" -Echo
$extra = @()
if ($NoSafetyCopy) { $extra += "--no-safety-copy" }
$nativeArgs = @(
    (Join-Path $PSScriptRoot "lib\db_tool.py"), "restore",
    "--backup-root", $BackupRoot, "--backup-dir", $BackupDir,
    "--canonical-db", $CanonicalDb, "--business-db", $BusinessDb,
    "--target", $Target, "--force"
) + $extra
$code = Invoke-Native -FilePath $python -Arguments $nativeArgs `
    -WorkingDirectory (Get-RepoRoot) -OnLine {
        param($line)
        Write-DeployLog -LogPath $restoreLog -Message "  $line"
        Write-Host $line
    }
Write-DeployLog -LogPath $restoreLog -Message "restore end code=$code" -Echo
exit $code
