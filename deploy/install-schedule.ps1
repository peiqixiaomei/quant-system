# Install or remove the Windows scheduled tasks for this deployment.
#
# Exit codes: 0 success, 1 scheduling error, 2 invalid arguments.
param(
    [ValidateSet("install", "uninstall", "show")]
    [string]$Action = "install",
    [string]$Time = "",
    [string]$BatchTime = "",
    [string]$CanonicalDb = "",
    [string]$BusinessDb = "",
    [string]$RunDir = "",
    [string]$LogDir = "",
    [string]$BackupRoot = "",
    [switch]$BackupOnly,
    [switch]$NoSchedule,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\logging.ps1")

$taskFolder = "\QuantSystem\"
$closeTask = "QuantSystem-ClosePipeline"
$batchTask = "QuantSystem-DailyBatch"
$backupTask = "QuantSystem-Backup"
$powershell = Get-PowerShellExe
$repo = Get-RepoRoot
$logDir = Get-LogDir
if (-not $CanonicalDb) { $CanonicalDb = Get-CanonicalDb }
if (-not $BusinessDb) { $BusinessDb = Get-BusinessDb }
if (-not $BackupRoot) { $BackupRoot = Get-BackupRoot }

if (-not $Time) {
    $Time = Get-ConfigValue "QUANT_CLOSE_TIME" "15:30"
}
try {
    $timeValue = [datetime]::ParseExact($Time, "HH:mm", $null)
} catch {
    Write-Host "invalid -Time '$Time' (expected HH:mm)" -ForegroundColor Red
    exit 2
}
if (-not $BatchTime) {
    # 默认排在 close-pipeline（默认 15:30）之后，给采集/预警留出余量。
    $BatchTime = Get-ConfigValue "QUANT_BATCH_TIME" "16:30"
}
try {
    $batchTimeValue = [datetime]::ParseExact($BatchTime, "HH:mm", $null)
} catch {
    Write-Host "invalid -BatchTime '$BatchTime' (expected HH:mm)" -ForegroundColor Red
    exit 2
}

function New-TaskAction {
    param([string]$Script, [string[]]$Arguments = @())
    $argLine = "-NoProfile -ExecutionPolicy Bypass -File `"$Script`""
    foreach ($arg in $Arguments) {
        if ($arg -match '[\s"]') {
            $argLine += ' "' + $arg.Replace('"', '""') + '"'
        } else {
            $argLine += " $arg"
        }
    }
    return New-ScheduledTaskAction -Execute $powershell -Argument $argLine -WorkingDirectory $repo
}

function Get-ExistingTask {
    param([string]$Name)
    return Get-ScheduledTask -TaskName $Name -TaskPath $taskFolder -ErrorAction SilentlyContinue
}

if ($Action -eq "show") {
    $rows = @()
    foreach ($name in @($closeTask, $batchTask, $backupTask)) {
        $task = Get-ExistingTask -Name $name
        if ($task) {
            $info = Get-ScheduledTaskInfo -TaskName $name -TaskPath $taskFolder
            $rows += [pscustomobject]@{
                Name = $name
                State = $task.State
                NextRunTime = $info.NextRunTime
                LastRunTime = $info.LastRunTime
                LastTaskResult = $info.LastTaskResult
            }
        } else {
            $rows += [pscustomobject]@{
                Name = $name
                State = "not-installed"
                NextRunTime = $null
                LastRunTime = $null
                LastTaskResult = $null
            }
        }
    }
    $rows | Format-Table -AutoSize
    exit 0
}

if ($Action -eq "uninstall") {
    foreach ($name in @($closeTask, $batchTask, $backupTask)) {
        if (Get-ExistingTask -Name $name) {
            Unregister-ScheduledTask -TaskName $name -TaskPath $taskFolder -Confirm:$false
            Write-Host "removed $name"
        }
    }
    exit 0
}

if (-not (Get-Command Register-ScheduledTask -ErrorAction SilentlyContinue)) {
    Write-Host "Register-ScheduledTask is unavailable; use Task Scheduler manually" -ForegroundColor Red
    exit 1
}

$closeScript = Join-Path $PSScriptRoot "close-pipeline.ps1"
$batchScript = Join-Path $PSScriptRoot "daily-batch.ps1"
$backupScript = Join-Path $PSScriptRoot "backup.ps1"
$commonArgs = @("-CanonicalDb", $CanonicalDb)
if ($RunDir) { $commonArgs += @("-RunDir", $RunDir) }
if ($LogDir) { $commonArgs += @("-LogDir", $LogDir) }
$closeArgs = @($commonArgs)
if ($DryRun) { $closeArgs += "-DryRun" }
$batchArgs = @($commonArgs)
if ($BusinessDb) { $batchArgs += @("-BusinessDb", $BusinessDb) }
$batchAlertsDb = Get-ConfigValue "QUANT_ALERTS_DB" (Join-Path (Get-RunDir) "alerts.sqlite")
$batchReportsDb = Get-ConfigValue "QUANT_REPORTS_DB" (Join-Path (Get-RunDir) "reports.sqlite")
$batchArgs += @("-AlertsDb", $batchAlertsDb, "-ReportsDb", $batchReportsDb)
if ($DryRun) { $batchArgs += "-DryRun" }
$backupArgs = @($commonArgs) + @("-BusinessDb", $BusinessDb, "-BackupRoot", $BackupRoot)
$actions = @()
$triggers = @()
$names = @()

if (-not $BackupOnly) {
    $actions += New-TaskAction -Script $closeScript -Arguments $closeArgs
    $triggers += New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $timeValue
    $names += $closeTask
}
if (-not $NoSchedule -and -not $BackupOnly) {
    $actions += New-TaskAction -Script $batchScript -Arguments $batchArgs
    $triggers += New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $batchTimeValue
    $names += $batchTask
}
$backupTime = Get-ConfigValue "QUANT_BACKUP_TIME" "16:00"
$backupAt = [datetime]::ParseExact($backupTime, "HH:mm", $null)
$actions += New-TaskAction -Script $backupScript -Arguments $backupArgs
$triggers += New-ScheduledTaskTrigger -Daily -At $backupAt
$names += $backupTask

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4) `
    -MultipleInstances Queue

try {
    for ($i = 0; $i -lt $names.Count; $i++) {
        Register-ScheduledTask -TaskName $names[$i] -TaskPath $taskFolder `
            -Action $actions[$i] -Trigger $triggers[$i] -Settings $settings `
            -Description "quant-system local deployment task" -Force | Out-Null
        Write-Host "installed $($names[$i])"
    }
} catch {
    Write-Host "failed to register scheduled task: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
if ($NoSchedule) {
    Write-Host "daily batch task skipped (-NoSchedule); close task weekdays at $Time; backup daily at $backupTime"
} elseif ($BackupOnly) {
    Write-Host "backup only; backup daily at $backupTime"
} else {
    Write-Host "close task runs weekdays at $Time; daily batch at $BatchTime (after close); backup daily at $backupTime (Asia/Shanghai)"
}
Write-Host "canonical=$CanonicalDb business=$BusinessDb backup_root=$BackupRoot"
exit 0
