"""281 (plan R, R5): the parallel mode of the role guard (`scripts/hooks/agent_guard.py`).

A synthetic git repository stands in for the main checkout, with a stage branch and a real git worktree under
`.claude/worktrees/` for each implementer, as Claude Code makes them. The tests feed the guard the hook inputs of the
lead and of an implementer: the slice manifests and `plan-check`, `on`, `issue`, the implementer's start under the
ceiling, its binding, its writes and commands, its report, its stop and the `cleanup`. The rules are the real
`configs/dev_gate.json`. No real repository data is read or written, and no key value is ever used: a key variable
is set to a placeholder only to see that the mode refuses it by name.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AT = "@"
STAGE = "stage-281"
KEY = "." + "env"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


@pytest.fixture()
def repo(tmp_path) -> Path:
    main = Path(os.path.realpath(tmp_path)) / "proj"  # the long path name, as git prints it
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.email", "t" + AT + "example.com")
    _git(main, "config", "user.name", "Test")
    for rel in ("jav/a.py", "jav/b.py", "tests/test_a_281.py", "tests/test_b_281.py", "README.md"):
        (main / rel).parent.mkdir(parents=True, exist_ok=True)
        (main / rel).write_text("x = 1\n", encoding="utf-8")
    (main / (KEY + ".example")).write_text("OPENAI_API_KEY=\n", encoding="utf-8")  # the tracked template, as in the real one
    (main / ".gitignore").write_text("runs/\n.claude/\n", encoding="utf-8")
    _git(main, "add", ".")
    _git(main, "commit", "-q", "-m", "init")
    _git(main, "switch", "-q", "-c", STAGE)
    (main / "jav" / "a.py").write_text("x = 2\n", encoding="utf-8")
    _git(main, "commit", "-q", "-am", "feat: the stage starts (281)")
    return main


@pytest.fixture()
def guard(repo, monkeypatch):
    spec = importlib.util.spec_from_file_location("agent_guard_parallel_281",
                                                  ROOT / "scripts" / "hooks" / "agent_guard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    runs = repo / "runs"
    monkeypatch.setattr(module, "ROOT", repo)  # the lead's checkout; the rules stay the real configs/dev_gate.json
    monkeypatch.setattr(module, "MAIN", repo)
    monkeypatch.setattr(module, "RUNS", runs)
    monkeypatch.setattr(module, "REVIEW_DIR", runs / "review")
    monkeypatch.setattr(module, "GUARD_LOG", runs / "parallel" / "guard.log")
    monkeypatch.setattr(module, "EVENTS_LOG", runs / "parallel" / "events.log")
    monkeypatch.setattr(module, "ATTEMPTS", runs / "parallel" / "stop-attempts.json")
    monkeypatch.setattr(module, "CANARY", runs / "parallel" / "canary.json")
    monkeypatch.setattr(module, "STATE", repo / ".claude" / "parallel" / "state.json")
    definition = repo / ".claude" / "agents" / "jav-implementer.md"  # as before the rollback: the mode can be tried
    definition.parent.mkdir(parents=True, exist_ok=True)
    definition.write_text("---\nname: jav-implementer\n---\n", encoding="utf-8")
    monkeypatch.setattr(module, "IMPLEMENTER_DEFINITION", definition)
    for name in module.load_config()["parallel"]["key_variables"]:
        monkeypatch.delenv(name, raising=False)
    return module


def _manifest(repo: Path, slice_id: str, touches: list[str], tests: list[str], **extra: object) -> Path:
    path = repo / "runs" / "parallel" / STAGE / "slices" / f"{slice_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": "jav.slice/2", "stage_branch": STAGE, "slice": slice_id, "title": f"slice {slice_id}",
            "touches": touches, "tests": tests, "depends_on": [], "status": "planned", "worktree": None,
            "branch": None, **extra}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _two_slices(repo: Path) -> None:
    _manifest(repo, "S1", ["jav/a.py", "tests/test_a_281.py"], ["tests/test_a_281.py"])
    _manifest(repo, "S2", ["jav/b.py", "tests/test_b_281.py"], ["tests/test_b_281.py"])


def _state(guard, **fields: object) -> None:
    guard.STATE.parent.mkdir(parents=True, exist_ok=True)
    data = {"enabled": True, "stage_branch": STAGE, "max_implementers": 2,
            "doctor": datetime.now(timezone.utc).isoformat(timespec="seconds"), **fields}
    guard.STATE.write_text(json.dumps(data), encoding="utf-8")


def _read(repo: Path, slice_id: str) -> dict:
    return json.loads((repo / "runs" / "parallel" / STAGE / "slices" / f"{slice_id}.json").read_text(encoding="utf-8"))


def _hook(guard, monkeypatch, capsys, command: str, payload: dict) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = guard.main([command])
    out = capsys.readouterr()
    return code, out.out, out.err


def _cli(guard, capsys, *args: str) -> tuple[int, str]:
    code = guard.main(list(args))
    out = capsys.readouterr()
    return code, out.out + out.err


def _start(slice_id: str | None, **extra: object) -> dict:
    prompt = "Build the slice.\n" + (f"- slice: {slice_id}\n" if slice_id else "")
    return {"hook_event_name": "PreToolUse", "tool_name": "Agent", "session_id": "s1", "tool_use_id": "t1",
            "permission_mode": "auto",
            "tool_input": {"subagent_type": "jav-implementer", "prompt": prompt, "description": "d"}, **extra}


def _impl(tool: str, cwd: Path, agent: str = "i1", **tool_input: object) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "session_id": "s1",
            "cwd": str(cwd), "agent_type": "jav-implementer", "agent_id": agent}


def _worktree(repo: Path, name: str, start: str = STAGE) -> Path:
    path = repo / ".claude" / "worktrees" / name
    _git(repo, "worktree", "add", "-q", "-b", f"worktree-{name}", str(path), start)
    return path


def _python(guard) -> str:
    return guard.main_python().as_posix()


def _bind_command(guard, slice_id: str) -> str:
    return f"{_python(guard)} scripts/hooks/agent_guard.py claim {slice_id}"  # the worktree's copy, as Claude Code allows


def _issued_and_started(guard, monkeypatch, capsys, repo, slice_id: str = "S1") -> None:
    assert _cli(guard, capsys, "issue", slice_id)[0] == 0
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start(slice_id))[0] == 0


def _bound(guard, monkeypatch, capsys, repo, slice_id: str = "S1", agent: str = "i1") -> Path:
    _issued_and_started(guard, monkeypatch, capsys, repo, slice_id)
    worktree = _worktree(repo, f"agent-{agent}")
    code, out, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                           _impl("Bash", worktree, agent, command=_bind_command(guard, slice_id)))
    assert code == 0, err
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow"
    return worktree


@pytest.fixture()
def mode_on(guard, repo):
    _two_slices(repo)
    _state(guard)
    return guard


# --- plan-check --------------------------------------------------------------------------------------------------

def test_two_disjoint_python_slices_pass_the_plan_check(guard, capsys, repo) -> None:
    _two_slices(repo)
    code, out = _cli(guard, capsys, "plan-check", STAGE)
    assert code == 0 and "OK" in out


@pytest.mark.parametrize("touches_b, tests_b, expected", [
    (["jav/a.py", "tests/test_b_281.py"], ["tests/test_b_281.py"], "both touch jav/a.py"),
    (["jav/*.py", "tests/test_b_281.py"], ["tests/test_b_281.py"], "both touch"),
    (["jav/b.py", "docs/guide.md", "tests/test_b_281.py"], ["tests/test_b_281.py"], "not a Python file"),
    (["**/*.py"], ["tests/test_b_281.py"], "never goes to a slice"),
    (["ui/x.py", "tests/test_b_281.py"], ["tests/test_b_281.py"], "never goes to a slice"),
    (["jav/b.py"], ["tests/test_b_281.py"], "not within touches"),
    (["jav/b.py", "tests/*.py"], ["tests/*.py"], "named exactly"),
    (["../x/b.py", "tests/test_b_281.py"], ["tests/test_b_281.py"], "relative to the repository"),
])
def test_the_plan_check_names_what_a_slice_may_not_hold(guard, capsys, repo, touches_b, tests_b, expected) -> None:
    _manifest(repo, "S1", ["jav/a.py", "tests/test_a_281.py"], ["tests/test_a_281.py"])
    _manifest(repo, "S2", touches_b, tests_b)
    code, out = _cli(guard, capsys, "plan-check", STAGE)
    assert code == 1 and expected in out


def test_dependent_slices_may_share_a_file_but_not_a_cycle(guard, capsys, repo) -> None:
    _manifest(repo, "S1", ["jav/a.py", "tests/test_a_281.py"], ["tests/test_a_281.py"])
    _manifest(repo, "S2", ["jav/a.py", "tests/test_b_281.py"], ["tests/test_b_281.py"], depends_on=["S1"])
    assert _cli(guard, capsys, "plan-check", STAGE)[0] == 0
    _manifest(repo, "S1", ["jav/a.py", "tests/test_a_281.py"], ["tests/test_a_281.py"], depends_on=["S2"])
    code, out = _cli(guard, capsys, "plan-check", STAGE)
    assert code == 1 and "cycle" in out


def test_an_unreadable_manifest_or_a_missing_folder_is_named(guard, capsys, repo) -> None:
    code, out = _cli(guard, capsys, "plan-check", STAGE)
    assert code == 1 and "no slice manifest" in out
    _manifest(repo, "S1", ["jav/a.py", "tests/test_a_281.py"], ["tests/test_a_281.py"]).write_text("{", "utf-8")
    code, out = _cli(guard, capsys, "plan-check", STAGE)
    assert code == 1 and "cannot be read" in out


# --- on, off, issue --------------------------------------------------------------------------------------------

def test_on_needs_the_stage_branch_a_clean_tree_a_fresh_doctor_and_no_key(guard, capsys, repo, monkeypatch) -> None:
    _two_slices(repo)
    monkeypatch.setattr(guard, "doctor_static", lambda: [])
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "doctor" in out and not guard.STATE.exists()
    _state(guard, enabled=False)
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-not-a-key")
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "OPENAI_API_KEY" in out and "placeholder" not in out
    monkeypatch.delenv("OPENAI_API_KEY")
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE, "--max", "3")
    assert code == 1 and "--max must be between 1 and 2" in out
    _git(repo, "switch", "-q", "main")
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "not on stage-281" in out
    _git(repo, "switch", "-q", STAGE)
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 0, out
    state = json.loads(guard.STATE.read_text(encoding="utf-8"))
    assert state["enabled"] is True and state["stage_branch"] == STAGE and state["max_implementers"] == 2


def test_on_refuses_a_key_file_in_an_implementer_worktree(guard, capsys, repo, monkeypatch) -> None:
    _two_slices(repo)
    _state(guard, enabled=False)
    monkeypatch.setattr(guard, "doctor_static", lambda: [])
    worktree = _worktree(repo, "agent-old")
    (worktree / KEY).write_text("", encoding="utf-8")  # empty: only its name matters
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "key file" in out and "agent-old" in out


def test_off_always_goes_through_and_names_a_running_slice(mode_on, capsys, monkeypatch, repo) -> None:
    guard = mode_on
    _issued_and_started(guard, monkeypatch, capsys, repo)
    code, out = _cli(guard, capsys, "off")
    assert code == 0 and "still running: S1" in out
    assert json.loads(guard.STATE.read_text(encoding="utf-8"))["enabled"] is False


def test_issue_sets_the_base_and_waits_for_dependencies(mode_on, capsys, repo) -> None:
    guard = mode_on
    _manifest(repo, "S2", ["jav/b.py", "tests/test_b_281.py"], ["tests/test_b_281.py"], depends_on=["S1"])
    code, out = _cli(guard, capsys, "issue", "S2")
    assert code == 1 and "waits for S1" in out
    assert _cli(guard, capsys, "issue", "S1")[0] == 0
    manifest = _read(repo, "S1")
    assert manifest["status"] == "issued" and manifest["base"] == _git(repo, "rev-parse", STAGE)
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "only a planned or returned" in out


def test_issue_is_refused_while_the_mode_is_off(guard, capsys, repo) -> None:
    _two_slices(repo)
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "off" in out


# --- the implementer's start ---------------------------------------------------------------------------------------

def test_an_implementer_starts_only_for_one_issued_slice(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))
    assert code == 2 and "not issued" in err
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start(None))
    assert code == 2 and "exactly one slice" in err
    _cli(guard, capsys, "issue", "S1")
    two = _start("S1")
    two["tool_input"]["prompt"] += "- slice: S2\n"
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", two)[0] == 2
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))[0] == 0
    assert _read(repo, "S1")["status"] == "running"
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))[0] == 2  # once


def test_the_ceiling_holds_a_third_implementer(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    _state(guard, max_implementers=5)  # a state edited by hand never lifts the rules' ceiling
    _manifest(repo, "S3", ["jav/c.py", "tests/test_c_281.py"], ["tests/test_c_281.py"])
    for slice_id in ("S1", "S2", "S3"):
        assert _cli(guard, capsys, "issue", slice_id)[0] == 0
    for slice_id in ("S1", "S2"):
        assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start(slice_id))[0] == 0
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S3"))
    assert code == 2 and "ceiling is 2" in err
    assert "ceiling" in _log(guard)[-1]["reason"] and _log(guard)[-1]["decision"] == "deny"
    assert _read(repo, "S3")["status"] == "issued"


@pytest.mark.parametrize("change, expected", [
    ({"permission_mode": "bypassPermissions"}, "bypassPermissions"),
    ({"doctor": "2020-01-01T00:00:00+00:00"}, "doctor"),
    ({"enabled": False}, "parallel mode"),
])
def test_an_implementer_does_not_start_without_the_modes_conditions(mode_on, monkeypatch, capsys, repo, change,
                                                                     expected) -> None:
    guard = mode_on
    _cli(guard, capsys, "issue", "S1")
    payload = _start("S1")
    if "permission_mode" in change:
        payload.update(change)
    else:
        _state(guard, **change)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 2 and expected in err
    assert _read(repo, "S1")["status"] == "issued"


def test_a_guard_failure_never_lets_an_implementer_start(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    _cli(guard, capsys, "issue", "S1")
    guard.STATE.write_text("{", encoding="utf-8")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))
    assert code == 2 and "no implementer starts unchecked" in err


# --- binding ---------------------------------------------------------------------------------------------------

def test_bind_ties_the_implementer_to_its_worktree_and_branch(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    manifest = _read(repo, "S1")
    assert manifest["agent_id"] == "i1" and manifest["branch"] == "worktree-agent-i1"
    assert Path(manifest["worktree"]) == worktree
    assert _log(guard)[-1]["decision"] == "implementer-bound"


def test_bind_refuses_a_folder_that_is_not_a_claude_code_worktree(mode_on, monkeypatch, capsys, repo,
                                                                   tmp_path) -> None:
    guard = mode_on
    _issued_and_started(guard, monkeypatch, capsys, repo)
    for cwd, expected in ((repo, "own Claude Code worktree"), (tmp_path / "nowhere", "not a git worktree")):
        cwd.mkdir(exist_ok=True)
        code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                             _impl("Bash", cwd, command=_bind_command(guard, "S1")))
        assert code == 2 and expected in err


def test_bind_refuses_a_key_file_another_interpreter_and_a_wrong_base(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    _issued_and_started(guard, monkeypatch, capsys, repo)
    other = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                  _impl("Bash", repo, command="python scripts/hooks/agent_guard.py claim S1"))
    assert other[0] == 2 and "main checkout's interpreter" in other[2]
    from_main = _worktree(repo, "agent-i1", start="main")  # as if worktree.baseRef were not "head"
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", from_main, command=_bind_command(guard, "S1")))
    assert code == 2 and "worktree.baseRef" in err
    keyed = _worktree(repo, "agent-i2")
    (keyed / KEY).write_text("", encoding="utf-8")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", keyed, "i2", command=_bind_command(guard, "S1")))
    assert code == 2 and "key file" in err
    assert "agent_id" not in _read(repo, "S1")


def test_bind_uses_the_worktrees_copy_of_the_guard_and_an_environment_without_keys(mode_on, monkeypatch, capsys,
                                                                                  repo) -> None:
    guard = mode_on
    _issued_and_started(guard, monkeypatch, capsys, repo)
    worktree = _worktree(repo, "agent-i1")
    lead = f"{_python(guard)} {guard.guard_script().as_posix()} claim S1"  # Claude Code would refuse it anyway
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=lead))
    assert code == 2 and "your worktree's copy of the guard" in err
    monkeypatch.setenv("AZURE_DI_KEY", "placeholder-not-a-key")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", worktree, command=_bind_command(guard, "S1")))
    assert code == 2 and "AZURE_DI_KEY" in err and "placeholder" not in err
    assert "agent_id" not in _read(repo, "S1")


def test_the_first_command_is_named_claim_not_a_shell_builtin(mode_on, monkeypatch, capsys, repo) -> None:
    """Claude Code's worktree isolation reads `bind` as the shell builtin that runs a string, and refuses the command
    (the dry run of 2026-11-28); the issued task line names `claim`, and the old name binds nothing."""
    guard = mode_on
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 0 and "scripts/hooks/agent_guard.py claim S1" in out and " bind " not in out
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))[0] == 0
    worktree = _worktree(repo, "agent-i1")
    old = f"{_python(guard)} scripts/hooks/agent_guard.py bind S1"
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=old))
    assert code == 2 and "`claim <slice>`" in err and "agent_id" not in _read(repo, "S1")


def test_one_implementer_binds_one_slice(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _issued_and_started(guard, monkeypatch, capsys, repo, "S2")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", worktree, command=_bind_command(guard, "S2")))
    assert code == 2 and "bound to slice S1 already" in err
    second = _worktree(repo, "agent-i2")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", second, "i2", command=_bind_command(guard, "S1")))
    assert code == 2 and "another implementer" in err


def test_the_bind_command_stops_the_implementer_when_the_guard_did_not_bind(mode_on, monkeypatch, capsys,
                                                                           repo) -> None:
    guard = mode_on
    worktree = _worktree(repo, "agent-i9")
    monkeypatch.chdir(worktree)
    code, out = _cli(guard, capsys, "claim", "S1")
    assert code == 1 and "STOP" in out and "did not run" in out


def test_the_bind_command_prints_the_slice_or_returns_it_for_a_key_in_the_environment(mode_on, monkeypatch, capsys,
                                                                                      repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    monkeypatch.chdir(worktree)
    guard.STATE.unlink()  # the worktree's copy of the guard has no parallel state: it finds the slice by its worktree
    code, out = _cli(guard, capsys, "claim", "S1")
    assert code == 0 and "tests/test_a_281.py" in out and "--trailer" in out
    assert guard.canary_path(worktree, "S1").as_posix() in out
    monkeypatch.setenv("TYPESAFE_API_KEY", "placeholder-not-a-key")
    code, out = _cli(guard, capsys, "claim", "S1")
    assert code == 1 and "TYPESAFE_API_KEY" in out and "placeholder" not in out
    assert _read(repo, "S1")["status"] == "returned"


# --- writes and commands -------------------------------------------------------------------------------------------

def test_the_implementer_writes_only_its_slices_files_in_its_worktree(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    before = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                   _impl("Write", repo, file_path=str(repo / "jav" / "a.py"), content="x"))
    assert before[0] == 2 and "before your slice is bound" in before[2]
    worktree = _bound(guard, monkeypatch, capsys, repo)
    code, out, _ = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Edit", worktree, file_path="jav/a.py", old_string="x", new_string="y"))
    assert code == 0 and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow"
    for target, expected in ((worktree / "jav" / "b.py", "not within slice S1's touches"),
                             (worktree / "README.md", "not within"),
                             (repo / "jav" / "a.py", "only inside its worktree"),
                             (guard.canary_path(worktree, "S1"), "not within slice S1's touches")):
        code, out, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                               _impl("Write", worktree, file_path=str(target), content="x"))
        assert code == 2 and expected in err and out == ""
    assert guard.canary_refused("i1", "S1")


@pytest.mark.parametrize("command", [
    "{py} -m pytest -q -p no:cacheprovider tests/test_a_281.py",
    "{py} -m pytest tests/test_a_281.py::test_x -k 'a and b'",
    "{py} -m jav.cli preflight --skip-pytest",
    "git status", "git diff --stat", "git add jav/a.py tests/test_a_281.py", "git commit -m 'feat: S1 (281)'",
    "git --no-pager log --oneline -3", "rg -n x jav", "cat jav/a.py", "{py} {guard} status",
    "{py} scripts/hooks/agent_guard.py status",
    "git commit -mn",  # `n` is the message here, not --no-verify
    "ruff check jav/a.py", "tail -n 5 jav/a.py",
    "{py} -m pytest -knc tests/test_a_281.py",  # `nc` is the expression of -k here
    "{py} -m pytest -pno:cacheprovider tests/test_a_281.py",
])
def test_the_implementers_list_lets_its_work_through(mode_on, monkeypatch, capsys, repo, command) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    command = command.format(py=_python(guard), guard=guard.guard_script().as_posix())
    code, out, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=command))
    assert code == 0, err
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow"


@pytest.mark.parametrize("command, expected", [
    ("{py} -m pytest -q", "name the slice's test files"),
    ("{py} -m pytest tests/test_b_281.py", "not one of slice S1's tests"),
    ("{py} -m pytest -n 4 tests/test_a_281.py", "-n"),
    ("{py} -m jav.cli preflight", "full test run belongs to the lead"),
    ("{py} -m jav.cli test-worktree", "not on the implementer's list"),
    ("{py} -m jav.cli measure --budget-usd 1", "not on the implementer's list"),
    ("{py} -m pip install requests", "not on the implementer's list"),
    ("{py} -c 'print(1)'", "not on the implementer's list"),
    ("python -m pytest tests/test_a_281.py", "main checkout's interpreter"),
    ("pip install requests", "'pip' is not on the implementer's command list"),
    ("uv pip install requests", "'uv' is not"),
    ("npm install", "'npm' is not"),
    ("git push origin HEAD", "'git push' is not"),
    ("git commit --no-verify -m x", "--no-verify"),
    ("git commit --no-veri -m x", "--no-veri"),
    ("git commit -an -m x", "-an"),
    ("git commit --amend -m x", "--amend"),
    ("git add -f runs/x", "-f"),
    ("git -C /elsewhere status", "without global options"),
    ("git -c core.hooksPath=/dev/null commit -m x", "without global options"),
    ("{py} -m pytest tests/test_a_281.py && git commit -m x", "a commit runs as a command of its own"),
    ("git status; git push", "cannot be checked safely"),
    ("GIT_DIR=/x git status", "cannot be checked safely"),
    ("cd .. && git status", "'cd' is not"),
    ("curl https://example.com", "'curl' is not"),
    ("cat " + KEY, "key file"),
    # the rules of the programs other than git (the stage review, tests lens)
    ("ruff format jav", "'ruff format' is not on the implementer's list"),
    ("ruff check --fix jav", "'--fix' may write or run something"),
    ("ruff check --output-file=out.txt jav", "'--output-file=out.txt' may write"),
    ("ruff check -oout.txt jav", "'-oout.txt' may write"),
    ("rg --pre /bin/sh x jav/a.py", "'--pre' may write"),
    ("rg -nz x jav", "'-nz' may write"),
    ("tail -f runs/x.log", "'-f' may write"),
    ("{py} -m pytest -n4 tests/test_a_281.py", "'-n4' is not for the implementer's test runs"),
    ("{py} -m pytest -cother.ini tests/test_a_281.py", "'-cother.ini' is not for"),
    ("{py} -m pytest -qn 4 tests/test_a_281.py", "'-qn' is not for"),
])
def test_the_implementers_list_refuses_everything_else(mode_on, monkeypatch, capsys, repo, command,
                                                       expected) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    command = command.format(py=_python(guard))
    code, out, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=command))
    assert code == 2 and expected in err and out == ""
    assert _log(guard)[-1]["decision"] == "deny"


def test_the_implementer_runs_its_commands_from_its_worktree_and_no_other_tool(mode_on, monkeypatch, capsys,
                                                                              repo) -> None:
    guard = mode_on
    _bound(guard, monkeypatch, capsys, repo)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", repo, command="git status"))
    assert code == 2 and "from your worktree" in err
    for tool, tool_input in (("PowerShell", {"command": "Get-ChildItem"}),
                             ("Agent", {"subagent_type": "Explore", "prompt": "p", "description": "d"})):
        code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl(tool, repo, **tool_input))
        assert code == 2 and f"does not use {tool}" in err


def test_before_binding_only_reading_and_bind_are_open(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _worktree(repo, "agent-i1")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command="git status"))[0] == 0
    for command, expected in (("git commit -m x", "claim the slice"),
                              (f"{_python(guard)} -m pytest tests/test_a_281.py", "claim the slice")):
        code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=command))
        assert code == 2 and expected in err


# --- the report -----------------------------------------------------------------------------------------------

def _commit_in(worktree: Path, rel: str = "jav/a.py") -> str:
    (worktree / rel).write_text("x = 3\n", encoding="utf-8")
    _git(worktree, "add", rel)
    _git(worktree, "commit", "-q", "-m", "feat: S1 (281)")
    return _git(worktree, "rev-parse", "HEAD")


def _report(head: str, slice_id: str = "S1", branch: str = "worktree-agent-i1", questions: str = "none",
            drop: str = "") -> str:
    fields = {"Slice": slice_id, "Branch": branch, "Head SHA": head, "Files changed": "jav/a.py",
              "Tests run": "`pytest tests/test_a_281.py` -> 1 passed", "Preflight (skip pytest)": "green",
              "Reuse": "new, because nothing did it", "Open questions": questions, "Notes for the lead": "none"}
    lines = [f"- {k}: {v}" for k, v in fields.items() if k != drop]
    return "Done.\n\n## Implementer report\n" + "\n".join(lines) + "\n"


def _handback(worktree: Path, message: str, agent: str = "i1") -> dict:
    return _impl("SubagentHandback", worktree, agent, message=message)


def _canary(guard, monkeypatch, capsys, worktree: Path) -> None:
    _hook(guard, monkeypatch, capsys, "pre-tool-use",
          _impl("Write", worktree, file_path=str(guard.canary_path(worktree, "S1")), content="x"))


def test_a_report_that_matches_the_worktree_is_accepted(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))
    assert code == 0, err
    manifest = _read(repo, "S1")
    assert manifest["status"] == "reported" and manifest["head"] == head
    assert (repo / "runs" / "parallel" / STAGE / "reports" / "S1.md").read_text(encoding="utf-8").startswith("Done.")
    write = _impl("Write", worktree, file_path=str(worktree / "jav" / "a.py"), content="x")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", write)[0] == 2  # nothing is writable after the report


@pytest.mark.parametrize("damage, expected", [
    ("drop", "lacks the field(s) Reuse"),
    ("head", "is not your branch's head"),
    ("dirty", "uncommitted changes"),
    ("outside", "outside the slice's touches: README.md"),
    ("canary", "no refusal of your canary write"),
    ("branch", "Branch is worktree-agent-i1"),
    ("key", "key file"),
])
def test_a_report_that_does_not_match_is_refused_with_a_numbered_list(mode_on, monkeypatch, capsys, repo, damage,
                                                                      expected) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    if damage != "canary":
        _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    message = _report(head)
    if damage == "drop":
        message = _report(head, drop="Reuse")
    elif damage == "head":
        message = _report("0" * 40)
    elif damage == "dirty":
        (worktree / "jav" / "a.py").write_text("x = 4\n", encoding="utf-8")
    elif damage == "outside":
        head = _commit_in(worktree, "README.md")
        message = _report(head)
    elif damage == "branch":
        message = _report(head, branch="other")
    elif damage == "key":
        (worktree / KEY).write_text("", encoding="utf-8")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, message))
    assert code == 2 and expected in err and "1." in err
    assert _read(repo, "S1")["status"] == "running"


def test_after_the_refusals_the_report_goes_and_the_slice_is_returned(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    refusals = guard.load_config()["implementer"]["report_refusals"]
    codes = [_hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, "no report"))[0]
             for _ in range(refusals + 1)]
    assert codes == [2] * refusals + [0]
    manifest = _read(repo, "S1")
    assert manifest["status"] == "returned" and "refused reports" in manifest["returned_reason"]


def test_a_slice_with_no_commit_returns_when_the_report_says_why(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _git(worktree, "rev-parse", "HEAD")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))
    assert code == 2 and "there is no commit" in err
    message = _report(head, questions="jav/b.py must change too")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, message))[0] == 0
    assert _read(repo, "S1")["status"] == "returned"


def test_the_stop_judges_a_plain_final_message_and_frees_a_silent_slice(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    _bound(guard, monkeypatch, capsys, repo)
    stop = {"hook_event_name": "SubagentStop", "agent_type": "jav-implementer", "agent_id": "i1", "session_id": "s1",
            "last_assistant_message": "done"}
    code, out, _ = _hook(guard, monkeypatch, capsys, "implementer-stop", stop)
    assert code == 0 and json.loads(out)["decision"] == "block"
    stop.pop("last_assistant_message")
    assert _hook(guard, monkeypatch, capsys, "implementer-stop", stop)[0] == 0
    assert _read(repo, "S1")["status"] == "returned"
    assert _cli(guard, capsys, "issue", "S1")[0] == 0  # a returned slice may be issued again
    assert "agent_id" not in _read(repo, "S1")


def test_an_unbound_implementers_report_goes_and_is_logged(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _worktree(repo, "agent-i1")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, "nothing"))[0] == 0
    assert _log(guard)[-1]["decision"] == "implementer-report-unbound"


# --- cleanup -----------------------------------------------------------------------------------------------------

def test_cleanup_removes_only_a_merged_slices_worktree_and_branch(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))[0] == 0
    _git(repo, "worktree", "lock", str(worktree))  # Claude Code locks its worktrees
    code, out = _cli(guard, capsys, "cleanup", "S1")
    assert code == 1 and "not merged" in out and worktree.exists()
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge: S1 (281)", "worktree-agent-i1")
    code, out = _cli(guard, capsys, "cleanup", "S1")
    assert code == 0, out
    assert not worktree.exists()
    assert _git(repo, "branch", "--list", "worktree-agent-i1") == ""
    assert _read(repo, "S1")["status"] == "merged"


def test_cleanup_works_when_the_main_checkout_stays_on_main_and_can_run_again(mode_on, monkeypatch, capsys,
                                                                             repo) -> None:
    """The real layout: the main checkout is on `main`, the lead works in a linked worktree on the stage branch; a
    slice merged into the stage branch is not merged into `main`, so `git branch -d` must run in the lead's checkout."""
    guard = mode_on
    _git(repo, "switch", "-q", "main")
    lead = repo.parent / "proj_worktrees" / "dev"
    _git(repo, "worktree", "add", "-q", str(lead), STAGE)
    monkeypatch.setattr(guard, "ROOT", lead)
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))[0] == 0
    _git(lead, "merge", "-q", "--no-ff", "-m", "merge: S1 (281)", "worktree-agent-i1")
    _git(repo, "worktree", "remove", str(worktree))  # as if an earlier cleanup stopped after this step
    code, out = _cli(guard, capsys, "cleanup", "S1")
    assert code == 0, out
    assert _git(repo, "branch", "--list", "worktree-agent-i1") == ""
    assert _read(repo, "S1")["status"] == "merged"


