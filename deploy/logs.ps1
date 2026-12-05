# Rotate deployment logs and prune rotated files.
#
# Exit codes: 0 success.
param(
    [switch]$All
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

$logDir = Get-LogDir
if (-not (Test-Path -LiteralPath $logDir)) {
    Write-Host "no logs at $logDir"
    exit 0
}
$retentionDays = Get-LogRetentionDays
$cutoff = (Get-Date).AddDays(-$retentionDays)
$stale = @()
if ($retentionDays -gt 0) {
    $stale = @(Get-ChildItem -LiteralPath $logDir -File |
        Where-Object { $_.Name -match "\.(log|jsonl)\.\d{8}-\d{6}$" -and $_.LastWriteTime -lt $cutoff })
}
Get-ChildItem -LiteralPath $logDir -File | Where-Object { $_.Extension -in ".log", ".jsonl" } | ForEach-Object {
    $path = $_.FullName
    $name = $_.Name
    $beforeLength = (Get-Item -LiteralPath $path).Length
    Rotate-LogIfNeeded -Path $path
    if (Test-Path -LiteralPath $path) {
        $after = Get-Item -LiteralPath $path
        if ($after.Length -eq $beforeLength) {
            Write-Host "checked $name size=$($after.Length) (below threshold)"
            return
        }
    }
    $rotated = Get-ChildItem -LiteralPath $logDir -File |
        Where-Object { $_.Name -like "$name.*" -and $_.Name -match "\.\d{8}-\d{6}$" } |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($rotated) {
        Write-Host "rotated $name size=$beforeLength -> $($rotated.Name) size=$($rotated.Length)"
    }
}
Remove-OldLogs -Directory $logDir
foreach ($item in $stale) {
    if (-not (Test-Path -LiteralPath $item.FullName)) {
        Write-Host "removed $($item.Name) last_write=$($item.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')) (retention=${retentionDays}d)"
    } else {
        Write-Host "kept $($item.Name) (retention=${retentionDays}d)"
    }
}
exit 0
