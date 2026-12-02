"""287 (T-kiadas-felulet-build-286): whether the UI build is as new as the UI's sources.

Restarting the service does not build the UI. In 2026-11/12 the main folder's build stayed at 2026-11-03 for four
releases, so their approved screen changes were never served, and nothing said so. The health endpoint, the start
script and the start-up check now name a build older than its sources.
"""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jav.core import version
from jav.devtools import preflight
from jav.service import api

DAY = 86400.0


def _ui(tmp_path: Path, *, built: float | None, source: float) -> Path:
    """A UI folder whose sources were last changed at `source` and whose build (if any) was made at `built`."""
    ui = tmp_path / "ui"
    for rel in ("src/views/Page.tsx", "src/main.tsx", "index.html", "package.json", "vite.config.ts"):
        path = ui / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (source - DAY, source - DAY))
    os.utime(ui / "src/views/Page.tsx", (source, source))
    if built is not None:
        (ui / "dist").mkdir()
        (ui / "dist/index.html").write_text("<html></html>", encoding="utf-8")
        os.utime(ui / "dist/index.html", (built, built))
    return ui


def test_the_newest_source_is_found_among_what_the_build_is_made_from(tmp_path) -> None:
    now = 1_800_000_000.0
    ui = _ui(tmp_path, built=now - 10, source=now)
    assert version.ui_sources_newest(ui) == (now, "src/views/Page.tsx")
    for rel in ("dist/assets/index.js", "node_modules/pkg/index.js", "eslint.config.js", "runs/x.json"):
        path = ui / rel  # neither the build, the packages, the lint settings nor stray folders are sources
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (now + DAY, now + DAY))
    assert version.ui_sources_newest(ui) == (now, "src/views/Page.tsx")
    os.utime(ui / "src" / "views", (now + DAY, now + DAY))  # a folder's own time (a file removed from it) is not a source's
    assert version.ui_sources_newest(ui) == (now, "src/views/Page.tsx")
    os.utime(ui / "package.json", (now + 5, now + 5))  # a version bump is a source too
    assert version.ui_sources_newest(ui) == (now + 5, "package.json")
    assert version.ui_sources_newest(tmp_path / "none") is None


def test_each_kind_of_source_counts(tmp_path) -> None:
    """Review round 1: what the build is made from, named one by one."""
    now = 1_800_000_000.0
    for n, rel in enumerate(("src/a.tsx", "public/logo.svg", "index.html", "package.json", "package-lock.json",
                             "vite.config.ts", "tsconfig.json")):
        ui = _ui(tmp_path / str(n), built=now - DAY, source=now)
        path = ui / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (now + 60, now + 60))
        assert version.ui_sources_newest(ui) == (now + 60, rel)


def _stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def test_a_build_older_than_its_sources_is_named_with_the_fix(tmp_path) -> None:
    now = 1_800_000_000.0
    ui = _ui(tmp_path, built=now - DAY, source=now)
    said = version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui))
    assert said is not None and "is older than its source src/views/Page.tsx" in said
    assert f"the UI build ({_stamp(now - DAY)}) is older than its source src/views/Page.tsx ({_stamp(now)})" in said
    assert said.endswith("build it: cd ui; npm run build (served at once, no restart needed)")
    os.utime(ui / "dist/index.html", (now + 1, now + 1))  # built after the change: current
    assert version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui)) is None
    os.utime(ui / "dist/index.html", (now, now))  # the same moment: current
    assert version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui)) is None
    assert version.ui_build_stale(ui / "dist", None) is None  # no sources to compare with


def test_no_build_is_named(tmp_path) -> None:
    ui = _ui(tmp_path, built=None, source=1_800_000_000.0)
    said = version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui))
    assert said == f"there is no UI build (dist/index.html); {version.BUILD_HINT}"


def test_a_build_or_a_source_that_cannot_be_read_is_said(tmp_path, monkeypatch, caplog) -> None:
    """Review round 1: only a missing file is quiet; a refused one is named."""
    now = 1_800_000_000.0
    ui = _ui(tmp_path, built=now + 60, source=now)
    real = Path.stat

    refused = {ui / "src" / "views" / "Page.tsx", ui / "dist" / "index.html"}

    def stat(self, *args, **kwargs):
        if self in refused:
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    newest = version.ui_sources_newest(ui)
    assert newest == (now - DAY, "src/main.tsx")  # the refused, newest one is said; the others still count
    assert f"the UI source {ui / 'src' / 'views' / 'Page.tsx'} could not be read (PermissionError" in caplog.text
    said = version.ui_build_stale(ui / "dist", newest)
    assert said is not None and said.startswith("the UI build (dist/index.html) could not be read (PermissionError")