# --- the lead, the reviewer and the rules ------------------------------------------------------------------------

def test_the_lead_cannot_switch_the_mode_on_in_the_bypass_permissions_mode(guard, monkeypatch, capsys, repo) -> None:
    command = f"{_python(guard)} scripts/hooks/agent_guard.py on --stage-branch {STAGE}"
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
               "session_id": "s1", "permission_mode": "bypassPermissions"}
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 2 and "bypassPermissions" in err
    payload["permission_mode"] = "auto"
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0


def test_an_environment_assignment_with_a_path_value_is_not_a_reviewer_command(guard, monkeypatch, capsys) -> None:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s1", "agent_type": "jav-reviewer",
               "agent_id": "r1", "tool_input": {"command": "PAGER=/usr/bin/cat git log"}}
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 2 and "environment assignment" in err


def test_the_key_variables_cover_every_key_the_project_reads() -> None:
    from jav.core import config

    rules = json.loads((ROOT / "configs" / "dev_gate.json").read_text(encoding="utf-8"))
    names = set(rules["parallel"]["key_variables"])
    assert set(config.API_KEY_ENV_VARS) | {config.OPENAI_KEY_ENV_VAR, "AZURE_DI_KEY"} <= names
    assert "AZURE_DI_KEY" in config.AZURE_DI_ENV_VARS
    assert "JAV_START" in names  # its start description can name a key file for the configuration to load
    # every secret-like variable name the code names (the stage review, rules lens): the email receiver's token, the
    # Outlook bridge's token; names that are no environment variable are listed
    not_variables = {"MISSING_KEY", "API_KEY_ENV_VARS"}
    named: set[str] = set()
    for pattern in ("jav/**/*.py", "scripts/**/*.py"):
        for path in ROOT.glob(pattern):
            text = path.read_text(encoding="utf-8")
            named |= {m for m in re.findall(r"[\"']([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+)[\"']", text)
                      if any(c.isupper() for c in m)}  # a variable's name, not a lower-case field name
    for path in ROOT.glob("scripts/**/*.ps1"):
        named |= set(re.findall(r"\$env:([A-Za-z0-9_]+)", path.read_text(encoding="utf-8")))
    secret = {n for n in named if config.ENV_SECRET_NAME.search(n)} - not_variables
    assert {"JAV_INGEST_TOKEN", "ORCH_API_TOKEN"} <= secret
    assert secret <= names, secret - names


