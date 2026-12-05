# Rotating log helper. Compatible with Windows PowerShell 5.1.

. (Join-Path $PSScriptRoot "common.ps1")

function Get-LogMaxBytes {
    $value = Get-ConfigValue "QUANT_LOG_MAX_BYTES" "10485760"
    return [int64]$value
}

function Get-LogRetentionDays {
    $value = Get-ConfigValue "QUANT_LOG_RETENTION_DAYS" "14"
    return [int]$value
}

function Rotate-LogIfNeeded {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $max = Get-LogMaxBytes
    if ($max -le 0) { return }
    $item = Get-Item -LiteralPath $Path
    if ($item.Length -lt $max) { return }
    $stamp = (Get-Date).ToString("yyyyMMdd-HHmmss")
    $rotated = "$Path.$stamp"
    try {
        Move-Item -LiteralPath $Path -Destination $rotated -Force
    } catch {
        return
    }
    Remove-OldLogs -Directory (Split-Path -Parent $Path)
}

function Remove-OldLogs {
    param([string]$Directory)
    $days = Get-LogRetentionDays
    if ($days -le 0 -or -not (Test-Path -LiteralPath $Directory)) { return }
    $cutoff = (Get-Date).AddDays(-$days)
    Get-ChildItem -LiteralPath $Directory -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match "\.(log|jsonl)\.\d{8}-\d{6}$" -and $_.LastWriteTime -lt $cutoff } |
        ForEach-Object {
            try { Remove-Item -LiteralPath $_.FullName -Force } catch { }
        }
}

function Write-DeployLog {
    param(
        [string]$LogPath,
        [string]$Message,
        [ValidateSet("INFO", "WARN", "ERROR", "DEBUG")]
        [string]$Level = "INFO",
        [switch]$Echo
    )
    $dir = Split-Path -Parent $LogPath
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    Rotate-LogIfNeeded -Path $LogPath
    $line = "{0} [{1}] {2}" -f (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"), $Level, $Message
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::AppendAllText($LogPath, $line + [Environment]::NewLine, $utf8)
    if ($Echo) {
        Write-Host $line
    }
}

function Write-ScriptEvent {
    param(
        [string]$ScriptName,
        [string]$Message,
        [string]$Level = "INFO"
    )
    Initialize-RunDirs
    $log = Join-Path (Get-LogDir) "$ScriptName.log"
    Write-DeployLog -LogPath $log -Message $Message -Level $Level -Echo
}
