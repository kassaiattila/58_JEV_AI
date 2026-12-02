"""The application's version in one place (071 S-verzió, 070 plan 2.1, audit A08 / §1).

- `VERSION`: the `[project] version` field of `pyproject.toml`, the single source. The UI package descriptor
  (`ui/package.json`, `ui/package-lock.json`) and the README's "Current stable version" line are bumped with it at
  release; `tests/test_version_071.py` checks that they match. Between two releases the version is the latest
  release's, and the development state is identified by the commit.
- `commit_info`: the working tree's commit (short id) and whether there are uncommitted changes. The service records
  this at start-up, so the health endpoint shows the code that actually runs in the process.
- `ui_build` (091): a fingerprint of the UI build the service hands out now; with the commit it lets a long-open
  browser tab notice that a newer version is running.
- `ui_sources_newest`, `ui_build_stale` (287): whether that build is older than the UI's sources. Restarting the
  service does not build the UI, so after a release that changed the UI the old build went on being served unnoticed
  (in 2026-11/12 for four releases); the health endpoint, the start script and the start-up check now say so.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import time
import tomllib
from pathlib import Path

from jav.core.config import PROJECT_ROOT

log = logging.getLogger(__name__)

VERSION: str = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def commit_info(root: Path | None = None) -> dict[str, str | bool | None]:
    """`{"commit": short id, "dirty": uncommitted changes}`; without git or outside a git repository both are None."""
    cwd = root or PROJECT_ROOT
    try:
        head = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=cwd, capture_output=True, text=True,
                              timeout=10)
        if head.returncode != 0:
            return {"commit": None, "dirty": None}
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=cwd,
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return {"commit": None, "dirty": None}
    return {"commit": head.stdout.strip(), "dirty": bool(status.stdout.strip()) if status.returncode == 0 else None}


def ui_build(dist: Path) -> str | None:
    """091: a short fingerprint of the UI build in `dist` (its entry page names the hash-named asset files, so a new
    build changes it); None without a build. Read on every call: a new build is served at once, even without a
    restart."""
    try:
        return hashlib.sha256((dist / "index.html").read_bytes()).hexdigest()[:12]
    except OSError:
        return None


# 287: what the UI build is made from (`npm run build`: type check and Vite); the lint settings are not among them
UI_SOURCES = ("src", "public", "index.html", "package.json", "package-lock.json", "vite.config.ts", "tsconfig.json")
BUILD_HINT = "build it: cd ui; npm run build (served at once, no restart needed)"


def ui_sources_newest(ui_root: Path) -> tuple[float, str] | None:
    """287: the newest modification time among the UI's sources and that file's path under `ui_root`; None without
    any. A merge or checkout gives the files it changes the time of that moment, so a build made before it is older."""
    newest: tuple[float, str] | None = None

    def unlisted(exc: OSError) -> None:  # T-release-guard-uto-287: a folder that cannot be listed is said, not skipped
        log.warning("version: a UI source folder could not be listed (%s: %s)", type(exc).__name__, exc)

    for name in UI_SOURCES:
        top = ui_root / name
        found = ([Path(folder) / f for folder, _dirs, files in os.walk(top, onerror=unlisted) for f in files]
                 if top.is_dir() else [top])
        for path in found:
            try:
                st = path.stat()
            except FileNotFoundError:
                continue  # not there (no `public/`), or gone meanwhile
            except OSError as exc:  # its time is unknown: said, and the others still count
                log.warning("version: the UI source %s could not be read (%s: %s)", path, type(exc).__name__, exc)
                continue
            if newest is None or st.st_mtime > newest[0]:  # a folder is walked, so only files are here
                newest = (st.st_mtime, path.relative_to(ui_root).as_posix())
    return newest


def ui_build_stale(dist: Path, newest: tuple[float, str] | None) -> str | None:
    """287: why the UI build in `dist` is not current, or None: there is none, or it is older than `newest` (the
    sources' newest file, from `ui_sources_newest`)."""
    try:
        built = (dist / "index.html").stat().st_mtime
    except FileNotFoundError:
        return f"there is no UI build ({dist.name}/index.html); {BUILD_HINT}"
    except OSError as exc:
        return f"the UI build ({dist.name}/index.html) could not be read ({type(exc).__name__}: {exc}); {BUILD_HINT}"
    if newest is not None and newest[0] > built:
        return (f"the UI build ({_stamp(built)}) is older than its source {newest[1]} ({_stamp(newest[0])}); "
                f"{BUILD_HINT}")
    return None


def _stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


__all__ = ["BUILD_HINT", "UI_SOURCES", "VERSION", "commit_info", "ui_build", "ui_build_stale", "ui_sources_newest"]