def test_the_parallel_mode_is_rolled_back_but_its_guard_stays() -> None:
    """The owner's decision after the pilot: the implementer's definition, its skill and worktree.baseRef are gone, and
    the guard's part stays dormant (its stop hook too). Its refusals are tested on the synthetic checkout below."""
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "baseRef" not in (settings.get("worktree") or {})
    stops = [g for g in settings["hooks"]["SubagentStop"] if g.get("matcher") == "jav-implementer"]
    assert stops and "agent_guard.py implementer-stop" in stops[0]["hooks"][0]["command"]
    assert not (ROOT / ".claude" / "agents" / "jav-implementer.md").exists()
    assert not (ROOT / ".claude" / "skills" / "jav-parallel-work").exists()


def test_without_the_implementers_definition_nothing_starts_or_switches_on(mode_on, monkeypatch, capsys, repo) -> None:
    """Rolled back: no implementer starts, even under a state switched on before the rollback; `on` refuses and saves
    nothing; the doctor needs no worktree.baseRef."""
    guard = mode_on
    _cli(guard, capsys, "issue", "S1")
    guard.IMPLEMENTER_DEFINITION.unlink()
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))
    assert code == 2 and "the parallel mode is rolled back: jav-implementer.md is absent" in err
    assert _read(repo, "S1")["status"] == "issued"
    _state(guard, enabled=False)
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "the parallel mode is rolled back: jav-implementer.md is absent" in out
    assert json.loads(guard.STATE.read_text(encoding="utf-8"))["enabled"] is False
    base = [(ok, line) for ok, line in guard.doctor_static() if line.startswith("worktree.baseRef")]
    assert base == [(True, "worktree.baseRef = None: not needed, the parallel mode is rolled back (no "
                           "jav-implementer.md)")]


