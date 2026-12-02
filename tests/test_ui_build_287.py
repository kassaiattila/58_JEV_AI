"""287 (T-kiadas-felulet-build-286): whether the UI build is as new as the UI's sources.

Restarting the service does not build the UI. In 2026-11/12 the main folder's build stayed at 2026-11-03 for four
releases, so their approved screen changes were never served, and nothing said so. The health endpoint, the start
script and the start-up check now name a build older than its sources.
"""

from __future__ import annotations

import os
from pathlib import Path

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


def test_a_build_older_than_its_sources_is_named_with_the_fix(tmp_path) -> None:
    now = 1_800_000_000.0
    ui = _ui(tmp_path, built=now - DAY, source=now)
    said = version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui))
    assert said is not None and "is older than its source src/views/Page.tsx" in said
    assert said.endswith("build it: cd ui; npm run build (served at once, no restart needed)")
    os.utime(ui / "dist/index.html", (now + 1, now + 1))  # built after the change: current
    assert version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui)) is None
    os.utime(ui / "dist/index.html", (now, now))  # the same moment: current
    assert version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui)) is None
    assert version.ui_build_stale(ui / "dist", None) is None  # no sources to compare with


def test_no_build_is_named(tmp_path) -> None:
    ui = _ui(tmp_path, built=None, source=1_800_000_000.0)
    said = version.ui_build_stale(ui / "dist", version.ui_sources_newest(ui))
    assert said is not None and said.startswith("there is no UI build (dist/index.html)")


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


def test_the_start_script_warns_about_a_stale_build() -> None:
    text = (Path(__file__).resolve().parents[1] / "scripts" / "dev.ps1").read_text(encoding="utf-8")
    assert "($r.Content | ConvertFrom-Json).ui_build_stale" in text
    assert 'if ($stale) { Write-Output "warning: $stale" }' in text


def test_the_release_step_builds_the_ui_and_checks_it() -> None:
    root = Path(__file__).resolve().parents[1]
    skill = (root / ".claude" / "skills" / "jav-release" / "SKILL.md").read_text(encoding="utf-8")
    assert "cd ui; npm run build" in skill and "ui_build_stale" in skill
    dev = (root / "docs" / "guides" / "DEVELOPMENT.md").read_text(encoding="utf-8")
    assert "cd ui; npm run build" in dev and "ui_build_stale" in dev
