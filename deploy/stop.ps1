# Stop the local quant-system stack gracefully, then force after timeout.
#
# Exit codes: 0 all stopped, 1 some process could not be stopped, 2 invalid state.
param(
    [int]$TimeoutSeconds = 20,
    [switch]$KeepSchedule
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

Initialize-RunDirs
$runDir = Get-RunDir
$logDir = Get-LogDir
$stopLog = Join-Path $logDir "stop.log"
$stopPath = Get-StatePath "stop.requested"
$backendState = Get-StatePath "backend.json"
$frontendState = Get-StatePath "frontend.json"
$watchdogState = Get-StatePath "watchdog.json"

Write-DeployLog -LogPath $stopLog -Message "stop requested" -Echo
$utf8 = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($stopPath, (Get-Date).ToString("o"), $utf8)

function Write-StopLog {
    param([string]$Message)
    Write-DeployLog -LogPath $stopLog -Message $Message
}

$frontend = Read-JsonFile -Path $frontendState
$backend = Read-JsonFile -Path $backendState
$targets = @(
    @{ Name = "frontend"; State = $frontend; Fragments = @("serve.py"); StatePath = $frontendState },
    @{ Name = "backend"; State = $backend; Fragments = @("run_backend.py"); StatePath = $null }
)
$running = @()
foreach ($target in $targets) {
    if (Test-StateProcess -State $target.State -ExpectedFragments $target.Fragments) {
        $running += $target
    } else {
        Remove-StateFile -Path $target.StatePath
    }
}
$failed = $false
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline -and $running.Count -gt 0) {
    $remaining = @()
    foreach ($target in $running) {
        if (Test-PidAlive -ProcessId ([int]$target.State.pid)) {
            $remaining += $target
        } else {
            Write-DeployLog -LogPath $stopLog -Message "$($target.Name) exited gracefully"
            Remove-StateFile -Path $target.StatePath
        }
    }
    $running = $remaining
    if ($running.Count -gt 0) { Start-Sleep -Milliseconds 250 }
}
foreach ($target in $running) {
    $ok = Stop-ProcessTree -ProcessId ([int]$target.State.pid) -TimeoutSeconds 5 -Log ${function:Write-StopLog}
    Write-DeployLog -LogPath $stopLog -Message "$($target.Name) force stop ok=$ok"
    if (-not $ok) { $failed = $true }
    if ($target.StatePath) {
        Remove-StateFile -Path $target.StatePath
    }
}

$watchdog = Read-JsonFile -Path $watchdogState
if (Test-StateProcess -State $watchdog -ExpectedFragments @("watchdog.ps1")) {
    $ok = Wait-ProcessExit -ProcessId ([int]$watchdog.pid) -TimeoutSeconds $TimeoutSeconds
    if (-not $ok) {
        Write-DeployLog -LogPath $stopLog -Message "watchdog did not exit after services stopped; force kill"
        $ok = Stop-ProcessTree -ProcessId ([int]$watchdog.pid) -TimeoutSeconds 5 -Log ${function:Write-StopLog}
    }
    Write-DeployLog -LogPath $stopLog -Message "watchdog stop ok=$ok"
    if (-not $ok) { $failed = $true }
}
Remove-StateFile -Path $watchdogState
Remove-StateFile -Path $backendState

if (-not $KeepSchedule) {
    $installer = Join-Path $PSScriptRoot "install-schedule.ps1"
    $tasks = Get-ScheduledTask -TaskPath "\QuantSystem\" -ErrorAction SilentlyContinue
    if ($tasks) {
        & $installer -Action uninstall | Out-Null
        Write-DeployLog -LogPath $stopLog -Message "scheduled tasks removed"
    }
} else {
    Write-DeployLog -LogPath $stopLog -Message "scheduled tasks kept (-KeepSchedule)"
}

Remove-StateFile -Path $stopPath
if ($failed) {
    Write-DeployLog -LogPath $stopLog -Message "stop incomplete: one or more processes are still running" -Level ERROR -Echo
    exit 1
}
Write-DeployLog -LogPath $stopLog -Message "stop complete" -Echo
exit 0