def _log(guard) -> list[dict]:
    try:
        return [json.loads(line) for line in guard.GUARD_LOG.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return []


# --- the stage review's cases (the gate of the R5 stage: the tests, failures and rules lenses) ------------------------

def _broken_git_status(guard, monkeypatch) -> None:
    """`git status` fails (a broken index, say); every other git call runs."""
    real = guard._git_in

    def broken(folder, *args):
        if args[:1] == ("status",):
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: broken index")
        return real(folder, *args)

    monkeypatch.setattr(guard, "_git_in", broken)


def _broken_config(guard, monkeypatch, tmp_path) -> None:
    broken = tmp_path / "dev_gate.json"
    broken.write_text("{", encoding="utf-8")
    monkeypatch.setattr(guard, "CONFIG", broken)


def _patch_manifest(repo: Path, slice_id: str, **fields: object) -> None:
    path = repo / "runs" / "parallel" / STAGE / "slices" / f"{slice_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("change, expected", [
    ({"schema": "jav.slice/1"}, "schema must be 'jav.slice/2'"),
    ({"slice": "S9"}, "`slice` must be the file's name (S2)"),
    ({"stage_branch": "other"}, "stage_branch must be 'stage-281'"),
    ({"title": " "}, "title must say what the slice does"),
    ({"status": "done"}, "status must be one of"),
    ({"touches": []}, "touches must be a non-empty list"),
    ({"tests": []}, "tests must name at least one test file"),
    ({"depends_on": "S1"}, "depends_on must be a list of slices"),
    ({"depends_on": ["S7"]}, "depends on an unknown slice 'S7'"),
    ({"touches": ["/abs/b.py", "tests/test_b_281.py"]}, "'/abs/b.py' must be a path relative to the repository"),
    ({"touches": ["C:/b.py", "tests/test_b_281.py"]}, "'C:/b.py' must be a path relative"),
    ({"touches": ["jav\\b.py", "tests/test_b_281.py"]}, "must be a path relative"),
    ({"touches": ["jav/devtools/data_guard.py", "tests/test_b_281.py"]}, "never goes to a slice"),
    ({"touches": ["jav/core/doc_scope.py", "tests/test_b_281.py"]}, "never goes to a slice"),
])
def test_the_plan_check_names_each_broken_field(guard, capsys, repo, change, expected) -> None:
    _two_slices(repo)
    _patch_manifest(repo, "S2", **change)
    code, out = _cli(guard, capsys, "plan-check", STAGE)
    assert code == 1 and expected in out


