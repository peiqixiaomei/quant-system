# Online consistent SQLite backup using the sqlite3 backup API.
#
# Exit codes:
#   0  backup completed (business database may be explicitly skipped)
#   1  one or more databases failed
#   2  invalid configuration / insufficient disk space
param(
    [string]$BackupRoot = "",
    [string]$CanonicalDb = "",
    [string]$BusinessDb = "",
    [string]$RunDir = "",
    [string]$LogDir = "",
    [int]$KeepDaily = 7,
    [int]$KeepWeekly = 4,
    [int64]$MinFreeBytes = 2GB
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

if ($RunDir) { $env:QUANT_RUN_DIR = $RunDir }
if ($LogDir) { $env:QUANT_LOG_DIR = $LogDir }
Initialize-RunDirs
$logDir = Get-LogDir
$backupLog = Join-Path $logDir "backup.log"
if (-not $BackupRoot) { $BackupRoot = Get-BackupRoot }
if (-not $CanonicalDb) { $CanonicalDb = Get-CanonicalDb }
if (-not $BusinessDb) { $BusinessDb = Get-BusinessDb }
$python = Get-PythonExe

Write-DeployLog -LogPath $backupLog -Message "backup start root=$BackupRoot canonical=$CanonicalDb business=$BusinessDb pid=$PID run=$(Get-RunDir)" -Echo

if (-not (Test-Path -LiteralPath $CanonicalDb)) {
    Write-DeployLog -LogPath $backupLog -Message "canonical database missing: $CanonicalDb" -Level ERROR -Echo
    exit 2
}

$driveRoot = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($BackupRoot))
try {
    $free = (Get-PSDrive -Name $driveRoot.TrimEnd(":\") -ErrorAction Stop).Free
    if ($free -lt $MinFreeBytes) {
        Write-DeployLog -LogPath $backupLog -Message "insufficient free space: $free < $MinFreeBytes" -Level ERROR -Echo
        exit 2
    }
} catch {
    Write-DeployLog -LogPath $backupLog -Message "could not check free space; continuing" -Level WARN
}

$code = Invoke-Native -FilePath $python -Arguments @(
    (Join-Path $PSScriptRoot "lib\db_tool.py"), "backup",
    "--canonical-db", $CanonicalDb, "--business-db", $BusinessDb,
    "--backup-root", $BackupRoot, "--keep-daily", "$KeepDaily",
    "--keep-weekly", "$KeepWeekly"
) -WorkingDirectory (Get-RepoRoot) -OnLine {
    param($line)
    Write-DeployLog -LogPath $backupLog -Message "  $line"
    Write-Host $line
}
Write-DeployLog -LogPath $backupLog -Message "backup end code=$code" -Echo
exit $code
