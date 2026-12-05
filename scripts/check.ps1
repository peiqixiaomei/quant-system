# 本地一键检查（Windows PowerShell）。
# 用法：.\scripts\check.ps1 [check|test|fmt|lint]
param(
    [ValidateSet("check", "test", "fmt", "lint")]
    [string]$Task = "check"
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$Py = if ($env:PYTHON) { $env:PYTHON } else { "python" }

function Invoke-Lint {
    Write-Host "== ruff check =="
    & $Py -m ruff check .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Invoke-Test {
    Write-Host "== pytest =="
    & $Py -m pytest tests
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Invoke-Fmt {
    Write-Host "== ruff format =="
    & $Py -m ruff format .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Task) {
    "check" { Invoke-Lint; Invoke-Test }
    "lint"  { Invoke-Lint }
    "test"  { Invoke-Test }
    "fmt"   { Invoke-Fmt }
}
