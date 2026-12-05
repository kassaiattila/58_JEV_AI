"""Stand-ins for the Windows Task Scheduler's commands, shared by the tests that run the repository's task scripts in
Windows PowerShell: the start at logon (`scripts/autostart-task.ps1`, 314) and the daily backup
(`scripts/backup-task.ps1`, 315). Moved here from the 314 tests when the second script needed them (315).

Plain-language summary: the tests run a task script as it is, but the commands that would register, remove, start or
look up a real scheduled task are replaced by stand-ins that record what they were asked, so nothing is installed and
nothing is started. The stand-ins behave as the real commands do wherever a script depends on it (the 314 review's
rounds 2 to 4):
- they live in a module, so they do not see the calling script's error preference: an error is not terminating
  unless the call says -ErrorAction Stop;
- the root folder holds another task (`STANDIN_OTHER`) ahead of the script's own, and a task of the script's name
  (`STANDIN_NAME`) sits in another folder; the script's own task is in the root folder when `STANDIN_TASK` names the
  folder it starts (its state `STANDIN_STATE`, its last result `STANDIN_RESULT`; 267011: never run);
- the lookup filters by name and folder, and finding nothing gives the real "not found" error, its id included;
- a command that acts on tasks (remove, run, run times) takes the task from the pipeline; given a name instead, it acts
  on every task of that name in any folder unless a folder is given, and without either on every task; it records
  "<command>:<folder><name>" for each;
- registering over an existing task needs -Force and returns the task; removing asks unless -Confirm:$false;
- `STANDIN_FAIL` names a command that fails (register, unregister, start, info); `STANDIN_LOOKUP` = fail / no-command
  makes the lookup fail, or the command itself be missing (whose error is "not found" too, but not the scheduler's).
The settings' own commands (New-ScheduledTask*) are real: they build objects and register nothing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

windows_powershell = pytest.mark.skipif(shutil.which("powershell.exe") is None,
                                        reason="Windows PowerShell is not on this machine")

STANDINS = r"""
Import-Module ScheduledTasks
$global:calls = New-Object System.Collections.ArrayList
$global:reg = $null
New-Module -Name JavTaskStandIns -ScriptBlock {
    function Get-StandInTasks {
        $tasks = @([pscustomobject]@{ TaskName = $env:STANDIN_OTHER; TaskPath = "\"; State = "Ready";
                                      Actions = @([pscustomobject]@{ WorkingDirectory = "D:\Invented\another-task" }) },
                   [pscustomobject]@{ TaskName = $env:STANDIN_NAME; TaskPath = "\Other\"; State = "Ready";
                                      Actions = @([pscustomobject]@{ WorkingDirectory = "D:\Invented\other" }) })
        if ($env:STANDIN_TASK) {
            $state = if ($env:STANDIN_STATE) { $env:STANDIN_STATE } else { "Ready" }
            $tasks += [pscustomobject]@{ TaskName = $env:STANDIN_NAME; TaskPath = "\"; State = $state;
                                         Actions = @([pscustomobject]@{ WorkingDirectory = $env:STANDIN_TASK }) } }
        $tasks }
    # the real id names the property it filtered on (315 review: CmdletizationQuery_NotFound_TaskName, not the bare stem)
    function Write-NotFound([string]$Name) {
        Write-Error -Message "No MSFT_ScheduledTask objects found with property 'TaskName' equal to '$Name'." `
            -Category ObjectNotFound -ErrorId "CmdletizationQuery_NotFound_TaskName" }
    function Test-StandInFails([string]$Name) {
        if ($env:STANDIN_FAIL -ne $Name) { return $false }
        Write-Error -Message "access denied ($Name)" -Category PermissionDenied; return $true }
    function Invoke-StandInOn([string]$Command, $InputObject, [string]$TaskName, [string]$TaskPath) {
        if (Test-StandInFails $Command) { return $false }
        $targets = if ($null -ne $InputObject) { @($InputObject) } else {
            @(Get-StandInTasks | Where-Object { (-not $TaskName -or $_.TaskName -eq $TaskName) -and (-not $TaskPath -or $_.TaskPath -eq $TaskPath) }) }
        if ($targets.Count -eq 0) { Write-NotFound $TaskName; return $false }
        foreach ($t in $targets) { [void]$global:calls.Add("${Command}:$($t.TaskPath)$($t.TaskName)") }
        return $true }
    function Get-ScheduledTask { [CmdletBinding()] param([string]$TaskPath, [string]$TaskName)
        [void]$global:calls.Add("get")
        if ($env:STANDIN_LOOKUP -eq "fail") {
            Write-Error -Message "the Task Scheduler service is not running" -Category ResourceUnavailable; return }
        if ($env:STANDIN_LOOKUP -eq "no-command") {
            Write-Error -Message "The term 'Get-ScheduledTask' is not recognized as the name of a cmdlet." `
                -Category ObjectNotFound -ErrorId "CommandNotFoundException"; return }
        $found = @(Get-StandInTasks | Where-Object { (-not $TaskName -or $_.TaskName -eq $TaskName) -and (-not $TaskPath -or $_.TaskPath -eq $TaskPath) })
        if ($found.Count -eq 0) { Write-NotFound $TaskName; return }
        $found }
    function Get-ScheduledTaskInfo { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)]$InputObject, [string]$TaskName, [string]$TaskPath)
        process {
            if (-not (Invoke-StandInOn "info" $InputObject $TaskName $TaskPath)) { return }
            $result = if ($env:STANDIN_RESULT) { [int]$env:STANDIN_RESULT } else { 0 }
            $last = if ($result -eq 267011) { "1999-11-30 00:00:00" } else { "2026-12-05 08:00:00" }
            [pscustomobject]@{ LastRunTime = $last; LastTaskResult = $result; NextRunTime = "2026-12-06 12:00:00" } } }
    function Register-ScheduledTask { [CmdletBinding()] param([string]$TaskName, $Action, $Trigger, $Settings, $Principal,
        [string]$Description, [switch]$Force)
        [void]$global:calls.Add("register")
        if (Test-StandInFails "register") { return }
        if ($env:STANDIN_TASK -and -not $Force) {
            Write-Error -Message "Cannot create a file when that file already exists." -Category ResourceExists; return }
        $global:reg = [pscustomobject]@{ name = $TaskName; description = $Description; execute = $Action.Execute;
            arguments = $Action.Arguments; workdir = $Action.WorkingDirectory; trigger = $Trigger.CimClass.CimClassName;
            delay = $Trigger.Delay; user = $Trigger.UserId; start = $Trigger.StartBoundary; days = $Trigger.DaysInterval;
            principal = $Principal.UserId; logon = "$($Principal.LogonType)"; runlevel = "$($Principal.RunLevel)";
            when_available = $Settings.StartWhenAvailable;
            on_batteries = -not $Settings.DisallowStartIfOnBatteries; keeps_on_batteries = -not $Settings.StopIfGoingOnBatteries;
            limit = $Settings.ExecutionTimeLimit; multiple = "$($Settings.MultipleInstances)"; priority = $Settings.Priority }
        [pscustomobject]@{ TaskName = $TaskName; TaskPath = "\"; State = "Ready" } }
    function Unregister-ScheduledTask { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)]$InputObject, [string]$TaskName,
        [string]$TaskPath, [switch]$Confirm)
        process {
            if (-not ($PSBoundParameters.ContainsKey("Confirm") -and -not $Confirm)) { [void]$global:calls.Add("unregister-asks"); return }
            [void](Invoke-StandInOn "unregister" $InputObject $TaskName $TaskPath) } }
    function Start-ScheduledTask { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)]$InputObject, [string]$TaskName, [string]$TaskPath)
        process { [void](Invoke-StandInOn "start" $InputObject $TaskName $TaskPath) } }
    Export-ModuleMember -Function *
} | Import-Module
"""

# runs the script with its action (and -DelaySec when STANDIN_DELAY is given) and prints one JSON line: its output
# lines (an error that stopped it as "ERROR: <message>"), its exit code, the stand-ins' calls and what was registered
HARNESS = STANDINS + r"""
$out = @()
$code = 0
$extra = @{}
if ($env:STANDIN_DELAY) { $extra["DelaySec"] = [int]$env:STANDIN_DELAY }
try { $out = @(& $env:STANDIN_SCRIPT $env:STANDIN_ACTION @extra 2>&1 | ForEach-Object { "$_" }); $code = $LASTEXITCODE }
catch { $out += "ERROR: $($_.Exception.Message)"; $code = -1 }
[pscustomobject]@{ out = $out; code = $code; calls = @($global:calls); reg = $global:reg } | ConvertTo-Json -Depth 4 -Compress
"""

STANDIN_ENV = ("STANDIN_TASK", "STANDIN_STATE", "STANDIN_RESULT", "STANDIN_LOOKUP", "STANDIN_FAIL", "STANDIN_START",
               "STANDIN_DELAY")


def run_task_script(tmp_path: Path, script: Path, action: str, *, name: str, other: str, **env: str) -> dict:
    """Runs `script action` with the stand-ins; `name` is the script's own task, `other` the task ahead of it."""
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8")
    full = {**os.environ, **{k: "" for k in STANDIN_ENV}, "STANDIN_SCRIPT": str(script), "STANDIN_ACTION": action,
            "STANDIN_NAME": name, "STANDIN_OTHER": other, **env}
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                          capture_output=True, encoding="utf-8", errors="replace", timeout=180, env=full, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


def parses(script: Path) -> bool:
    """Whether Windows PowerShell parses the script without an error."""
    check = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
             f"'{script}', [ref]$null, [ref]$e); $e.Count")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                         capture_output=True, text=True, timeout=120, check=True)
    return out.stdout.strip() == "0"