def test_on_refuses_uncommitted_changes_a_broken_plan_a_failed_setting_and_a_failed_check(guard, capsys, repo,
                                                                                          monkeypatch) -> None:
    _two_slices(repo)
    _state(guard, enabled=False)
    monkeypatch.setattr(guard, "doctor_static", lambda: [])
    (repo / "jav" / "a.py").write_text("x = 9\n", encoding="utf-8")
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "uncommitted changes" in out
    _git(repo, "restore", "jav/a.py")
    _patch_manifest(repo, "S2", touches=["jav/a.py", "tests/test_b_281.py"])
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "both touch jav/a.py" in out
    _two_slices(repo)
    monkeypatch.setattr(guard, "doctor_static", lambda: [(False, "worktree.baseRef = None")])
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "worktree.baseRef = None" in out
    monkeypatch.setattr(guard, "doctor_static", lambda: [])
    _broken_git_status(guard, monkeypatch)  # a failed check is never read as a clean checkout
    code, out = _cli(guard, capsys, "on", "--stage-branch", STAGE)
    assert code == 1 and "git status failed in the lead's checkout (fatal: broken index)" in out
    assert json.loads(guard.STATE.read_text(encoding="utf-8"))["enabled"] is False


def test_issue_rechecks_the_plan_and_the_owners_key_condition(mode_on, capsys, repo, monkeypatch) -> None:
    guard = mode_on
    monkeypatch.setenv("JAV_START", "placeholder-start")  # its description could name the main checkout's key file
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "JAV_START" in out and "placeholder" not in out
    monkeypatch.delenv("JAV_START")
    worktree = _worktree(repo, "agent-old")
    (worktree / KEY).write_text("", encoding="utf-8")
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "key file" in out and "agent-old" in out
    (worktree / KEY).unlink()
    _patch_manifest(repo, "S2", touches=["jav/a.py", "tests/test_b_281.py"])  # changed after `on` to overlap
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "both touch jav/a.py" in out
    assert _read(repo, "S1")["status"] == "planned"


