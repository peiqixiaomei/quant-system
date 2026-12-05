# Shared helpers for the Windows deployment scripts.
# Compatible with Windows PowerShell 5.1.

$script:DeployRoot = Split-Path -Parent $PSScriptRoot
$script:RepoRoot = Split-Path -Parent $script:DeployRoot

function Get-RepoRoot {
    return $script:RepoRoot
}

function Get-DeployRoot {
    return $script:DeployRoot
}

function Get-RunDir {
    if ($env:QUANT_RUN_DIR) {
        return [System.IO.Path]::GetFullPath($env:QUANT_RUN_DIR)
    }
    return Join-Path $script:RepoRoot ".run"
}

function Get-LogDir {
    if ($env:QUANT_LOG_DIR) {
        return [System.IO.Path]::GetFullPath($env:QUANT_LOG_DIR)
    }
    return Join-Path (Get-RunDir) "logs"
}

function Initialize-RunDirs {
    foreach ($dir in @((Get-RunDir), (Get-LogDir))) {
        if (-not (Test-Path -LiteralPath $dir)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
        }
    }
}

function Get-ConfigValue {
    param(
        [string]$Name,
        [string]$Default = ""
    )
    $envValue = [Environment]::GetEnvironmentVariable($Name)
    if ($envValue) { return $envValue }
    return $Default
}

function Get-PythonExe {
    if ($env:PYTHON) { return $env:PYTHON }
    $venv = Join-Path $script:RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venv) { return $venv }
    return "python"
}

function Get-NodeExe {
    if ($env:NODE_EXE) { return $env:NODE_EXE }
    return "node"
}

function Get-NpmExe {
    if ($env:NPM_EXE) { return $env:NPM_EXE }
    return "npm"
}

function Get-PowerShellExe {
    $pwsh = Get-Command pwsh -ErrorAction SilentlyContinue
    if ($pwsh) { return $pwsh.Source }
    return (Join-Path $PSHOME "powershell.exe")
}

function Get-BackupRoot {
    if ($env:QUANT_BACKUP_DIR) {
        return [System.IO.Path]::GetFullPath($env:QUANT_BACKUP_DIR)
    }
    return "C:\Users\qiaozhilaoge\orca\quant-data\backups"
}

function Get-CanonicalDb {
    if ($env:QUANT_SOURCE_DB) {
        return [System.IO.Path]::GetFullPath($env:QUANT_SOURCE_DB)
    }
    return "C:\Users\qiaozhilaoge\orca\quant-data\quant.db"
}

function Get-BusinessDb {
    if ($env:QUANT_BUSINESS_DB) {
        return [System.IO.Path]::GetFullPath($env:QUANT_BUSINESS_DB)
    }
    if ($env:QUANT_PAPER_DB) {
        return [System.IO.Path]::GetFullPath($env:QUANT_PAPER_DB)
    }
    return Join-Path $script:RepoRoot "data\paper.db"
}

function Get-StatePath {
    param([string]$Name)
    return Join-Path (Get-RunDir) $Name
}

function Read-JsonFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try {
        return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        return $null
    }
}

function Write-JsonFile {
    param(
        [string]$Path,
        $Value
    )
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $json = $Value | ConvertTo-Json -Depth 8
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $json, $utf8)
}

function Remove-StateFile {
    param([string]$Path)
    if (-not $Path) { return }
    if (Test-Path -LiteralPath $Path) {
        Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    }
}

function Test-PidAlive {
    param([int]$ProcessId)
    if (-not $ProcessId -or $ProcessId -le 0) { return $false }
    return $null -ne (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Get-ProcessStartTimeIso {
    param([int]$ProcessId)
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $p) { return $null }
    return $p.StartTime.ToUniversalTime().ToString("o")
}

function Get-ProcessCommandLine {
    param([int]$ProcessId)
    try {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction Stop
        if ($p) { return $p.CommandLine }
    } catch {
        return $null
    }
    return $null
}

function Test-StateProcess {
    param(
        $State,
        [string[]]$ExpectedFragments = @()
    )
    if (-not $State) { return $false }
    $pidValue = 0
    if (-not [int]::TryParse([string]$State.pid, [ref]$pidValue)) { return $false }
    if (-not (Test-PidAlive -ProcessId $pidValue)) { return $false }
    if ($State.start_time) {
        $actual = Get-ProcessStartTimeIso -ProcessId $pidValue
        if ($actual -and ([datetime]$actual - [datetime]$State.start_time).TotalSeconds -gt 2) {
            return $false
        }
    }
    if ($ExpectedFragments.Count -gt 0) {
        $cmd = Get-ProcessCommandLine -ProcessId $pidValue
        if (-not $cmd) { return $false }
        foreach ($fragment in $ExpectedFragments) {
            if ($cmd -notlike "*$fragment*") { return $false }
        }
    }
    return $true
}

function Stop-ProcessTree {
    param(
        [int]$ProcessId,
        [int]$TimeoutSeconds = 10,
        [scriptblock]$Log = $null
    )
    if (-not (Test-PidAlive -ProcessId $ProcessId)) {
        return $true
    }
    if ($Log) { & $Log "waiting for graceful exit pid=$ProcessId" }
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-PidAlive -ProcessId $ProcessId)) { return $true }
        Start-Sleep -Milliseconds 200
    }
    if ($Log) { & $Log "graceful timeout after ${TimeoutSeconds}s; force kill tree pid=$ProcessId" }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
    } finally {
        $ErrorActionPreference = $previous
    }
    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-PidAlive -ProcessId $ProcessId)) { return $true }
        Start-Sleep -Milliseconds 200
    }
    return $false
}

