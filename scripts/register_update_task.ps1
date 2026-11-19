# Registers (or re-registers) the "NBA Stats Update" scheduled task.
#
#   At startup (+5 min)   the PC is off overnight, so boot is the reliable trigger
#   Thu-Sun 3:00 AM       (after the previous night's late games are final)
#   Mon-Wed 12:00 PM
#
# The weekly times are stored without a UTC offset so they stay on local clock
# time across daylight-saving changes (New-ScheduledTaskTrigger -At bakes in
# the current offset, which shifted runs by an hour when DST ended).
#
# Run once from an elevated PowerShell in the NBA project folder:
#   powershell -ExecutionPolicy Bypass -File scripts\register_update_task.ps1
#
# Runs hidden whether or not you're logged on (S4U: no stored password).
# Running at every boot is harmless: if data is already current, `update`
# only refreshes today's odds and injuries; otherwise it catches up all
# skipped days.
# Results: logs\update_YYYY-MM-DD.log and the task's Last Run Result
# (0 OK, 2 validation failed, 3 export failed, 4 catch-up window too long).

$ErrorActionPreference = 'Stop'

$taskName = 'NBA Stats Update'
$project  = Split-Path -Parent $PSScriptRoot
$uv       = (Get-Command uv).Source

$action = New-ScheduledTaskAction `
    -Execute $uv `
    -Argument 'run python -m nba_stats update' `
    -WorkingDirectory $project

$boot = New-ScheduledTaskTrigger -AtStartup
$boot.Delay = 'PT5M'

$early = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Thursday, Friday, Saturday, Sunday -At '3:00AM'
$early.StartBoundary = (Get-Date).Date.AddHours(3).ToString('yyyy-MM-ddTHH:mm:ss')

$noon = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday -At '12:00PM'
$noon.StartBoundary = (Get-Date).Date.AddHours(12).ToString('yyyy-MM-ddTHH:mm:ss')

$triggers = @($boot, $early, $noon)

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -WakeToRun `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType S4U `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $taskName `
    -Description 'nba_stats update: catch-up export, clean injuries, validate (PycharmProjects\NBA)' `
    -Action $action `
    -Trigger $triggers `
    -Settings $settings `
    -Principal $principal `
    -Force | Out-Null

Write-Host "Registered '$taskName'"
Write-Host "  uv:      $uv"
Write-Host "  folder:  $project"
Get-ScheduledTask -TaskName $taskName | Get-ScheduledTaskInfo |
    Select-Object NextRunTime, LastRunTime, LastTaskResult | Format-List