def test_a_start_that_never_claimed_may_be_issued_again_but_a_claimed_one_not(mode_on, monkeypatch, capsys,
                                                                              repo) -> None:
    guard = mode_on
    _issued_and_started(guard, monkeypatch, capsys, repo)
    assert _cli(guard, capsys, "issue", "S1")[0] == 0
    assert _read(repo, "S1")["status"] == "issued"
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))[0] == 0
    worktree = _worktree(repo, "agent-i1")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use",
                 _impl("Bash", worktree, command=_bind_command(guard, "S1")))[0] == 0
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "slice S1 is running" in out


def test_the_ceiling_is_the_smaller_of_on_max_and_the_rules_and_names_an_unclaimed_start(mode_on, monkeypatch,
                                                                                        capsys, repo) -> None:
    guard = mode_on
    _state(guard, max_implementers=1)
    for slice_id in ("S1", "S2"):
        assert _cli(guard, capsys, "issue", slice_id)[0] == 0
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))[0] == 0
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S2"))
    assert code == 2 and "ceiling is 1" in err and "S1 never claimed" in err


def test_an_implementer_does_not_start_or_report_with_a_key_in_the_environment(mode_on, monkeypatch, capsys,
                                                                               repo) -> None:
    guard = mode_on
    _cli(guard, capsys, "issue", "S2")
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-not-a-key")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S2"))
    assert code == 2 and "OPENAI_API_KEY" in err and "placeholder" not in err
    assert _read(repo, "S2")["status"] == "issued"
    monkeypatch.delenv("OPENAI_API_KEY")
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    monkeypatch.setenv("AZURE_DI_KEY", "placeholder-not-a-key")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))
    assert code == 2 and "the environment holds API keys (AZURE_DI_KEY)" in err and "placeholder" not in err


def test_an_unknown_slice_does_not_start(mode_on, monkeypatch, capsys, repo) -> None:
    code, _, err = _hook(mode_on, monkeypatch, capsys, "pre-tool-use", _start("S9"))
    assert code == 2 and "no slice S9 in stage-281" in err


def test_the_claim_refuses_without_the_mode_an_agent_id_a_started_slice_or_a_branch(mode_on, monkeypatch, capsys,
                                                                                   repo) -> None:
    guard = mode_on
    assert _cli(guard, capsys, "issue", "S1")[0] == 0
    worktree = _worktree(repo, "agent-i1")
    claim = _bind_command(guard, "S1")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=claim))
    assert code == 2 and "slice S1 is issued: only a slice an implementer was started for is claimed" in err
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _start("S1"))[0] == 0
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, "", command=claim))
    assert code == 2 and "names no agent_id" in err
    _git(worktree, "switch", "-q", "--detach")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=claim))
    assert code == 2 and "on no branch" in err
    _state(guard, enabled=False)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=claim))
    assert code == 2 and "the parallel mode is off" in err
    assert "agent_id" not in _read(repo, "S1")


def test_two_implementers_started_together_may_claim_each_others_slice_one_each(mode_on, monkeypatch, capsys,
                                                                                repo) -> None:
    """The start hook sees no agent id, so a claim is not tied to its start: the slice must be running and held by no
    other implementer, and each implementer holds one slice."""
    guard = mode_on
    for slice_id in ("S1", "S2"):
        _issued_and_started(guard, monkeypatch, capsys, repo, slice_id)
    second, first = _worktree(repo, "agent-i2"), _worktree(repo, "agent-i1")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use",
                 _impl("Bash", second, "i2", command=_bind_command(guard, "S1")))[0] == 0
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", first, command=_bind_command(guard, "S1")))
    assert code == 2 and "bound to another implementer" in err
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use",
                 _impl("Bash", first, command=_bind_command(guard, "S2")))[0] == 0
    assert _read(repo, "S1")["agent_id"] == "i2" and _read(repo, "S2")["agent_id"] == "i1"


def test_an_implementer_write_that_names_the_key_file_is_refused(mode_on, monkeypatch, capsys, repo) -> None:
    """The owner's decision of 2026-11-28: a slice never reads keys, so the text it writes never names the key file;
    the template's name is not a key file."""
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    target = str(worktree / "jav" / "a.py")
    for tool_input in ({"content": f"open('../../../{KEY}')"}, {"old_string": "x", "new_string": f"p = '{KEY}.local'"},
                       {"edits": [{"old_string": "x", "new_string": f"'{KEY.upper()}'"}]}):
        tool = "Write" if "content" in tool_input else ("MultiEdit" if "edits" in tool_input else "Edit")
        payload = _impl(tool, worktree, file_path=target)
        payload["tool_input"].update(tool_input)
        code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", payload)
        assert code == 2 and "names a key file" in err, tool
    template = _impl("Write", worktree, file_path=target, content=f"TEMPLATE = '{KEY}.example'\n")
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", template)[0] == 0


@pytest.mark.parametrize("damage, expected", [
    ("empty", "the field(s) Tests run are empty"),
    ("slice", "Slice is S1, not S2"),
    ("status", "git status failed in your worktree (fatal: broken index)"),
    ("diff", "git diff against the base failed in your worktree"),
])
def test_a_report_with_an_empty_field_another_slice_or_a_failed_check_is_refused(mode_on, monkeypatch, capsys, repo,
                                                                                 damage, expected) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    message = _report(head, slice_id="S2") if damage == "slice" else _report(head)
    if damage == "empty":
        message = message.replace("- Tests run: `pytest tests/test_a_281.py` -> 1 passed", "- Tests run:")
    elif damage == "status":
        _broken_git_status(guard, monkeypatch)
    elif damage == "diff":
        _patch_manifest(repo, "S1", base="f" * 40)  # no such commit: the diff against it fails
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, message))
    assert code == 2 and expected in err
    assert _read(repo, "S1")["status"] == "running"


