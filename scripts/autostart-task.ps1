# The local service and its workers started at the user's logon, by the Windows Task Scheduler (314, the owner's request
# of 2026-12-05: after a restart of the machine nothing ran until someone started it by hand).
#   .\scripts\autostart-task.ps1 install   # at the signed-in user's logon (after a short wait), hidden: dev.ps1 start
#   .\scripts\autostart-task.ps1 status    # the task's state, its last and next run, its last result code
#   .\scripts\autostart-task.ps1 run       # run it now through the Task Scheduler (to try it; a running service stays)
#   .\scripts\autostart-task.ps1 remove    # delete the task
# The task runs as the signed-in user, without a password, only while signed in: the mailbox download reads the Outlook
# of that session. It opens no window. Its output goes to runs\dev\autostart.log; the service's own logs stay where
# dev.ps1 puts them (runs\dev\*.log). A service already running is left as it is (dev.ps1 start says so).
# Install it from the folder the live service runs from (the main folder, on the released main): the task starts the
# dev.ps1 beside this script.
# The script's strings are ASCII on purpose: Windows PowerShell 5.1 can misread a non-ASCII literal (CLAUDE.md 7).
# Ported from the legacy project's scripts\install_intake_tasks.ps1 (one hidden task at logon, Interactive principal).
param(
    [Parameter(Mandatory = $true)][ValidateSet("install", "remove", "status", "run")][string]$Action,
    [int]$DelaySec = 30
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$TaskName = "JAV_AI inditas bejelentkezeskor"
$StartScript = Join-Path $PSScriptRoot "dev.ps1"
$Log = Join-Path $Root "runs\dev\autostart.log"

function Get-Task { Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }

switch ($Action) {
    "install" {
        if (-not (Test-Path $StartScript)) { throw "Missing: $StartScript" }
        if (-not (Test-Path (Join-Path $Root ".venv\Scripts\python.exe"))) { throw "Missing: the .venv of $Root (see docs\guides\SETUP.md)" }
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Log) | Out-Null  # the log's folder, before the first start
        $powerShell = (Get-Command powershell.exe).Source
        $userId = "$env:USERDOMAIN\$env:USERNAME"
        # the output of each start goes to one log, so a start that failed at logon can be read afterwards
        $command = "& '$StartScript' start *> '$Log'"
        $arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"$command`""
        # the variable names may not clash with the $Action parameter (PowerShell does not tell upper and lower case apart)
        $taskAction = New-ScheduledTaskAction -Execute $powerShell -Argument $arguments -WorkingDirectory $Root
        $taskTrigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
        $taskTrigger.Delay = "PT$($DelaySec)S"  # the network drives and the second location come up first
        $taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
        $taskPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $taskTrigger -Settings $taskSettings -Principal $taskPrincipal `
            -Description "58_JAV_AI: a helyi szolgaltatas es a feldolgozo inditasa bejelentkezeskor (scripts\dev.ps1 start), 314" -Force | Out-Null
        Write-Output "Installed: '$TaskName' at $userId's logon, $DelaySec s later (log: $Log)."
    }
    "remove" {
        if (Get-Task) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false; Write-Output "Removed: '$TaskName'." }
        else { Write-Output "Not installed: '$TaskName'." }
    }
    "status" {
        $task = Get-Task
        if ($null -eq $task) { Write-Output "Not installed: '$TaskName' (install: .\scripts\autostart-task.ps1 install)."; return }
        $info = Get-ScheduledTaskInfo -TaskName $TaskName
        Write-Output ("{0}: {1}; last run {2} (result {3}); log: {4}" -f $TaskName, $task.State, $info.LastRunTime, $info.LastTaskResult, $Log)
    }
    "run" {
        if ($null -eq (Get-Task)) { throw "Not installed: '$TaskName' (run: .\scripts\autostart-task.ps1 install)" }
        Start-ScheduledTask -TaskName $TaskName
        Write-Output "Started: '$TaskName' (log: $Log; then: .\scripts\dev.ps1 status)."
    }
}