function Wait-ProcessExit {
    param(
        [int]$ProcessId,
        [int]$TimeoutSeconds = 15
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-PidAlive -ProcessId $ProcessId)) { return $true }
        Start-Sleep -Milliseconds 200
    }
    return (-not (Test-PidAlive -ProcessId $ProcessId))
}

function Stop-StateProcess {
    param(
        $State,
        [int]$TimeoutSeconds = 10,
        [scriptblock]$Log = $null
    )
    if (-not $State) { return $true }
    $pidValue = 0
    if (-not [int]::TryParse([string]$State.pid, [ref]$pidValue)) { return $true }
    return (Stop-ProcessTree -ProcessId $pidValue -TimeoutSeconds $TimeoutSeconds -Log $Log)
}

function Invoke-Health {
    param(
        [string]$Url,
        [int]$TimeoutSeconds = 3
    )
    try {
        $response = Invoke-RestMethod -Uri $Url -Method Get -TimeoutSec $TimeoutSeconds -ErrorAction Stop
        return @{ ok = $true; body = $response; error = $null }
    } catch {
        return @{ ok = $false; body = $null; error = $_.Exception.Message }
    }
}

function Test-HttpPort {
    param(
        [string]$HostName = "127.0.0.1",
        [int]$Port
    )
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne(800)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Wait-ForHealth {
    param(
        [string]$Url,
        [int]$TimeoutSeconds = 30,
        [int]$IntervalMilliseconds = 500
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $result = Invoke-Health -Url $Url -TimeoutSeconds 2
        if ($result.ok -and $result.body.status -eq "ok") { return $result }
        Start-Sleep -Milliseconds $IntervalMilliseconds
    }
    return (Invoke-Health -Url $Url -TimeoutSeconds 2)
}

function Get-HealthUrl {
    $port = [int](Get-ConfigValue "QUANT_BACKEND_PORT" "8000")
    $hostName = Get-ConfigValue "QUANT_BACKEND_HOST" "127.0.0.1"
    return "http://${hostName}:${port}/health"
}

function Get-FrontendUrl {
    $port = [int](Get-ConfigValue "QUANT_FRONTEND_PORT" "4173")
    $hostName = Get-ConfigValue "QUANT_FRONTEND_HOST" "127.0.0.1"
    return "http://${hostName}:${port}"
}

function Format-ProcessStatus {
    param(
        [string]$Name,
        [bool]$Running,
        $PidValue,
        [string]$Port = "",
        [string]$Detail = ""
    )
    $state = if ($Running) { "running" } else { "stopped" }
    $pidText = if ($PidValue) { [string]$PidValue } else { "-" }
    $portText = if ($Port) { $Port } else { "-" }
    return ("{0,-10} {1,-8} pid={2,-7} port={3,-6} {4}" -f $Name, $state, $pidText, $portText, $Detail)
}

function Invoke-Native {
    param(
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$WorkingDirectory = "",
        [scriptblock]$OnLine = $null
    )
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $pushed = $false
    try {
        if ($WorkingDirectory) {
            Push-Location -LiteralPath $WorkingDirectory
            $pushed = $true
        }
        & $FilePath @Arguments 2>&1 | ForEach-Object {
            $line = [string]$_
            if ($OnLine) { & $OnLine $line } else { Write-Host $line }
        }
        return [int]$LASTEXITCODE
    } finally {
        if ($pushed) { Pop-Location }
        $ErrorActionPreference = $previous
    }
}