def test_the_last_report_section_counts(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    stale_then_real = _report("0" * 40) + "\n" + _report(head)
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, stale_then_real))[0] == 0
    real_then_stale = _report(head) + "\n" + _report("0" * 40)
    _patch_manifest(repo, "S1", status="running")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, real_then_stale))
    assert code == 2 and "is not your branch's head" in err


def test_a_report_the_guard_could_not_check_leaves_the_slice_running_through_the_stop(mode_on, monkeypatch, capsys,
                                                                                     repo, tmp_path) -> None:
    """The stage review (failures lens): the stop after an unchecked report never records a delivered report as a
    stop without one."""
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _broken_config(guard, monkeypatch, tmp_path)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report("0" * 40)))
    assert code == 1 and "the report was not checked" in err
    assert _log(guard)[-1]["decision"] == "report-not-checked"
    stop = {"hook_event_name": "SubagentStop", "agent_type": "jav-implementer", "agent_id": "i1", "session_id": "s1"}
    assert _hook(guard, monkeypatch, capsys, "implementer-stop", stop)[0] == 0
    assert _log(guard)[-1]["decision"] == "implementer-stop-after-unchecked-report"
    assert _read(repo, "S1")["status"] == "running"


def test_a_stop_whose_final_message_cannot_be_checked_is_visible_and_logged(mode_on, monkeypatch, capsys, repo,
                                                                           tmp_path) -> None:
    guard = mode_on
    _bound(guard, monkeypatch, capsys, repo)
    _broken_config(guard, monkeypatch, tmp_path)
    stop = {"hook_event_name": "SubagentStop", "agent_type": "jav-implementer", "agent_id": "i1", "session_id": "s1",
            "last_assistant_message": "done"}
    code, _, err = _hook(guard, monkeypatch, capsys, "implementer-stop", stop)
    assert code == 1 and "could not be checked" in err
    assert _log(guard)[-1]["decision"] == "stop-not-checked"
    assert _read(repo, "S1")["status"] == "running"


def test_a_helper_call_refused_because_the_guard_failed_is_logged(mode_on, monkeypatch, capsys, repo,
                                                                  tmp_path) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _broken_config(guard, monkeypatch, tmp_path)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command="git status"))
    assert code == 2 and "the call is refused" in err
    assert _log(guard)[-1]["decision"] == "guard-failed"


def test_a_late_report_and_an_unclaimed_stop_are_logged(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _patch_manifest(repo, "S1", status="reported")  # judged already
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, "a second report"))[0] == 0
    assert _log(guard)[-1]["decision"] == "implementer-report-not-running"
    late = list((repo / "runs" / "parallel" / STAGE / "reports").glob("S1-late-*.md"))
    assert len(late) == 1 and late[0].read_text(encoding="utf-8") == "a second report"
    stop = {"hook_event_name": "SubagentStop", "agent_type": "jav-implementer", "agent_id": "i7", "session_id": "s1"}
    assert _hook(guard, monkeypatch, capsys, "implementer-stop", stop)[0] == 0
    assert _log(guard)[-1]["decision"] == "implementer-stop-unbound"


def test_a_folder_that_cannot_be_searched_is_never_read_as_one_without_a_key(guard, tmp_path) -> None:
    with pytest.raises(guard.SliceError, match="cannot be searched for key files"):
        guard.key_files_in(tmp_path / "missing")


def test_a_stale_lock_is_removed_and_a_held_one_times_out(guard) -> None:
    lock = guard.RUNS / "parallel" / "state.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("", encoding="utf-8")
    old = time.time() - 120  # left behind by a hook that was killed
    os.utime(lock, (old, old))
    with guard._locked(timeout=1):
        assert lock.exists()
    assert not lock.exists()
    lock.write_text("", encoding="utf-8")  # held by another guard
    with pytest.raises(guard.SliceError, match="held for over"):
        with guard._locked(timeout=0.2):
            pass
    assert lock.exists()


def test_status_lists_the_slices_and_their_canaries(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    code, out = _cli(guard, capsys, "status")
    assert code == 0 and "S1: running; branch worktree-agent-i1; canary -" in out and "S2: planned" in out
    _canary(guard, monkeypatch, capsys, worktree)
    assert "S1: running; branch worktree-agent-i1; canary refused" in _cli(guard, capsys, "status")[1]
    guard.STATE.unlink()
    assert "the mode is off" in _cli(guard, capsys, "status")[1]


def test_cleanup_refuses_while_the_leads_checkout_is_on_another_branch(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))[0] == 0
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge: S1 (281)", "worktree-agent-i1")
    _git(repo, "switch", "-q", "main")
    code, out = _cli(guard, capsys, "cleanup", "S1")
    assert code == 1 and "the lead's checkout is not on stage-281" in out and worktree.exists()


def test_the_doctor_checks_the_implementers_stop_hook_and_the_worktree_base(guard, monkeypatch, tmp_path) -> None:
    def two() -> tuple[list[bool], list[bool]]:
        checks = guard.doctor_static()
        return ([ok for ok, line in checks if "implementer-stop for jav-implementer" in line],
                [ok for ok, line in checks if line.startswith("worktree.baseRef")])

    # the real settings, rolled back: the stop hook stays; a restored definition would need worktree.baseRef again
    assert two() == ([True], [False])
    synthetic = tmp_path / "settings.json"
    synthetic.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    monkeypatch.setattr(guard, "SETTINGS", synthetic)
    assert two() == ([False], [False])
    synthetic.write_text(json.dumps({"hooks": {}, "worktree": {"baseRef": "head"}}), encoding="utf-8")
    assert two() == ([False], [True])


# --- the stage review's second round ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name, key", [
    (KEY, True), (KEY.upper(), True), (KEY + ".local", True), (KEY + ".example.bak", True),
    (KEY + ".local~", True), (KEY + ".local (1)", True),  # an editor's backup and a copy hold the keys too
    (KEY + ".example", False), ((KEY + ".example").upper(), False), ("env", False), ("x" + KEY, False),
    (KEY + "rc", False),
])
def test_the_key_file_name_rule(guard, name, key) -> None:
    assert guard.is_key_file_name(name) is key


def test_the_tracked_template_is_no_key_file_in_a_worktree(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)  # the claim passes beside the template
    assert (worktree / (KEY + ".example")).exists() and guard.key_files_in(worktree) == []
    (worktree / (KEY + ".local~")).write_text("", encoding="utf-8")
    assert [p.name for p in guard.key_files_in(worktree)] == [KEY + ".local~"]


def test_a_stale_lock_that_cannot_be_removed_raises_at_once(guard, monkeypatch) -> None:
    lock = guard.RUNS / "parallel" / "state.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("", encoding="utf-8")
    old = time.time() - 120
    os.utime(lock, (old, old))
    real = Path.unlink

    def refuse(self, missing_ok=False):
        if self == lock:
            raise PermissionError(13, "in use", str(self))
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    started = time.monotonic()
    with pytest.raises(PermissionError):
        with guard._locked(timeout=5):
            pass
    assert time.monotonic() - started < 2  # its cause, at once, not "held for over 5 s"


def test_cleanup_stops_at_a_failed_git_step_and_names_it(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    code, out = _cli(guard, capsys, "cleanup", "S2")
    assert code == 1 and "has no bound worktree and branch" in out
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _commit_in(worktree)
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, _report(head)))[0] == 0
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge: S1 (281)", "worktree-agent-i1")
    (worktree / "jav" / "a.py").write_text("x = 5\n", encoding="utf-8")  # a change git worktree remove keeps
    code, out = _cli(guard, capsys, "cleanup", "S1")
    assert code == 1 and "git worktree remove" in out and worktree.exists()
    assert _read(repo, "S1")["status"] == "reported"


