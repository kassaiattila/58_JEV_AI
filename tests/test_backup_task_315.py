"""315: the daily backup's scheduled task script handles the Task Scheduler as the start at logon's does (314).

Plain-language summary: `scripts/backup-task.ps1` installs, shows, runs and removes the daily backup's Windows Task
Scheduler task. It now looks the task up by name in the root folder and reads only the scheduler's own "not found" as
"not installed"; every other failed call stops with its error; remove, status and run act on the task it found; a run
while the backup still runs is said; a task that has not run yet says so. The tests run the script in Windows
PowerShell with the scheduler's commands replaced by stand-ins (`tests/task_scheduler_standins.py`), so nothing is
installed or started.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

import pytest

from tests.task_scheduler_standins import parses, run_task_script, windows_powershell

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backup-task.ps1"
NAME = "JAV_AI napi mentes"  # the name it was installed under, kept (renaming would leave the installed task behind)
RESULT = "result: store\\backups\\backup-status.json"


def _root(tmp_path: Path, *, pythonw: bool = True) -> Path:
    """A project folder with the real script, the service settings' backup time and (unless asked not to) pythonw."""
    root = tmp_path / "jav"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / "backup-task.ps1")
    (root / "configs").mkdir()
    (root / "configs" / "service.json").write_text(json.dumps({"backup": {"schedule": "12:00"}}), encoding="utf-8")
    if pythonw:
        (root / ".venv" / "Scripts").mkdir(parents=True)
        (root / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
    return root


def _run(tmp_path: Path, root: Path, action: str, **env: str) -> dict:
    return run_task_script(tmp_path, root / "scripts" / "backup-task.ps1", action, name=NAME,
                           other="JAV_AI start at logon", **env)


@windows_powershell
def test_install_registers_the_daily_backup_in_the_user_s_session(tmp_path) -> None:
    root = _root(tmp_path)
    got = _run(tmp_path, root, "install", STANDIN_TASK=str(root))  # over the installed task: -Force
    reg = got["reg"]
    assert got["calls"] == ["register"]
    assert got["out"] == [f"Installed: '{NAME}' daily at 12:00 (missed runs start at next logon/boot)."]
    assert reg["name"] == NAME and reg["description"].startswith("58_JAV_AI: the daily store backup")
    # the trigger keeps its start in UTC ("...Z"): the service settings' 12:00 is local time
    start = datetime.fromisoformat(reg["start"].replace("Z", "+00:00")).astimezone()
    assert reg["trigger"] == "MSFT_TaskDailyTrigger" and start.strftime("%H:%M") == "12:00" and reg["days"] == 1
    assert reg["execute"] == str(root / ".venv" / "Scripts" / "pythonw.exe")
    assert reg["arguments"] == "-X utf8 -m jav.cli backup --scheduled" and reg["workdir"] == str(root)
    assert reg["principal"] == f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
    assert (reg["logon"], reg["runlevel"]) == ("Interactive", "Limited")
    assert reg["when_available"] and reg["on_batteries"] and reg["keeps_on_batteries"]
    assert reg["limit"] == "PT1H" and reg["multiple"] == "IgnoreNew"


@windows_powershell
def test_install_refuses_without_the_venv_s_pythonw(tmp_path) -> None:
    got = _run(tmp_path, _root(tmp_path, pythonw=False), "install")
    assert got["out"][-1].startswith("ERROR: Missing: ") and "pythonw.exe" in got["out"][-1]
    assert "register" not in got["calls"]


@windows_powershell
def test_status_says_not_installed_installed_and_never_run(tmp_path) -> None:
    root = _root(tmp_path)
    assert _run(tmp_path, root, "status")["out"] == [f"Not installed: '{NAME}'."]
    here = _run(tmp_path, root, "status", STANDIN_TASK=str(root))
    assert here["out"] == [f"{NAME}: Ready; last run 2026-12-05 08:00:00 (result 0); next run 2026-12-06 12:00:00"]
    assert here["calls"] == ["get", f"info:\\{NAME}"]  # the found task's own run times
    never = _run(tmp_path, root, "status", STANDIN_TASK=str(root), STANDIN_RESULT="267011")
    assert never["out"] == [f"{NAME}: Ready; never run; next run 2026-12-06 12:00:00"]


@windows_powershell
@pytest.mark.parametrize(("lookup", "said"), [
    ("fail", "the Task Scheduler service is not running"),
    ("no-command", "The term 'Get-ScheduledTask' is not recognized as the name of a cmdlet."),
])
def test_a_failed_lookup_is_an_error_not_not_installed(tmp_path, lookup, said) -> None:
    root = _root(tmp_path)
    for action in ("status", "remove", "run"):
        got = _run(tmp_path, root, action, STANDIN_TASK=str(root), STANDIN_LOOKUP=lookup)
        assert got["out"][-1] == f"ERROR: {said}", action
        assert not any(c.startswith(("unregister", "start")) for c in got["calls"]), action


@windows_powershell
@pytest.mark.parametrize(("action", "failing", "success"), [("install", "register", "Installed: "),
                                                            ("remove", "unregister", "Removed: "),
                                                            ("run", "start", "Started: "),
                                                            ("status", "info", f"{NAME}: ")])
def test_a_failed_task_scheduler_call_stops_with_its_error(tmp_path, action, failing, success) -> None:
    root = _root(tmp_path)
    got = _run(tmp_path, root, action, STANDIN_TASK=str(root), STANDIN_FAIL=failing)
    assert got["out"][-1] == f"ERROR: access denied ({failing})"
    assert not any(line.startswith(success) for line in got["out"])


@windows_powershell
def test_remove_and_run_act_on_the_found_task_only(tmp_path) -> None:
    root = _root(tmp_path)
    assert _run(tmp_path, root, "remove")["out"] == [f"Not installed: '{NAME}'."]
    # the found task only: not the start at logon's, not every task, not the task of the same name in another folder
    removed = _run(tmp_path, root, "remove", STANDIN_TASK=str(root))
    assert removed["calls"] == ["get", f"unregister:\\{NAME}"] and removed["out"] == [f"Removed: '{NAME}'."]
    refused = _run(tmp_path, root, "run")
    assert refused["out"][-1].startswith(f"ERROR: Not installed: '{NAME}'")
    assert not any(c.startswith("start") for c in refused["calls"])
    started = _run(tmp_path, root, "run", STANDIN_TASK=str(root))
    assert started["calls"] == ["get", f"start:\\{NAME}"] and started["out"] == [f"Started: '{NAME}' ({RESULT})."]
    busy = _run(tmp_path, root, "run", STANDIN_TASK=str(root), STANDIN_STATE="Running")
    assert busy["calls"] == ["get"] and busy["out"] == [f"Already running: '{NAME}' ({RESULT})."]
    disabled = _run(tmp_path, root, "run", STANDIN_TASK=str(root), STANDIN_STATE="Disabled")  # review: no false "Started"
    assert disabled["calls"] == ["get"] and disabled["out"][-1].startswith(f"ERROR: Disabled: '{NAME}'")


def test_the_script_is_ascii_for_windows_powershell() -> None:
    assert SCRIPT.read_bytes().isascii()


@windows_powershell
def test_the_script_parses() -> None:
    assert parses(SCRIPT)
