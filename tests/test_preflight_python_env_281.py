"""281: the preflight's "python" line names an activated environment that is not the project's own.

The project's scripts and hooks call `.venv\\Scripts\\python.exe` by its path, but a plain `python` runs whatever the
shell the session started from activated. A linked worktree runs the main checkout's interpreter, whether or not the
internal documents are there. The tests build the folders in a temporary directory; no real environment is read.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from jav.core import devstate
from jav.devtools import preflight


@pytest.fixture()
def project(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / ".venv").mkdir(parents=True)
    (tmp_path / "main" / ".venv").mkdir(parents=True)
    monkeypatch.setattr(preflight, "PROJECT_ROOT", root)
    return tmp_path


def test_no_activated_environment_is_fine(project) -> None:
    ok, msg = preflight.python_env_status({}, main=project / "main")
    assert ok and "no environment activated" in msg


@pytest.mark.parametrize("where", ["proj", "main"])
def test_the_project_s_own_environment_is_fine(project, where) -> None:
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(project / where / ".venv")}, main=project / "main")
    assert ok and "own environment" in msg


def test_another_checkout_s_environment_is_named(project) -> None:
    other = project / "old-worktree" / ".venv"
    other.mkdir(parents=True)
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(other)}, main=project / "main")
    assert not ok and "another environment is active" in msg and str(other) in msg


def test_an_environment_whose_folder_is_gone_is_named(project) -> None:
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(project / "deleted" / ".venv")}, main=project / "main")
    assert not ok and "no longer exists" in msg


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_a_fresh_clones_worktree_accepts_the_main_checkouts_environment(tmp_path, monkeypatch) -> None:
    """A fresh clone has no internal documents, so the documents stay in the worktree; the interpreter is still the
    main checkout's, as the hook launcher finds it."""
    main = tmp_path / "clone"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "-c", "user.name=T", "-c", "user.email=t" + "@" + "example.com", "commit", "-q", "--allow-empty", "-m",
         "init")
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", "-b", "stage", str(worktree))
    (main / ".venv").mkdir()
    common = _git(worktree, "rev-parse", "--git-common-dir")
    assert devstate.docs_root(worktree, common) == worktree  # no docs/handoffs in the clone
    found = devstate.main_checkout(worktree, common)
    assert found == main.resolve()
    monkeypatch.setattr(preflight, "PROJECT_ROOT", worktree)
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(main / ".venv")}, main=found)
    assert ok and "own environment" in msg
    assert devstate.main_checkout(worktree, "") == worktree  # no git answer: the checkout itself
    # the default the preflight itself uses: git is asked from this checkout (the worktree)
    monkeypatch.setattr(devstate, "PROJECT_ROOT", worktree)
    assert devstate.main_checkout() == main.resolve()
    ok, msg = preflight.python_env_status({"VIRTUAL_ENV": str(main / ".venv")})
    assert ok and "own environment" in msg


@pytest.mark.parametrize("green", [True, False])
def test_the_preflight_prints_the_python_line_and_fails_when_it_is_red(monkeypatch, capsys, tmp_path, green) -> None:
    from jav.ai import jev_version
    from jav.devtools import engine_matrix
    from jav.runtime import deps_audit

    fine = (True, "fine")
    monkeypatch.setattr(preflight, "flow_lint_summary", lambda: [])
    monkeypatch.setattr(engine_matrix, "status", lambda: fine)
    monkeypatch.setattr(preflight.cfg, "report", lambda: [])
    for name in ("handoff_status", "ocr_status", "data_guard_status", "merge_gate_status", "lang_guard_status"):
        monkeypatch.setattr(preflight, name, lambda: fine)
    monkeypatch.setattr(preflight, "breakage_kits_status", lambda: (True, "the kits line"))
    monkeypatch.setattr(preflight, "python_env_status", lambda: (green, "the python line"))
    monkeypatch.setattr(devstate, "git_state", lambda: None)
    for module in (deps_audit, jev_version):
        monkeypatch.setattr(module, "status", lambda: None)
        monkeypatch.setattr(module, "verdict", lambda _status: fine)
    monkeypatch.setattr(devstate, "ruff_findings", lambda: None)
    monkeypatch.setattr(devstate, "lint_verdict", lambda *_args, **_kwargs: fine)
    monkeypatch.setattr(devstate, "lint_limit", lambda: 0)
    monkeypatch.setattr(devstate, "ruff_pinned", lambda: None)
    monkeypatch.setattr(preflight, "write_state", lambda: tmp_path / "STATE.md")
    code = preflight.preflight(skip_pytest=True)
    out = capsys.readouterr().out
    assert f"- {'OK  ' if green else 'FAIL'} python: the python line" in out
    assert "- OK   backup folders: no further folder is set" in out  # 286: the backup's further folders, checked
    assert "- OK   UI build: " in out  # 287: whether the UI build is as new as its sources, a notice
    assert "- OK   breakage kits: the kits line" in out  # 295: every kit's lines in place
    assert code == (0 if green else 1)
