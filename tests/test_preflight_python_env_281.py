"""281: the preflight's "python" line names an activated environment that is not the project's own.

The project's scripts and hooks call `.venv\\Scripts\\python.exe` by its path, but a plain `python` runs whatever the
shell the session started from activated. The tests build the folders in a temporary directory; no real environment
is read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jav.core import devstate
from jav.devtools import preflight


@pytest.fixture()
def project(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / ".venv").mkdir(parents=True)
    main = tmp_path / "main"
    (main / ".venv").mkdir(parents=True)
    monkeypatch.setattr(preflight, "PROJECT_ROOT", root)
    monkeypatch.setattr(devstate, "docs_root", lambda: main)
    return tmp_path


def test_no_activated_environment_is_fine(project) -> None:
    ok, msg = preflight.python_env_status({})
    assert ok and "no environment activated" in msg


@pytest.mark.parametrize("where", ["proj", "main"])
def test_the_project_s_own_environment_is_fine(project, where) -> None:
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(project / where / ".venv")})
    assert ok and "own environment" in msg


def test_another_checkout_s_environment_is_named(project) -> None:
    other = project / "old-worktree" / ".venv"
    other.mkdir(parents=True)
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(other)})
    assert not ok and "another environment is active" in msg and str(other) in msg


def test_an_environment_whose_folder_is_gone_is_named(project) -> None:
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(project / "deleted" / ".venv")})
    assert not ok and "no longer exists" in msg
