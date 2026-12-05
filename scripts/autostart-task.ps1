# The local service and its workers started at the user's logon, by the Windows Task Scheduler (314, the owner's request
# of 2026-12-05: after a restart of the machine nothing ran until someone started it by hand).
#   .\scripts\autostart-task.ps1 install   # at the signed-in user's logon (after a short wait), hidden: dev.ps1 start
#   .\scripts\autostart-task.ps1 status    # the task's state, last run, result code (or: never run), the folder it starts
#   .\scripts\autostart-task.ps1 run       # run it now through the Task Scheduler (to try it; a running service stays, a disabled task is refused)
#   .\scripts\autostart-task.ps1 remove    # delete the task
#   .\scripts\autostart-task.ps1 logon     # what the task runs: dev.ps1 start, its output and any error into the log
# The task runs as the signed-in user, without a password or elevation, only while signed in: the mailbox download
# reads the Outlook of that session. It opens no window, has no time limit (dev.ps1 start limits its own wait) and runs
# at normal priority, as a start by hand does. Each start's output, an error that stopped it included, goes to
# runs\dev\autostart.log; the service's own logs stay where dev.ps1 puts them (runs\dev\*.log). A service already
# running is left as it is (dev.ps1 start says so).
# Install it from the folder the live service runs from (the main folder, on the released main): a linked worktree
# is refused, and status says which folder the installed task starts.
# The script's strings are ASCII on purpose: Windows PowerShell 5.1 can misread a non-ASCII literal (CLAUDE.md 7).
# Ported from the legacy project's scripts\install_intake_tasks.ps1 (one hidden task at logon, Interactive principal).
param(
    [Parameter(Mandatory = $true)][ValidateSet("install", "remove", "status", "run", "logon")][string]$Action,
    [int]$DelaySec = 30
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$TaskName = "JAV_AI start at logon"
$StartScript = Join-Path $PSScriptRoot "dev.ps1"
$Log = Join-Path $Root "runs\dev\autostart.log"

# the task in the Task Scheduler's root folder, or $null when it is not there: the command's own "not found" error
# (CmdletizationQuery_NotFound...), which it gives for a missing task and for an empty folder. Review: any other
# failed lookup (the service down, access denied, the command itself missing, whose error is "not found" too) stops
# with its error instead of reading as "not installed". The Task Scheduler's commands come from a module that does
# not see this script's error preference, so each call says -ErrorAction Stop itself.
# 315: scripts\backup-task.ps1 holds the same lookup and the same "never run" line; change them together.
function Get-Task {
    try { Get-ScheduledTask -TaskName $TaskName -TaskPath "\" -ErrorAction Stop }
    catch { if ($_.FullyQualifiedErrorId -like "CmdletizationQuery_NotFound*") { return $null }; throw }
}

# the folder an installed task starts (its action's working directory)
function Get-StartFolder($task) { if ($task.Actions) { $task.Actions[0].WorkingDirectory } else { $null } }

switch ($Action) {
    "install" {
        if (Test-Path (Join-Path $Root ".git") -PathType Leaf) {
            throw "$Root is a linked worktree: install the start at logon from the folder the live service runs from"
        }
        if (-not (Test-Path $StartScript)) { throw "Missing: $StartScript" }
        if (-not (Test-Path (Join-Path $Root ".venv\Scripts\python.exe"))) { throw "Missing: the .venv of $Root (see docs\guides\SETUP.md)" }
        $existing = Get-Task
        $before = Get-StartFolder $existing
        if ($null -ne $existing -and $before -ne $Root) { Write-Output "warning: '$TaskName' started $before; it now starts $Root" }
        $powerShell = (Get-Command powershell.exe).Source
        $userId = "$env:USERDOMAIN\$env:USERNAME"
        # the task runs this script's own logon step, so an error that stops the start is written to the log too
        $arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`" logon"
        # the variable names may not clash with the $Action parameter (PowerShell does not tell upper and lower case apart)
        $taskAction = New-ScheduledTaskAction -Execute $powerShell -Argument $arguments -WorkingDirectory $Root
        $taskTrigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
        $taskTrigger.Delay = "PT$($DelaySec)S"  # the network drives and the second location come up first
        $taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -Priority 4
        $taskPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $taskTrigger -Settings $taskSettings -Principal $taskPrincipal `
            -Description "58_JAV_AI: starts the local service and its workers at logon (scripts\dev.ps1 start), 314" -Force -ErrorAction Stop | Out-Null
        Write-Output "Installed: '$TaskName' at $userId's logon, $DelaySec s later, starting $Root (log: $Log)."
    }
    # review: remove, status and run act on the task the lookup found, passed on as it is; given only a name, the
    # Task Scheduler's commands would look it up again in every folder (a removal would delete a task of the same
    # name elsewhere too)
    "remove" {
        $task = Get-Task
        if ($null -ne $task) { $task | Unregister-ScheduledTask -Confirm:$false -ErrorAction Stop; Write-Output "Removed: '$TaskName'." }
        else { Write-Output "Not installed: '$TaskName'." }
    }
    "status" {
        $task = Get-Task
        if ($null -eq $task) { Write-Output "Not installed: '$TaskName' (install: .\scripts\autostart-task.ps1 install)."; return }
        $info = $task | Get-ScheduledTaskInfo -ErrorAction Stop
        $folder = Get-StartFolder $task
        # 315: the Task Scheduler's "has not run yet" (0x41303) with its placeholder time is said as such
        $last = if ($info.LastTaskResult -eq 267011) { "never run" } else { "last run {0} (result {1})" -f $info.LastRunTime, $info.LastTaskResult }
        Write-Output ("{0}: {1}; {2}; starts {3}" -f $TaskName, $task.State, $last, $folder)
        if ($folder -ne $Root) { Write-Output "warning: it starts $folder, not this folder ($Root)" }
    }
    "run" {
        $task = Get-Task
        if ($null -eq $task) { throw "Not installed: '$TaskName' (run: .\scripts\autostart-task.ps1 install)" }
        # review: while it still runs, the Task Scheduler drops a new run without an error (IgnoreNew)
        if ("$($task.State)" -eq "Running") { Write-Output "Already running: '$TaskName' (log: $Log)."; return }
        # 315 review: a disabled task would not run, whatever the start answers
        if ("$($task.State)" -eq "Disabled") { throw "Disabled: '$TaskName' (enable it in the Task Scheduler, or: .\scripts\autostart-task.ps1 install)" }
        $task | Start-ScheduledTask -ErrorAction Stop
        Write-Output "Started: '$TaskName' (log: $Log; then: .\scripts\dev.ps1 status)."
    }
    "logon" {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Log) | Out-Null
        $code = 0
        try {
            & $StartScript start *>&1 | Out-File -FilePath $Log -Encoding utf8
            if ($LASTEXITCODE) { $code = $LASTEXITCODE }
        } catch {
            "the start stopped: $($_ | Out-String)" | Out-File -FilePath $Log -Encoding utf8 -Append
            $code = 1
        }
        exit $code
    }
}
