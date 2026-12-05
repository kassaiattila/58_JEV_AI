"""314 (the owner's request of 2026-12-05): the local service and its workers start at the user's logon.

Plain-language summary: after a restart of the machine nothing ran until someone started it by hand. A Windows Task
Scheduler task, installed by `scripts/autostart-task.ps1`, starts `scripts/dev.ps1 start` hidden at the signed-in
user's logon, in that user's session (the mailbox download reads its Outlook), and `dev.ps1 status` says whether it is
installed. These tests read the scripts; they install nothing.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "autostart-task.ps1"
START = ROOT / "scripts" / "dev.ps1"


def test_the_task_starts_the_start_script_hidden_at_the_user_s_logon() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert '$StartScript = Join-Path $PSScriptRoot "dev.ps1"' in text and "& '$StartScript' start *> '$Log'" in text
    assert "New-ScheduledTaskTrigger -AtLogOn -User $userId" in text and '$taskTrigger.Delay = "PT$($DelaySec)S"' in text
    assert "-LogonType Interactive -RunLevel Limited" in text  # the user's own session, no password, no elevation
    assert "-WindowStyle Hidden" in text and "-MultipleInstances IgnoreNew" in text
    assert '[ValidateSet("install", "remove", "status", "run")]' in text


def test_the_task_script_is_ascii_for_windows_powershell() -> None:
    assert SCRIPT.read_bytes().isascii()  # Windows PowerShell 5.1 can misread a non-ASCII literal


def test_the_start_script_s_status_says_whether_it_starts_at_logon() -> None:
    assert '& (Join-Path $PSScriptRoot "autostart-task.ps1") status' in START.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="Windows PowerShell is not on this machine")
def test_the_task_script_parses() -> None:
    parse = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
             f"'{SCRIPT}', [ref]$null, [ref]$e); $e.Count")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", parse],
                         capture_output=True, text=True, timeout=120, check=True)
    assert out.stdout.strip() == "0"
