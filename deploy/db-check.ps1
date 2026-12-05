# Verify a database against deploy acceptance criteria.
#
# Exit codes: 0 pass, 1 verification failed, 2 missing database.
param(
    [string]$Db = "",
    [ValidateSet("canonical", "business")]
    [string]$Kind = "canonical"
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

if (-not $Db) {
    if ($Kind -eq "canonical") { $Db = Get-CanonicalDb } else { $Db = Get-BusinessDb }
}
if (-not (Test-Path -LiteralPath $Db)) {
    Write-Host "database missing: $Db" -ForegroundColor Red
    exit 2
}
$python = Get-PythonExe
$code = Invoke-Native -FilePath $python -Arguments @(
    (Join-Path $PSScriptRoot "lib\db_tool.py"), "verify", "--db", $Db, "--kind", $Kind
) -WorkingDirectory (Get-RepoRoot)
exit $code