def test_the_health_names_a_stale_build_against_the_sources_the_service_started_with(tmp_path, monkeypatch) -> None:
    now = 1_800_000_000.0
    ui = _ui(tmp_path, built=now - DAY, source=now)
    monkeypatch.setattr(api, "UI_DIST", ui / "dist")
    c = TestClient(api.create_app(store_path=tmp_path / "w.sqlite"), base_url="http://127.0.0.1:8930")
    stale = c.get("/api/health").json()["ui_build_stale"]
    assert stale is not None and "is older than its source src/views/Page.tsx" in stale
    os.utime(ui / "dist/index.html", (now + 60, now + 60))  # a new build is seen at once, without a restart
    assert c.get("/api/health").json()["ui_build_stale"] is None
    os.utime(ui / "src/main.tsx", (now + DAY, now + DAY))  # a source changed after the start: not this service's code
    assert c.get("/api/health").json()["ui_build_stale"] is None


def test_the_start_up_check_gives_a_notice_never_a_failure(tmp_path) -> None:
    now = 1_800_000_000.0
    ui = _ui(tmp_path, built=now - DAY, source=now)
    ok, msg = preflight.ui_build_status(ui)
    assert ok and "is older than its source src/views/Page.tsx" in msg
    os.utime(ui / "dist/index.html", (now + 1, now + 1))
    assert preflight.ui_build_status(ui) == (True, "the UI build is as new as its sources")
    bare = _ui(tmp_path / "bare", built=None, source=now)
    assert preflight.ui_build_status(bare) == (True, "no UI build in this folder (ui/dist); the service serves none from here")


def test_the_start_script_calls_the_check_once_the_service_answers() -> None:
    text = (Path(__file__).resolve().parents[1] / "scripts" / "dev.ps1").read_text(encoding="utf-8")
    assert 'Write-Output "api answers: http://127.0.0.1:$Port/"' + "\n                Show-UiBuildState $r.Content" in text


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="Windows PowerShell is not on this machine")
def test_the_start_script_warns_about_a_stale_build_and_an_unreadable_answer(tmp_path) -> None:
    """Review round 1: the check is run, not only read: a stale build and an answer it cannot read are both said."""
    script = Path(__file__).resolve().parents[1] / "scripts" / "dev.ps1"
    answers = tmp_path / "answers.txt"
    answers.write_text('{"ui_build_stale": "the UI build is old"}\n{"ui_build_stale": null}\n{}\nnot json\n', encoding="utf-8")
    run = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "  # an error message in the system language
           "$e = $null; $ast = [System.Management.Automation.Language.Parser]::ParseFile("
           f"'{script}', [ref]$null, [ref]$e); "
           "$fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
           "-and $n.Name -eq 'Show-UiBuildState' }, $true) | Select-Object -First 1; "
           ". ([scriptblock]::Create($fn.Extent.Text)); "
           f"foreach ($a in (Get-Content -LiteralPath '{answers}' -Encoding UTF8)) {{ Write-Output '--'; Show-UiBuildState $a }}")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", run],
                         capture_output=True, encoding="utf-8", errors="replace", timeout=120, check=True).stdout.splitlines()
    blocks = "\n".join(out).split("--\n")[1:]
    assert blocks[0].strip() == "warning: the UI build is old"
    assert blocks[1].strip() == "" and blocks[2].strip() == ""  # current, or an older service without the field
    assert blocks[3].strip().startswith("warning: the UI build check could not read the health answer: ")


def test_the_release_step_builds_the_ui_and_checks_it() -> None:
    root = Path(__file__).resolve().parents[1]
    skill = (root / ".claude" / "skills" / "jav-release" / "SKILL.md").read_text(encoding="utf-8")
    assert "cd ui; npm run build" in skill and "ui_build_stale" in skill
    assert "a drift, or a `ui_build_stale` (or the UI build failed), do not push" in skill  # review round 1
    dev = (root / "docs" / "guides" / "DEVELOPMENT.md").read_text(encoding="utf-8")
    assert "cd ui; npm run build" in dev and "ui_build_stale" in dev
