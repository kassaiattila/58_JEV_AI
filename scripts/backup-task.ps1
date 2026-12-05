# The store's daily backup in the Windows Task Scheduler.
#   .\scripts\backup-task.ps1 install   # daily (configs\service.json backup.schedule, 12:00); a missed run runs at the next start
#   .\scripts\backup-task.ps1 status    # the task's state, its last and next run, its last result code (or: never run)
#   .\scripts\backup-task.ps1 run       # run it now through the Task Scheduler (to try it; a run in progress is said, a disabled task refused)
#   .\scripts\backup-task.ps1 remove    # delete the task
# The task runs as the signed-in user, without a password (only while signed in), and opens no window (pythonw).
# What it does: python -m jav.cli backup --scheduled (a local backup and a checked copy to the second location).
# Result: store\backups\backup-status.json and runs\logs\backup.log; in the interface: Settings > System.
# Result code: 0 fine, 1 the local backup failed, 2 the local one is fine but the copy failed, 3 done with a warning:
# a further folder (JAV_BACKUP_EXTRA_DOCS) was left out (check it: python -m jav.cli backup --check), or a kind of
# saved answer is gone from runs\cache (backup-status.json "answers_lost" names the backup still holding it: unpack
# its answer-cache.zip into runs\cache; a native/<kind> its native-answers.zip into store\native\provider_cache),
# or a backup that may hold saved answers could not be read now
# ("answers_unsure": it is kept from pruning while it cannot be read).
# The script's strings are ASCII on purpose: Windows PowerShell 5.1 can misread a non-ASCII literal (CLAUDE.md 7).
# The task's name below stays as it was installed (renaming it would leave the installed task behind).
param(
    [Parameter(Mandatory = $true)][ValidateSet("install", "remove", "status", "run")][string]$Action
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$TaskName = "JAV_AI napi mentes"
$PythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"

# 315 (as scripts\autostart-task.ps1, 314): the task in the Task Scheduler's root folder, or $null when it is not there:
# the command's own "not found" error (CmdletizationQuery_NotFound...), which it gives for a missing task and for an
# empty folder. Any other failed lookup (the service down, access denied, the command itself missing) stops with its
# error instead of reading as "not installed". The Task Scheduler's commands come from a module that does not see this
# script's error preference, so each call says -ErrorAction Stop itself; remove, status and run act on the task the
# lookup found, passed on as it is (given only a name, the commands would look it up again in every folder).
# scripts\autostart-task.ps1 holds the same lookup and the same "never run" line; change them together.
function Get-Task {
    try { Get-ScheduledTask -TaskName $TaskName -TaskPath "\" -ErrorAction Stop }
    catch { if ($_.FullyQualifiedErrorId -like "CmdletizationQuery_NotFound*") { return $null }; throw }
}

switch ($Action) {
    "install" {
        if (-not (Test-Path $PythonW)) { throw "Missing: $PythonW (see docs\guides\SETUP.md)" }
        $config = Get-Content (Join-Path $Root "configs\service.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        $time = $config.backup.schedule
        # the variable names may not clash with the $Action parameter (PowerShell does not tell upper and lower case apart)
        $taskAction = New-ScheduledTaskAction -Execute $PythonW -Argument "-X utf8 -m jav.cli backup --scheduled" -WorkingDirectory $Root
        $taskTrigger = New-ScheduledTaskTrigger -Daily -At $time
        $taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
        $taskPrincipal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $taskTrigger -Settings $taskSettings -Principal $taskPrincipal `
            -Description "58_JAV_AI: the daily store backup (python -m jav.cli backup --scheduled), 064" -Force -ErrorAction Stop | Out-Null
        Write-Output "Installed: '$TaskName' daily at $time (missed runs start at next logon/boot)."
    }
    "remove" {
        $task = Get-Task
        if ($null -ne $task) { $task | Unregister-ScheduledTask -Confirm:$false -ErrorAction Stop; Write-Output "Removed: '$TaskName'." }
        else { Write-Output "Not installed: '$TaskName'." }
    }
    "status" {
        $task = Get-Task
        if ($null -eq $task) { Write-Output "Not installed: '$TaskName'."; return }
        $info = $task | Get-ScheduledTaskInfo -ErrorAction Stop
        # the Task Scheduler's "has not run yet" (0x41303) with its placeholder time is said as such
        $last = if ($info.LastTaskResult -eq 267011) { "never run" } else { "last run {0} (result {1})" -f $info.LastRunTime, $info.LastTaskResult }
        Write-Output ("{0}: {1}; {2}; next run {3}" -f $TaskName, $task.State, $last, $info.NextRunTime)
    }
    "run" {
        $task = Get-Task
        if ($null -eq $task) { throw "Not installed: '$TaskName' (run: .\scripts\backup-task.ps1 install)" }
        # while it still runs, the Task Scheduler drops a new run without an error (IgnoreNew)
        if ("$($task.State)" -eq "Running") { Write-Output "Already running: '$TaskName' (result: store\backups\backup-status.json)."; return }
        # 315 review: a disabled task would not run, whatever the start answers
        if ("$($task.State)" -eq "Disabled") { throw "Disabled: '$TaskName' (enable it in the Task Scheduler, or: .\scripts\backup-task.ps1 install)" }
        $task | Start-ScheduledTask -ErrorAction Stop
        Write-Output "Started: '$TaskName' (result: store\backups\backup-status.json)."
    }
}
