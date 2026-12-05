"""318 (Q-regi-lap-frissites): the interface's start installs the stale-build reload with its defaults (the tab's own
storage and the browser's reload) before the first render. The behaviour itself: ui/src/staleBuild318.test.tsx."""

from __future__ import annotations

from pathlib import Path

MAIN = Path(__file__).resolve().parents[1] / "ui" / "src" / "main.tsx"


def test_the_start_installs_the_reload_with_its_defaults_before_the_first_render() -> None:
    text = MAIN.read_text(encoding="utf-8")
    assert text.count("installStaleBuildReload();") == 1  # no arguments: the defaults the browser tab runs with
    assert text.index("installStaleBuildReload();") < text.index("createRoot(")