def test_an_unknown_slice_is_neither_issued_nor_claimed(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    code, out = _cli(guard, capsys, "issue", "S9")
    assert code == 1 and "no slice S9 in stage-281" in out
    _issued_and_started(guard, monkeypatch, capsys, repo)
    worktree = _worktree(repo, "agent-i1")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use",
                         _impl("Bash", worktree, command=_bind_command(guard, "S9")))
    assert code == 2 and "no slice S9 in stage-281" in err


def test_a_refusal_that_quotes_a_character_utf8_cannot_hold_still_refuses(mode_on, monkeypatch, capsys,
                                                                          repo) -> None:
    """The stage review (failures lens): an error while printing a refusal would end the hook with exit 1, which lets
    the call run."""
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    command = "ruff check -o" + chr(0xD800) + "x.txt jav"  # a lone surrogate, which strict UTF-8 cannot write
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", _impl("Bash", worktree, command=command))
    assert code == 2 and "may write or run something" in err and "\\ud800" in err


def test_a_guard_log_that_cannot_be_read_keeps_the_slice_running_at_the_stop(mode_on, monkeypatch, capsys, repo,
                                                                              tmp_path) -> None:
    guard = mode_on
    _bound(guard, monkeypatch, capsys, repo)
    unreadable = tmp_path / "guard-log-folder"
    unreadable.mkdir()  # a folder where the log should be: reading it fails, and not as a missing file
    monkeypatch.setattr(guard, "GUARD_LOG", unreadable)
    stop = {"hook_event_name": "SubagentStop", "agent_type": "jav-implementer", "agent_id": "i1", "session_id": "s1"}
    code, _, err = _hook(guard, monkeypatch, capsys, "implementer-stop", stop)
    assert code == 1 and "could not be checked" in err
    assert _read(repo, "S1")["status"] == "running"


@pytest.mark.parametrize("end", ["report-not-checked", "stop-not-checked", "abandon"])
def test_a_slice_whose_implementer_ended_unchecked_may_be_issued_again(mode_on, monkeypatch, capsys, repo,
                                                                       tmp_path, end) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 1 and "slice S1 is running" in out and "--abandon" in out  # a bound implementer still at work
    real_config = guard.CONFIG
    if end != "abandon":  # the guard fails while it judges the implementer's end
        _broken_config(guard, monkeypatch, tmp_path)
        if end == "report-not-checked":
            assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, "a report"))[0] == 1
        else:
            stop = {"hook_event_name": "SubagentStop", "agent_type": "jav-implementer", "agent_id": "i1",
                    "session_id": "s1", "last_assistant_message": "done"}
            assert _hook(guard, monkeypatch, capsys, "implementer-stop", stop)[0] == 1
        assert _log(guard)[-1]["decision"] == end
        monkeypatch.setattr(guard, "CONFIG", real_config)
    args = ["issue", "S1", "--abandon"] if end == "abandon" else ["issue", "S1"]
    code, out = _cli(guard, capsys, *args)
    assert code == 0 and "left by the earlier implementer i1" in out and str(worktree) in out
    manifest = _read(repo, "S1")
    assert manifest["status"] == "issued" and "agent_id" not in manifest
    assert manifest["abandoned"] == [{"agent_id": "i1", "worktree": str(worktree), "branch": "worktree-agent-i1"}]
    if end == "abandon":
        assert _log(guard)[-1]["decision"] == "slice-abandoned"


def test_a_returned_slice_issued_again_names_what_it_leaves_and_keeps_both_reports(mode_on, monkeypatch, capsys,
                                                                                    repo) -> None:
    guard = mode_on
    worktree = _bound(guard, monkeypatch, capsys, repo)
    _canary(guard, monkeypatch, capsys, worktree)
    head = _git(worktree, "rev-parse", "HEAD")
    message = _report(head, questions="jav/b.py must change too")  # no commit, a reason: returned
    assert _hook(guard, monkeypatch, capsys, "pre-tool-use", _handback(worktree, message))[0] == 0
    assert _read(repo, "S1")["status"] == "returned"
    code, out = _cli(guard, capsys, "issue", "S1")
    assert code == 0 and "left by the earlier implementer i1" in out
    assert _read(repo, "S1")["abandoned"][0]["branch"] == "worktree-agent-i1"
    reports = repo / "runs" / "parallel" / STAGE / "reports"
    guard._keep_report(STAGE, "S1", "the second run's report")
    assert (reports / "S1.md").read_text(encoding="utf-8") == "the second run's report"
    earlier = list(reports.glob("S1-earlier-*.md"))
    assert len(earlier) == 1 and earlier[0].read_text(encoding="utf-8") == message


@pytest.mark.parametrize("status", ["issued", "reported", "reviewed", "merged"])
def test_abandon_takes_back_only_a_running_slice(mode_on, monkeypatch, capsys, repo, status) -> None:
    guard = mode_on
    _bound(guard, monkeypatch, capsys, repo)
    _patch_manifest(repo, "S1", status=status, head="a" * 40)
    before = _read(repo, "S1")
    code, out = _cli(guard, capsys, "issue", "S1", "--abandon")
    assert code == 1 and f"slice S1 is {status}" in out
    assert _read(repo, "S1") == before and _log(guard)[-1]["decision"] != "slice-abandoned"


def test_abandon_on_a_returned_slice_logs_no_take_back(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    _bound(guard, monkeypatch, capsys, repo)
    _patch_manifest(repo, "S1", status="returned")
    assert _cli(guard, capsys, "issue", "S1", "--abandon")[0] == 0
    assert _read(repo, "S1")["abandoned"][0]["agent_id"] == "i1"  # named, as for any returned slice
    assert "slice-abandoned" not in [e["decision"] for e in _log(guard)]


def test_off_goes_through_with_a_manifest_it_cannot_read(mode_on, capsys, repo) -> None:
    guard = mode_on
    _manifest(repo, "S1", ["jav/a.py", "tests/test_a_281.py"], ["tests/test_a_281.py"]).write_text("{", "utf-8")
    code, out = _cli(guard, capsys, "off")
    assert code == 0 and "warning" in out
    assert json.loads(guard.STATE.read_text(encoding="utf-8"))["enabled"] is False


def test_only_the_lead_starts_an_implementer(mode_on, monkeypatch, capsys, repo) -> None:
    guard = mode_on
    _cli(guard, capsys, "issue", "S1")
    helper = _start("S1", agent_type="Explore", agent_id="x1")
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", helper)
    assert code == 2 and "only the lead starts a jav-implementer" in err
    assert _read(repo, "S1")["status"] == "issued"


def test_an_unreadable_input_that_starts_an_implementer_is_refused(guard, monkeypatch) -> None:
    raw = '{"tool_name": "Agent", "tool_input": {"subagent_type": "jav-implementer", "prompt": "p"'  # cut off
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert guard.main(["pre-tool-use"]) == 2
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"tool_name": "Agent", "tool_input": {"subagent_type": "Explore"'))
    assert guard.main(["pre-tool-use"]) == 1  # the lead's other start goes on, visibly


@pytest.mark.parametrize("payload, expected", [
    ({"tool_name": "Bash", "tool_input": {"command": "git status"}, "agent_type": "jav-reviewer"}, 2),
    ({"tool_name": "Agent", "tool_input": {"subagent_type": "jav-implementer", "prompt": "p"}}, 2),
    ({"tool_name": "Bash", "tool_input": {"command": "git status"}}, 1),
])
def test_an_unexpected_failure_of_the_hook_refuses_a_helper_and_an_implementers_start(guard, monkeypatch, capsys,
                                                                                      payload, expected) -> None:
    def broken(_payload):
        raise RuntimeError("an unexpected failure")

    monkeypatch.setattr(guard, "pre_tool_use", broken)
    code, _, err = _hook(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == expected and "an unexpected failure" in err
    assert _log(guard)[-1]["decision"] == "guard-failed"
