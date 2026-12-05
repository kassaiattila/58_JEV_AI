"""314 (the owner's request of 2026-12-05): the local service and its workers start at the user's logon.

Plain-language summary: after a restart of the machine nothing ran until someone started it by hand. A Windows Task
Scheduler task, installed by `scripts/autostart-task.ps1`, runs the script's own logon step at the signed-in user's
logon, hidden and in that user's session (the mailbox download reads its Outlook); the step runs `dev.ps1 start` and
writes its output, an error that stopped it included, to `runs/dev/autostart.log`. `dev.ps1 status` says whether it is
installed and which folder it starts. The tests run the script in Windows PowerShell with the Task Scheduler's commands
replaced by stand-ins and a stand-in start script, so they install nothing and start nothing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "autostart-task.ps1"
START = ROOT / "scripts" / "dev.ps1"
NAME = "JAV_AI start at logon"

windows_powershell = pytest.mark.skipif(shutil.which("powershell.exe") is None,
                                        reason="Windows PowerShell is not on this machine")

# The Task Scheduler's commands the script calls, replaced in the session that runs it; the settings' own commands
# (New-ScheduledTask*) are real: they build objects and register nothing. Review rounds 2 and 3: the stand-ins behave
# as the real commands do wherever the script depends on it. They live in a module, so they do not see the calling
# script's error preference: an error is not terminating unless the call says -ErrorAction Stop. The Task Scheduler
# holds the daily backup's task in the root folder ahead of ours, and a task of our name in another folder. The
# lookup filters by name and folder, and finding nothing gives the real "not found" error (its id included). A
# command that acts on tasks (remove, run, run times) takes the task from the pipeline; given a name instead, it acts
# on every task of that name in any folder unless a folder is given, as the real commands do (review round 4), and
# without either on every task. It records "<command>:<folder><name>" for each. Registering over an existing task needs
# -Force and returns the task; removing asks unless -Confirm:$false. STANDIN_FAIL names a command that fails, and
# STANDIN_LOOKUP=fail / no-command makes the lookup fail, or the command itself be missing (also "not found").
STANDINS = r"""
Import-Module ScheduledTasks
$global:calls = New-Object System.Collections.ArrayList
$global:reg = $null
New-Module -Name JavTaskStandIns -ScriptBlock {
    function Get-StandInTasks {
        $tasks = @([pscustomobject]@{ TaskName = "JAV_AI napi mentes"; TaskPath = "\"; State = "Ready";
                                      Actions = @([pscustomobject]@{ WorkingDirectory = "D:\Invented\backup" }) },
                   [pscustomobject]@{ TaskName = "JAV_AI start at logon"; TaskPath = "\Other\"; State = "Ready";
                                      Actions = @([pscustomobject]@{ WorkingDirectory = "D:\Invented\other" }) })
        if ($env:STANDIN_TASK) {
            $state = if ($env:STANDIN_STATE) { $env:STANDIN_STATE } else { "Ready" }
            $tasks += [pscustomobject]@{ TaskName = "JAV_AI start at logon"; TaskPath = "\"; State = $state;
                                         Actions = @([pscustomobject]@{ WorkingDirectory = $env:STANDIN_TASK }) } }
        $tasks }
    function Write-NotFound([string]$Name) {
        Write-Error -Message "No MSFT_ScheduledTask objects found with property 'TaskName' equal to '$Name'." `
            -Category ObjectNotFound -ErrorId "CmdletizationQuery_NotFound" }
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
            [pscustomobject]@{ LastRunTime = "2026-12-05 08:00:00"; LastTaskResult = 0 } } }
    function Register-ScheduledTask { [CmdletBinding()] param([string]$TaskName, $Action, $Trigger, $Settings, $Principal,
        [string]$Description, [switch]$Force)
        [void]$global:calls.Add("register")
        if (Test-StandInFails "register") { return }
        if ($env:STANDIN_TASK -and -not $Force) {
            Write-Error -Message "Cannot create a file when that file already exists." -Category ResourceExists; return }
        $global:reg = [pscustomobject]@{ name = $TaskName; description = $Description; execute = $Action.Execute;
            arguments = $Action.Arguments; workdir = $Action.WorkingDirectory; trigger = $Trigger.CimClass.CimClassName;
            delay = $Trigger.Delay; user = $Trigger.UserId; principal = $Principal.UserId; logon = "$($Principal.LogonType)";
            runlevel = "$($Principal.RunLevel)"; when_available = $Settings.StartWhenAvailable;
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

HARNESS = STANDINS + r"""
$out = @()
$code = 0
$extra = @{}
if ($env:STANDIN_DELAY) { $extra["DelaySec"] = [int]$env:STANDIN_DELAY }
try { $out = @(& $env:STANDIN_SCRIPT $env:STANDIN_ACTION @extra 2>&1 | ForEach-Object { "$_" }); $code = $LASTEXITCODE }
catch { $out += "ERROR: $($_.Exception.Message)"; $code = -1 }
[pscustomobject]@{ out = $out; code = $code; calls = @($global:calls); reg = $global:reg } | ConvertTo-Json -Depth 4 -Compress
"""

# The stand-in start script: says it started, or stops with a code, or with an error, as the test asks
STAND_IN_START = r"""param([string]$Action)
$ErrorActionPreference = "Stop"
if ($env:STANDIN_START -eq "fail") { Write-Output "api stopped at start-up: port taken"; exit 1 }
if ($env:STANDIN_START -eq "throw") { Write-Output "starting"; throw "Start-Process failed: access denied" }
Write-Output "api started ($Action)"
"""


def _install_root(tmp_path: Path, *, venv: str = "ok", git: str = "dir", start: bool = True) -> Path:
    """A project folder with the real task script and, unless asked not to, a stand-in start script and a .venv.

    `venv`: "ok", "broken" (its Scripts folder without python.exe) or "none". `git`: "dir" for a main checkout
    (where the live service runs, and where install is meant to work), "file" for a linked worktree.
    """
    root = tmp_path / "jav"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / "autostart-task.ps1")
    if start:
        (root / "scripts" / "dev.ps1").write_text(STAND_IN_START, encoding="utf-8")
    if venv in ("ok", "broken"):
        (root / ".venv" / "Scripts").mkdir(parents=True)
    if venv == "ok":
        (root / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    if git == "dir":
        (root / ".git").mkdir()
    elif git == "file":
        (root / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    return root


def _run(tmp_path: Path, root: Path, action: str, **env: str) -> dict:
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8")
    full = {**os.environ, "STANDIN_SCRIPT": str(root / "scripts" / "autostart-task.ps1"), "STANDIN_ACTION": action,
            "STANDIN_TASK": "", "STANDIN_STATE": "", "STANDIN_LOOKUP": "", "STANDIN_FAIL": "", "STANDIN_START": "",
            "STANDIN_DELAY": "", **env}
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                          capture_output=True, encoding="utf-8", errors="replace", timeout=180, env=full, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


@windows_powershell
def test_install_registers_a_hidden_logon_task_in_the_user_s_session(tmp_path) -> None:
    root = _install_root(tmp_path)  # a main checkout: its .git is a folder
    got = _run(tmp_path, root, "install")
    reg = got["reg"]
    assert got["calls"] == ["get", "register"]
    assert got["out"] == [f"Installed: '{NAME}' at {reg['user']}'s logon, 30 s later, starting {root} "
                          f"(log: {root / 'runs' / 'dev' / 'autostart.log'})."]
    assert reg["name"] == NAME and reg["description"].startswith("58_JAV_AI: starts the local service")
    assert reg["trigger"] == "MSFT_TaskLogonTrigger" and reg["delay"] == "PT30S"
    assert reg["user"] == f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
    assert reg["principal"] == reg["user"]
    assert (reg["logon"], reg["runlevel"]) == ("Interactive", "Limited")  # the user's own session, no password or elevation
    assert reg["when_available"] and reg["on_batteries"] and reg["keeps_on_batteries"]
    assert reg["limit"] == "PT0S" and reg["multiple"] == "IgnoreNew" and reg["priority"] == 4  # no limit, normal priority
    assert reg["execute"].lower().endswith("powershell.exe") and reg["workdir"] == str(root)
    assert reg["arguments"] == ("-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass "
                                f'-File "{root / "scripts" / "autostart-task.ps1"}" logon')


@windows_powershell
def test_install_takes_the_delay_it_is_given(tmp_path) -> None:
    root = _install_root(tmp_path)
    got = _run(tmp_path, root, "install", STANDIN_DELAY="90")
    assert got["reg"]["delay"] == "PT90S" and ", 90 s later, " in got["out"][-1]


@windows_powershell
@pytest.mark.parametrize(("setup", "said"), [({"venv": "none"}, "Missing: the .venv of"),
                                             ({"venv": "broken"}, "Missing: the .venv of"),
                                             ({"git": "file"}, "is a linked worktree"),
                                             ({"start": False}, "dev.ps1")])
def test_install_refuses_before_registering_anything(tmp_path, setup, said) -> None:
    got = _run(tmp_path, _install_root(tmp_path, **setup), "install")
    assert got["out"][-1].startswith("ERROR: ") and said in got["out"][-1] and "register" not in got["calls"]


@windows_powershell
def test_install_over_a_task_that_starts_another_folder_says_so(tmp_path) -> None:
    root = _install_root(tmp_path)
    got = _run(tmp_path, root, "install", STANDIN_TASK="D:\\Invented\\worktree")
    assert f"warning: '{NAME}' started D:\\Invented\\worktree; it now starts {root}" in got["out"]
    assert got["calls"] == ["get", "register"] and got["reg"]["workdir"] == str(root)  # registered over it (-Force)
    assert got["out"][-1].startswith(f"Installed: '{NAME}' at ")


@windows_powershell
def test_install_over_its_own_task_gives_no_warning(tmp_path) -> None:
    root = _install_root(tmp_path)
    got = _run(tmp_path, root, "install", STANDIN_TASK=str(root))
    assert len(got["out"]) == 1 and got["out"][0].startswith(f"Installed: '{NAME}' at ")
    assert got["reg"]["workdir"] == str(root)


@windows_powershell
def test_status_says_not_installed_installed_and_another_folder(tmp_path) -> None:
    root = _install_root(tmp_path)
    none = _run(tmp_path, root, "status")
    assert none["out"] == [f"Not installed: '{NAME}' (install: .\\scripts\\autostart-task.ps1 install)."]
    assert none["code"] in (0, None)
    here = _run(tmp_path, root, "status", STANDIN_TASK=str(root))
    assert here["out"] == [f"{NAME}: Ready; last run 2026-12-05 08:00:00 (result 0); starts {root}"]
    assert here["calls"] == ["get", f"info:\\{NAME}"]  # the found task's own run times, not another's
    there = _run(tmp_path, root, "status", STANDIN_TASK="D:\\Invented\\worktree")
    assert there["out"][-1] == f"warning: it starts D:\\Invented\\worktree, not this folder ({root})"


@windows_powershell
@pytest.mark.parametrize(("lookup", "said"), [
    ("fail", "the Task Scheduler service is not running"),
    # the command itself missing: its error is "not found" too, but not the Task Scheduler's own (review round 3)
    ("no-command", "The term 'Get-ScheduledTask' is not recognized as the name of a cmdlet."),
])
def test_a_failed_lookup_is_an_error_not_not_installed(tmp_path, lookup, said) -> None:
    root = _install_root(tmp_path)
    for action in ("status", "remove", "run", "install"):
        got = _run(tmp_path, root, action, STANDIN_LOOKUP=lookup)
        assert got["out"][-1] == f"ERROR: {said}", action
        assert not any(c.startswith(("unregister", "start", "register")) for c in got["calls"]), action


@windows_powershell
@pytest.mark.parametrize(("action", "failing", "success"), [("install", "register", "Installed: "),
                                                            ("remove", "unregister", "Removed: "),
                                                            ("run", "start", "Started: "),
                                                            ("status", "info", f"{NAME}: ")])
def test_a_failed_task_scheduler_call_stops_with_its_error(tmp_path, action, failing, success) -> None:
    root = _install_root(tmp_path)
    got = _run(tmp_path, root, action, STANDIN_TASK=str(root), STANDIN_FAIL=failing)
    assert got["out"][-1] == f"ERROR: access denied ({failing})"
    assert not any(line.startswith(success) for line in got["out"])


@windows_powershell
def test_remove_and_run_act_only_on_an_installed_task(tmp_path) -> None:
    root = _install_root(tmp_path)
    assert _run(tmp_path, root, "remove")["out"] == [f"Not installed: '{NAME}'."]
    # the found task only: not the backup's, not every task, not the task of the same name in another folder
    removed = _run(tmp_path, root, "remove", STANDIN_TASK=str(root))
    assert removed["calls"] == ["get", f"unregister:\\{NAME}"] and removed["out"] == [f"Removed: '{NAME}'."]
    refused = _run(tmp_path, root, "run")
    assert refused["out"][-1].startswith(f"ERROR: Not installed: '{NAME}'")
    assert not any(c.startswith("start") for c in refused["calls"])
    started = _run(tmp_path, root, "run", STANDIN_TASK=str(root))
    assert started["calls"] == ["get", f"start:\\{NAME}"] and started["out"][-1].startswith(f"Started: '{NAME}'")
    # review round 2: a run while the task still runs would be dropped by the Task Scheduler (IgnoreNew); it is said
    busy = _run(tmp_path, root, "run", STANDIN_TASK=str(root), STANDIN_STATE="Running")
    assert busy["calls"] == ["get"] and busy["out"] == [f"Already running: '{NAME}' (log: {root / 'runs' / 'dev' / 'autostart.log'})."]


@windows_powershell
@pytest.mark.parametrize(("start", "code", "logged"), [
    ("", 0, ["api started (start)"]),
    ("fail", 1, ["api stopped at start-up: port taken"]),
    ("throw", 1, ["starting", "the start stopped: Start-Process failed: access denied"]),
])
def test_the_logon_step_logs_the_start_and_an_error_that_stopped_it(tmp_path, start, code, logged) -> None:
    root = _install_root(tmp_path)
    log_file = root / "runs" / "dev" / "autostart.log"
    log_file.parent.mkdir(parents=True)
    log_file.write_text("an earlier logon's start\n", encoding="utf-8")
    got = _run(tmp_path, root, "logon", STANDIN_START=start)
    assert got["code"] == code
    log = log_file.read_text(encoding="utf-8-sig").splitlines()
    assert "an earlier logon's start" not in log  # each start's log replaces the previous one
    assert len(log) >= len(logged), log
    for line, written in zip(logged, log, strict=False):  # the log begins with these lines, in this order
        assert written.startswith(line), (line, log)


@windows_powershell
def test_the_logon_step_makes_the_log_folder_on_a_fresh_install(tmp_path) -> None:
    root = _install_root(tmp_path)  # no runs folder yet
    got = _run(tmp_path, root, "logon")
    assert got["code"] == 0
    assert (root / "runs" / "dev" / "autostart.log").read_text(encoding="utf-8-sig").splitlines() == ["api started (start)"]


def test_the_task_script_is_ascii_for_windows_powershell() -> None:
    assert SCRIPT.read_bytes().isascii()  # Windows PowerShell 5.1 can misread a non-ASCII literal


def test_the_start_script_s_status_says_whether_it_starts_at_logon() -> None:
    text = START.read_text(encoding="utf-8")
    status = text[text.index('    "status" {'):text.index('    "stop" {')]  # the status action's own block
    # a statement of its own, not commented out and with nothing swallowing its lines
    assert re.search(r'^\s*& \(Join-Path \$PSScriptRoot "autostart-task\.ps1"\) status\s*$', status, re.MULTILINE)


@windows_powershell
def test_the_task_script_parses() -> None:
    parse = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
             f"'{SCRIPT}', [ref]$null, [ref]$e); $e.Count")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", parse],
                         capture_output=True, text=True, timeout=120, check=True)
    assert out.stdout.strip() == "0"
