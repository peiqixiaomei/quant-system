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
Get-ChildItem -LiteralPath $logDir -File | Where-Object { $_.Extension -in ".log", ".jsonl" } | ForEach-Object {
    Rotate-LogIfNeeded -Path $_.FullName
    Write-Host "checked $($_.Name)"
}
Remove-OldLogs -Directory $logDir
exit 0
