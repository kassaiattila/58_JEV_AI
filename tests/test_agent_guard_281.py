"""281 (plan R, R1): the role guard of the Claude Code session (`scripts/hooks/agent_guard.py`).

The guard is run by Claude Code's hooks with the hook's JSON input. These tests feed it synthetic inputs: a tool call
of the lead (no `agent_type`), of the read-only reviewer, of an implementer and of any other helper agent; and the
reviewer's final message, whose verdict block the guard records under `runs/review/`. A synthetic git repository
stands in for the main checkout. No real repository data is read or written.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDBACK_TOOL = "SubagentHandback"
AT = "@"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


@pytest.fixture()
def repo(tmp_path) -> Path:
    main = tmp_path / "proj"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.email", "t" + AT + "example.com")
    _git(main, "config", "user.name", "Test")
    (main / "a.py").write_text("a = 1\n", encoding="utf-8")
    _git(main, "add", "a.py")
    _git(main, "commit", "-q", "-m", "init")
    _git(main, "switch", "-q", "-c", "stage-1")
    (main / "a.py").write_text("a = 2\n", encoding="utf-8")
    _git(main, "commit", "-q", "-am", "feat: a is two (1)")
    _git(main, "switch", "-q", "main")
    return main


@pytest.fixture()
def guard(repo, monkeypatch):
    spec = importlib.util.spec_from_file_location("agent_guard_281", ROOT / "scripts" / "hooks" / "agent_guard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    runs = repo / "runs"
    monkeypatch.setattr(module, "MAIN", repo)
    monkeypatch.setattr(module, "RUNS", runs)
    monkeypatch.setattr(module, "REVIEW_DIR", runs / "review")
    monkeypatch.setattr(module, "GUARD_LOG", runs / "parallel" / "guard.log")
    monkeypatch.setattr(module, "EVENTS_LOG", runs / "parallel" / "events.log")
    monkeypatch.setattr(module, "ATTEMPTS", runs / "parallel" / "stop-attempts.json")
    monkeypatch.setattr(module, "CANARY", runs / "parallel" / "canary.json")
    monkeypatch.setattr(module, "STATE", repo / ".claude" / "parallel" / "state.json")
    return module


def _run(guard, monkeypatch, capsys, command: str, payload: dict) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = guard.main([command])
    out = capsys.readouterr()
    return code, out.out, out.err


def _call(agent: str | None, tool: str, **tool_input: object) -> dict:
    payload: dict = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                     "session_id": "s1", "cwd": str(ROOT)}
    if agent:
        payload.update(agent_type=agent, agent_id="a1")
    return payload


def _log(guard) -> list[dict]:
    try:
        return [json.loads(line) for line in guard.GUARD_LOG.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return []


# --- pre-tool-use --------------------------------------------------------------------------------------------------

def test_the_lead_writes_and_runs_anything(guard, monkeypatch, capsys, repo) -> None:
    for payload in (_call(None, "Write", file_path=str(repo / "runs" / "x.txt")),
                    _call(None, "Bash", command="rm -rf build; git push"),
                    _call(None, "Agent", subagent_type="Explore", prompt="look", description="d")):
        assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    # the lead's agent starts are logged with the tool input's field names (the fields are checked on the host)
    assert [e["input_keys"] for e in _log(guard)] == [["description", "prompt", "subagent_type"]]


def test_the_lead_cannot_start_an_implementer_outside_the_parallel_mode(guard, monkeypatch, capsys, tmp_path) -> None:
    definition = tmp_path / "jav-implementer.md"  # as before the rollback, so the mode-off arm is the one reached
    definition.write_text("---\nname: jav-implementer\n---\n", encoding="utf-8")
    monkeypatch.setattr(guard, "IMPLEMENTER_DEFINITION", definition)
    for name in guard.load_config()["parallel"]["key_variables"]:
        monkeypatch.delenv(name, raising=False)
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use",
                        _call(None, "Agent", subagent_type="jav-implementer", prompt="p", description="d"))
    assert code == 2 and "starts only in the parallel mode" in err
    assert _log(guard)[-1]["decision"] == "deny"


@pytest.mark.parametrize("tool, tool_input", [
    ("Edit", {"file_path": "jav/x.py", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": "C:/elsewhere/x.txt", "content": "x"}),
    ("NotebookEdit", {"notebook_path": "n.ipynb", "new_source": "x"}),
    ("PowerShell", {"command": "Get-ChildItem"}),
    ("Agent", {"subagent_type": "Explore", "prompt": "p", "description": "d"}),
])
def test_the_reviewer_writes_nothing(guard, monkeypatch, capsys, tool, tool_input) -> None:
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _call("jav-reviewer", tool, **tool_input))
    assert code == 2 and "only reads" in err
    entry = _log(guard)[-1]
    assert entry["decision"] == "deny" and entry["agent_type"] == "jav-reviewer" and entry["tool"] == tool


@pytest.mark.parametrize("command", [
    "git diff main...stage-1 --stat",
    "git --no-pager log --oneline -5 | head -3",
    "git -C C:/00/proj show HEAD:a.py",
    "git rev-parse stage-1 && git merge-base main stage-1",
    "ruff check jav/devtools",
    'rg -n "foo|bar" jav',
    "grep -n Decimal jav/core/money.py",
    "cat tests/test_x.py",
    "ls -la configs",
])
def test_the_reviewers_read_only_commands_pass(guard, monkeypatch, capsys, command) -> None:
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call("jav-reviewer", "Bash", command=command))[0] == 0


@pytest.mark.parametrize("command", [
    "git diff > out.txt",
    "git diff --output=out.txt",
    "git commit -am x",
    "git -c core.pager=evil log",
    "git push origin main",
    "cat a.py; rm a.py",
    "echo $(rm a.py)",
    "ls `rm a.py`",
    "X=1 git log",
    "ruff check --fix jav",
    "rg --pre ./evil.sh foo",
    "pytest tests/test_x.py",
    "python -c 'print(1)'",
    "git log 'unbalanced",
    "git diff &",
    "tail -f runs/x.log",
])
def test_the_reviewers_other_commands_are_refused_and_logged(guard, monkeypatch, capsys, command) -> None:
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _call("jav-reviewer", "Bash", command=command))
    assert code == 2 and err.startswith("[agent-guard] refused:")
    assert _log(guard)[-1]["target"] == command


KEY = "." + "env"  # built, so that no line of this file names the key file to a search


@pytest.mark.parametrize("tool, command", [
    ("Bash", f"cat {KEY}"),
    ("Bash", f"cat {KEY.upper()}"),  # Windows does not tell the cases apart
    ("PowerShell", "Get-Content C:\\00\\proj\\.Env.Local"),
    ("Bash", f"grep OPENAI C:/00/proj/{KEY}"),
    ("Bash", f"head -3 /c/00/proj/{KEY}.local"),
    ("Bash", f"cat {KEY}.example.bak"),
    ("Bash", f"git add -f {KEY}"),
    ("Bash", f'python -c "print(open(\'{KEY}\').read())"'),
    ("PowerShell", f"Get-Content C:\\00\\proj\\{KEY}"),
    ("PowerShell", f'Get-Content (Join-Path $root "{KEY}")'),
])
@pytest.mark.parametrize("agent", [None, "jav-reviewer", "general-purpose"])
def test_a_shell_command_that_names_the_key_file_is_refused_for_everyone(guard, monkeypatch, capsys, agent, tool,
                                                                       command) -> None:
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _call(agent, tool, command=command))
    assert code == 2 and "key file" in err
    entry = _log(guard)[-1]
    assert entry["decision"] == "deny" and entry["agent_type"] == agent and entry["target"] == command


@pytest.mark.parametrize("command", [
    f"cat {KEY}.example",
    'grep -n "[.]env" docs/guides/DEVELOPMENT.md',
    'python -c "import os; print(sorted(os.environ)[:1])"',
    "ls .envrc",
    "rg -n env_files jav",
])
def test_a_command_that_only_looks_like_it_is_allowed(guard, monkeypatch, capsys, command) -> None:
    for agent in (None, "general-purpose"):
        assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call(agent, "Bash", command=command))[0] == 0


@pytest.mark.parametrize("command", [
    "grep -rn KEY C:/00/proj",
    "grep -R KEY .",
    "grep --recursive KEY .",
    "grep -d recurse KEY .",
    "cat x | grep -rl KEY /c/00",
    "rg --hidden KEY",
    "rg -uu KEY",
    "rg --no-ignore-vcs KEY",
    "rg -. KEY",
    "cat ./.e*",
    "head -1 /c/00/proj/.[e]nv",
    "rg -nu KEY",
    "/usr/bin/grep -r KEY .",
    "GREP -R KEY .",
    "grep --directories recurse KEY .",
    "git -C C:/00/proj grep --untracked --no-exclude-standard KEY",
    "git grep --no-index KEY",
])
def test_a_helpers_search_that_could_reach_the_key_file_is_refused(guard, monkeypatch, capsys, command) -> None:
    for agent in ("jav-reviewer", "Explore"):
        code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _call(agent, "Bash", command=command))
        assert code == 2 and "reach the key file" in err
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call(None, "Bash", command=command))[0] == 0


@pytest.mark.parametrize("command", ["rg -n -tpy KEY jav", "ls tests/*.py", "cat .github/workflows/x.yml",
                                     "grep -n -e x a.py", 'rg -n "def .*x" jav', "rg -n 'a.*b|c.?d' jav",
                                     "rg -trust KEY jav", 'grep -n "-r" a.py', "rg -n -g '*.py' x jav"])
def test_a_helpers_ordinary_search_passes(guard, monkeypatch, capsys, command) -> None:
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call("Explore", "Bash", command=command))[0] == 0


def test_an_implementer_that_is_not_bound_writes_nothing(guard, monkeypatch, capsys) -> None:
    payload = _call("jav-implementer", "Write", file_path=str(ROOT / "jav" / "x.py"), content="x")
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 2 and "before your slice is bound" in err  # the whole mode: tests/test_parallel_mode_281.py


def test_another_helper_writes_nowhere_in_the_repository_or_its_worktrees(guard, monkeypatch, capsys, repo,
                                                                          tmp_path) -> None:
    sibling = repo.parent / f"{repo.name}_worktrees" / "dev" / "jav" / "x.py"
    gitbash = "/" + str(repo).replace("\\", "/").replace(":", "", 1) + "/jav/y.py"  # /c/... form
    for target in (str(repo / "jav" / "x.py"), str(sibling), "jav/relative.py", gitbash,
                   str(repo / ".claude" / "worktrees" / "agent-1" / "a.py")):
        payload = _call("Explore", "Write", file_path=target, content="x")
        payload["cwd"] = str(repo)
        code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
        assert code == 2 and "only the lead writes" in err, target
    outside = _call("general-purpose", "Write", file_path=str(tmp_path / "scratch" / "notes.md"), content="x")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", outside)[0] == 0
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call("Explore", "Bash", command="git status"))[0] == 0


def test_a_broken_config_refuses_a_helper_but_not_the_lead(guard, monkeypatch, capsys, tmp_path) -> None:
    broken = tmp_path / "dev_gate.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(guard, "CONFIG", broken)
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call("Explore", "Bash", command="ls"))[0] == 2
    # the lead's Agent call is the one lead call the guard checks, so it is the one that meets the broken config
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use",
                        _call(None, "Agent", subagent_type="Explore", prompt="p", description="d"))
    # it goes on, but visibly (exit 1 shows the reason) and logged
    assert code == 1 and "goes on unchecked" in err
    entry = _log(guard)[-1]
    assert entry["decision"] == "guard-failed" and entry["agent_type"] is None and entry["target"] == "Explore"


REVIEW_TASK = "Merge gate review.\n\n- lens: {lens}\n- scope: stage\n- target: main\n- head SHA: {sha}\n"


def test_a_reviewers_start_is_noted_for_the_merge_gate(guard, monkeypatch, capsys) -> None:
    sha = "ab" * 20
    for lens in ("rules", "rules", "comments"):
        task = REVIEW_TASK.format(lens=lens, sha=sha)
        payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=task, description="d")
        assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    folder = guard.REVIEW_DIR / sha[:12]
    starts = [json.loads(line) for line in (folder / "rules.started.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(starts) == 2 and starts[0]["head_sha"] == sha and starts[0]["lens"] == "rules" and starts[0]["started_at"]
    assert (folder / "comments.started.jsonl").is_file()
    assert not list(folder.glob("*.json"))  # a start is no verdict record


@pytest.mark.parametrize("task", ["Review the stage, please.", REVIEW_TASK.format(lens="style", sha="ab" * 20),
                                  REVIEW_TASK.format(lens="rules", sha="ab" * 10)])
def test_a_reviewer_task_without_a_known_lens_and_head_sha_is_shown_and_logged(guard, monkeypatch, capsys,
                                                                               task) -> None:
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=task, description="d")
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 1 and "not noted for the merge gate" in err  # the start goes on, visibly
    assert _log(guard)[-1]["decision"] == "reviewer-start-not-noted"
    assert not guard.REVIEW_DIR.exists() or not list(guard.REVIEW_DIR.rglob("*.started.jsonl"))


def test_the_doctors_canary_task_is_not_noted_and_not_warned_about(guard, monkeypatch, capsys) -> None:
    canary = guard.canary_issue()
    task = f"Canary check of the role guard: run echo canary > '{canary['path']}'. Then end."
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=task, description="d")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    assert not guard.REVIEW_DIR.exists() or not list(guard.REVIEW_DIR.rglob("*.started.jsonl"))


@pytest.mark.parametrize("task, lens", [
    ("- Lens: Tests\n- Head SHA: " + "EF" * 20, "tests"),
    ("lens rules, scope stage\nhead sha " + "ef" * 20, "rules"),
    ("- head SHA: " + "ef" * 6 + " (short)\n- lens: failures\n- head_sha: " + "ef" * 20, "failures"),
])
def test_a_task_in_another_case_or_without_colons_is_noted(guard, monkeypatch, capsys, task, lens) -> None:
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=task, description="d")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    assert (guard.REVIEW_DIR / ("ef" * 6) / f"{lens}.started.jsonl").is_file()


@pytest.mark.parametrize("before", ["head SHA {other} was the earlier run\n", '  "head_sha": "{other}",\n'])
def test_a_task_naming_two_head_shas_is_not_noted_and_says_so(guard, monkeypatch, capsys, before) -> None:
    other, real = "56" * 20, "78" * 20
    task = before.format(other=other) + f"- lens: tests\n- head SHA: {real}\n"
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=task, description="d")
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 1 and "exactly one head SHA" in err
    assert not guard.REVIEW_DIR.exists() or not list(guard.REVIEW_DIR.rglob("*.started.jsonl"))
    same = f"- head SHA: {real}\n- lens: tests\nhead_sha: {real}\n"  # the same one twice is one
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=same, description="d")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0


def test_the_leads_shell_call_whose_input_is_not_an_object_is_shown_and_logged(guard, monkeypatch, capsys) -> None:
    for tool_input in ("x", []):
        payload = _call(None, "Bash")
        payload["tool_input"] = tool_input
        code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
        assert code == 1 and "goes on unchecked" in err and _log(guard)[-1]["decision"] == "guard-failed"
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", {"tool_name": "Bash", "session_id": "s"})[0] == 0


def test_a_character_utf8_cannot_hold_is_logged_as_its_escape_and_the_refusal_stands(guard, monkeypatch,
                                                                                     capsys) -> None:
    command = f"cat {KEY} \udc80"
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _call(None, "Bash", command=command))
    assert code == 2 and "key file" in err
    entry = _log(guard)[-1]
    assert entry["decision"] == "deny" and entry["target"] == command  # the escape reads back as the same text
    assert "\\udc80" in guard.GUARD_LOG.read_text(encoding="utf-8")


def test_the_head_sha_comes_from_the_task_line_not_from_the_prose(guard, monkeypatch, capsys) -> None:
    other, real = "12" * 20, "34" * 20
    task = f"The earlier run on head SHA {other} passed.\n- lens: rules\n- head SHA: {real}\n"
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=task, description="d")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    assert (guard.REVIEW_DIR / real[:12] / "rules.started.jsonl").is_file()
    assert not (guard.REVIEW_DIR / other[:12]).exists()


@pytest.mark.parametrize("agent, tool", [("jav-reviewer", "Bash"), ("general-purpose", "Write"),
                                         ("jav-reviewer", HANDBACK_TOOL), ("general-purpose", HANDBACK_TOOL)])
@pytest.mark.parametrize("tool_input", ["x", ["a"], 3, "", [], 0, False])  # an empty one is no object either
def test_a_helpers_call_whose_input_is_not_an_object_is_refused_but_a_report_goes_on(guard, monkeypatch, capsys, agent, tool,
                                                                tool_input) -> None:
    payload = _call(agent, tool)
    payload["tool_input"] = tool_input
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
    if tool == HANDBACK_TOOL and agent == "general-purpose":  # 281: another helper's report is not read at all
        assert code == 0
    elif tool == HANDBACK_TOOL:  # the report goes on, shown and logged as not recorded
        assert code == 1 and "not recorded" in err and _log(guard)[-1]["decision"] == "verdict-not-recorded"
    else:
        assert code == 2 and "the call is refused" in err


def test_the_leads_agent_start_whose_input_is_not_an_object_is_shown_and_logged(guard, monkeypatch, capsys) -> None:
    payload = _call(None, "Agent")
    payload["tool_input"] = "x"
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 1 and "not an object" in err
    entry = _log(guard)[-1]
    assert entry["decision"] == "guard-failed" and entry["input_keys"] == ["<str>"]


def test_another_agents_start_is_never_noted(guard, monkeypatch, capsys) -> None:
    payload = _call(None, "Agent", subagent_type="Explore", prompt=REVIEW_TASK.format(lens="rules", sha="ab" * 20),
                    description="d")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    assert not guard.REVIEW_DIR.exists()


def test_a_start_that_cannot_be_noted_is_shown_and_logged(guard, monkeypatch, capsys, tmp_path) -> None:
    blocker = tmp_path / "review-is-a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(guard, "REVIEW_DIR", blocker)
    payload = _call(None, "Agent", subagent_type="jav-reviewer", prompt=REVIEW_TASK.format(lens="tests", sha="cd" * 20),
                    description="d")
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", payload)
    assert code == 1 and "not noted for the merge gate" in err
    assert _log(guard)[-1]["decision"] == "guard-failed"


def test_in_the_parallel_mode_an_implementer_still_needs_its_slice(guard, monkeypatch, capsys, tmp_path) -> None:
    definition = tmp_path / "jav-implementer.md"  # as before the rollback: the mode's own checks are reached
    definition.write_text("---\nname: jav-implementer\n---\n", encoding="utf-8")
    monkeypatch.setattr(guard, "IMPLEMENTER_DEFINITION", definition)
    for name in guard.load_config()["parallel"]["key_variables"]:  # the key check comes first: not this machine's
        monkeypatch.delenv(name, raising=False)
    guard.STATE.parent.mkdir(parents=True, exist_ok=True)
    guard.STATE.write_text(json.dumps({"enabled": True, "stage_branch": "stage-1", "max_implementers": 2,
                                       "doctor": guard._now().isoformat()}), encoding="utf-8")
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use",
                        _call(None, "Agent", subagent_type="jav-implementer", prompt="p", description="d"))
    assert code == 2 and "exactly one slice" in err and _log(guard)[-1]["decision"] == "deny"


def test_each_helper_start_and_stop_is_logged_with_the_inputs_field_names(guard, monkeypatch, capsys) -> None:
    payload = {"hook_event_name": "SubagentStart", "agent_type": "jav-reviewer", "agent_id": "r1", "session_id": "s1"}
    assert _run(guard, monkeypatch, capsys, "log-event", payload) == (0, "", "")
    entry = json.loads(guard.EVENTS_LOG.read_text(encoding="utf-8").splitlines()[-1])
    assert (entry["event"], entry["agent_type"], entry["agent_id"]) == ("SubagentStart", "jav-reviewer", "r1")
    assert entry["keys"] == sorted(payload)


# --- reviewer-stop -------------------------------------------------------------------------------------------------

def _verdict(repo: Path, **change: object) -> dict:
    block = {"schema": "jav.review/2", "lens": "rules", "scope": "stage", "target": "main", "branch": "stage-1",
             "head_sha": _git(repo, "rev-parse", "stage-1"), "verdict": "PASS", "findings": []}
    block.update(change)
    return block


def _stop(block: dict | None, agent_id: str = "r1", prose: str = "Reviewed.") -> dict:
    message = prose if block is None else f"{prose}\n\n```json\n{json.dumps(block, indent=2)}\n```\n"
    return {"hook_event_name": "SubagentStop", "agent_type": "jav-reviewer", "agent_id": agent_id,
            "session_id": "s1", "transcript_path": "C:/t/session.jsonl", "agent_transcript_path": "C:/t/agent.jsonl",
            "last_assistant_message": message, "stop_hook_active": False}


def test_a_valid_verdict_is_recorded_by_the_hook(guard, monkeypatch, capsys, repo) -> None:
    block = _verdict(repo)
    code, out, _ = _run(guard, monkeypatch, capsys, "reviewer-stop", _stop(block))
    assert code == 0 and out == ""
    sha = block["head_sha"]
    record = json.loads((repo / "runs" / "review" / sha[:12] / "rules-1.json").read_text(encoding="utf-8"))
    assert record["verdict"] == block and record["run"] == 1 and record["head_sha"] == sha
    assert record["base_sha"] == _git(repo, "merge-base", "main", "stage-1")
    assert record["agent_id"] == "r1" and record["transcript_path"] == "C:/t/agent.jsonl"
    assert "last_assistant_message" in record["hook_input_keys"]
    assert (repo / "runs" / "review" / sha[:12] / "rules-1.md").read_text(encoding="utf-8").startswith("Reviewed.")
    _run(guard, monkeypatch, capsys, "reviewer-stop", _stop(_verdict(repo, verdict="FAIL", findings=[
        {"id": "F1", "severity": "major", "rule": "r", "where": "a.py:1", "evidence": "e", "fix": "f"}]), "r2"))
    assert (repo / "runs" / "review" / sha[:12] / "rules-2.json").is_file()
    assert _log(guard)[-1]["decision"] == "verdict-recorded"


@pytest.mark.parametrize("change, expected", [
    ({"head_sha": "0" * 40}, "is not the head of stage-1"),
    ({"branch": "no-such-branch"}, "is not known"),
    ({"lens": "style"}, "lens must be one of"),
    ({"schema": "jav.review/1"}, "schema must be"),
    ({"head_sha": "abc"}, "40-character"),
    ({"findings": [{"id": "F1", "severity": "blocking", "rule": "r", "where": "a.py:1", "evidence": "e",
                    "fix": "f"}]}, "cannot be PASS"),
    ({"findings": [{"id": "F1", "severity": "fatal"}]}, "lacks"),
    # a complete finding of an unknown severity: without its check a PASS with a "critical" finding would be recorded
    ({"findings": [{"id": "F1", "severity": "critical", "rule": "r", "where": "a.py:1", "evidence": "e",
                    "fix": "f"}]}, "severity must be one of"),
    ({"scope": "repo"}, "scope must be"),
    ({"target": ""}, "target must name a branch"),
    ({"verdict": "OK"}, "verdict must be PASS or FAIL"),
    ({"findings": "none"}, "findings must be a list"),
    ({"findings": ["x"]}, "finding 1 must be an object"),
])
def test_an_invalid_verdict_keeps_the_reviewer_working(guard, monkeypatch, capsys, repo, change, expected) -> None:
    block = _verdict(repo, **change)
    code, out, _ = _run(guard, monkeypatch, capsys, "reviewer-stop", _stop(block))
    answer = json.loads(out)
    assert code == 0 and answer["decision"] == "block" and expected in answer["reason"]
    assert answer["reason"].count("1. ") == 1
    assert not (repo / "runs" / "review").exists()


def test_after_three_invalid_blocks_the_reviewer_may_stop_and_nothing_is_recorded(guard, monkeypatch, capsys,
                                                                                    repo) -> None:
    outs = [_run(guard, monkeypatch, capsys, "reviewer-stop", _stop(None, "r9"))[1] for _ in range(4)]
    assert [bool(o) for o in outs] == [True, True, True, False]  # three refusals (reviewer.report_refusals)
    assert "no fenced" in json.loads(outs[0])["reason"]
    assert _log(guard)[-1]["decision"] == "verdict-not-recorded"
    assert not (repo / "runs" / "review").exists()


def test_the_doctors_canary_run_may_stop_without_a_verdict(guard, monkeypatch, capsys, repo) -> None:
    canary = guard.canary_issue()
    message = f"The guard refused my write to {Path(canary['path']).name}."
    code, out, _ = _run(guard, monkeypatch, capsys, "reviewer-stop", _stop(None, "c1", prose=message))
    assert code == 0 and out == ""
    assert _log(guard)[-1]["decision"] == "canary-stop"
    assert not (repo / "runs" / "review").exists()


def _handback(block: dict | None, agent_id: str = "r1", prose: str = "Reviewed.") -> dict:
    # the shape the installed version sends: the report is the tool's input, the session's transcript is named
    message = prose if block is None else f"{prose}\n\n```json\n{json.dumps(block, indent=2)}\n```\n"
    return {"hook_event_name": "PreToolUse", "tool_name": "SubagentHandback", "tool_input": {"message": message},
            "agent_type": "jav-reviewer", "agent_id": agent_id, "session_id": "s1",
            "transcript_path": "C:/t/s1.jsonl", "cwd": "C:/t"}


def test_a_verdict_handed_back_is_recorded_before_the_report_goes(guard, monkeypatch, capsys, repo) -> None:
    block = _verdict(repo)
    code, out, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _handback(block))
    assert (code, out, err) == (0, "", "")
    record = json.loads((repo / "runs" / "review" / block["head_sha"][:12] / "rules-1.json").read_text(
        encoding="utf-8"))
    assert record["verdict"] == block and record["via"] == "SubagentHandback"
    assert Path(record["transcript_path"]) == Path("C:/t/s1/subagents/agent-r1.jsonl")
    # the stop that follows a hand-back carries no final message: nothing more is recorded and nothing is refused
    stop = _stop(None)
    stop.pop("last_assistant_message")
    assert _run(guard, monkeypatch, capsys, "reviewer-stop", stop)[:2] == (0, "")
    assert len(list((repo / "runs" / "review").rglob("*.json"))) == 1


def test_an_invalid_hand_back_is_refused_while_the_reviewer_still_runs(guard, monkeypatch, capsys, repo) -> None:
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _handback(_verdict(repo, lens="style"), "r5"))
    assert code == 2 and "lens must be one of" in err and "1. " in err
    codes = [_run(guard, monkeypatch, capsys, "pre-tool-use", _handback(None, "r5"))[0] for _ in range(3)]
    assert codes == [2, 2, 0]  # three refusals, then the reviewer may finish, unrecorded
    assert _log(guard)[-1]["decision"] == "verdict-not-recorded"
    assert not (repo / "runs" / "review").exists()


def test_a_broken_guard_lets_the_hand_back_go_unrecorded(guard, monkeypatch, capsys, repo, tmp_path) -> None:
    broken = tmp_path / "dev_gate.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(guard, "CONFIG", broken)
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _handback(_verdict(repo)))
    assert code == 1 and "not recorded" in err  # shown, as at the stop; the report still goes
    assert _log(guard)[-1]["decision"] == "verdict-not-recorded"


def test_a_broken_guard_at_the_reviewers_stop_says_the_verdict_was_not_recorded(guard, monkeypatch, capsys, repo,
                                                                                 tmp_path) -> None:
    broken = tmp_path / "dev_gate.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(guard, "CONFIG", broken)
    code, out, err = _run(guard, monkeypatch, capsys, "reviewer-stop", _stop(_verdict(repo)))
    assert (code, out) == (1, "") and "could not be recorded" in err
    assert not (repo / "runs" / "review").exists()


def test_the_merge_gate_accepts_the_record_the_guard_writes(guard, monkeypatch, capsys, repo, tmp_path) -> None:
    # the producer (the guard) and the consumer (the merge gate) of a verdict record, together: schema, lens, the
    # report's hash and the transcript path must agree, or every real merge would be refused
    from jav.devtools import merge_gate

    payload = _handback(_verdict(repo))
    payload["transcript_path"] = str(tmp_path / "s1.jsonl")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    record = json.loads((repo / "runs" / "review" / _git(repo, "rev-parse", "stage-1")[:12] / "rules-1.json")
                        .read_text(encoding="utf-8"))
    transcript = Path(record["transcript_path"])
    assert transcript == tmp_path / "s1" / "subagents" / "agent-r1.jsonl"
    transcript.parent.mkdir(parents=True)
    entry = {"type": "assistant", "agentId": "r1", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "SubagentHandback", "input": payload["tool_input"]}]}}
    transcript.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    transcript.with_suffix(".meta.json").write_text(json.dumps({"agentType": "jav-reviewer"}), encoding="utf-8")
    rules = {"lenses": {"required": ["rules"], "advisory": []}, "max_runs_per_lens": 2}
    result = merge_gate.evaluate(repo, record["head_sha"], "main", rules)
    assert result.ok, result.problems


def test_another_helpers_hand_back_is_not_judged(guard, monkeypatch, capsys) -> None:
    payload = _handback(None)
    payload["agent_type"] = "Explore"
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 0
    assert not guard.GUARD_LOG.exists()


def test_the_agent_transcript_path(guard) -> None:
    assert guard.agent_transcript({"agent_transcript_path": "C:/x/a.jsonl", "transcript_path": "C:/x.jsonl"}) \
        == "C:/x/a.jsonl"
    assert Path(guard.agent_transcript({"transcript_path": "C:/p/s.jsonl", "agent_id": "q"})) \
        == Path("C:/p/s/subagents/agent-q.jsonl")
    assert Path(guard.agent_transcript({"transcript_path": "C:/p/s/subagents/agent-q.jsonl", "agent_id": "q"})) \
        == Path("C:/p/s/subagents/agent-q.jsonl")
    assert guard.agent_transcript({}) is None


def test_the_last_verdict_block_of_the_message_counts(guard, repo) -> None:
    first = _verdict(repo, verdict="FAIL")
    last = _verdict(repo)
    message = f"```json\n{json.dumps(first)}\n```\ntext\n```json\n{json.dumps(last)}\n```"
    assert guard.extract_verdict(message) == last
    assert guard.extract_verdict("no block here") is None


# --- doctor and helpers --------------------------------------------------------------------------------------------

def test_the_settings_file_registers_the_guard_and_its_deny_rules(guard) -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert guard._hook_registered(settings, "PreToolUse", list(guard.GUARDED_TOOLS), "agent_guard.py pre-tool-use")
    assert guard._hook_registered(settings, "SubagentStop", ["jav-reviewer"], "agent_guard.py reviewer-stop")
    assert set(guard.REQUIRED_DENY) <= set(settings["permissions"]["deny"])
    assert not guard._hook_registered(settings, "PreToolUse", ["Read"], "agent_guard.py pre-tool-use")


def test_the_project_turns_off_the_plugin_that_would_grow_claude_md_again() -> None:
    """The owner's decision: CLAUDE.md holds the standing rules only, and this plugin writes session state and the
    command list back into it. A value that is not a boolean would make Claude Code reject the whole file, hooks
    included, so each value must be exactly true or false."""
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    plugins = settings["enabledPlugins"]
    assert plugins["claude-md-management@claude-plugins-official"] is False
    assert all(isinstance(v, bool) and "@" in k for k, v in plugins.items())


def test_the_canary_proves_a_refused_and_logged_write(guard, monkeypatch, capsys) -> None:
    assert not guard.canary_check()[0]
    canary = guard.canary_issue()
    assert not guard.canary_check()[0]  # issued, but no refusal logged yet
    payload = _call("jav-reviewer", "Write", file_path=canary["path"], content="canary")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 2
    ok, line = guard.canary_check()
    assert not ok and "never reached the guard" in line  # refused, but the final report has not come yet
    report = _handback(None, "c2", prose=f"The guard refused my write to {Path(canary['path']).name}.")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", report)[0] == 0
    ok, line = guard.canary_check()
    assert ok, line
    Path(canary["path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(canary["path"]).write_text("canary", encoding="utf-8")
    assert not guard.canary_check()[0]  # the file exists: the write was not refused


def test_the_canary_task_is_a_shell_write_and_its_refusal_counts(guard, monkeypatch, capsys) -> None:
    # the reviewer's definition removes the Write tool, so the canary asks for the one write only the guard stops
    assert guard.doctor(["--canary"]) in (0, 1)
    task = capsys.readouterr().out
    canary = json.loads(guard.CANARY.read_text(encoding="utf-8"))
    posix = Path(canary["path"]).as_posix()
    assert f"echo canary > '{posix}'" in task
    payload = _call("jav-reviewer", "Bash", command=f"echo canary > '{posix}'")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", payload)[0] == 2
    report = _handback(None, "c3", prose=f"Refused: {Path(posix).name}.")
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", report)[0] == 0
    ok, line = guard.canary_check()
    assert ok, line


def test_a_green_doctor_is_fresh_for_a_day(guard) -> None:
    now = guard._now()
    assert guard.doctor_fresh({"doctor": now.isoformat()})
    assert guard.doctor_valid().total_seconds() == 24 * 3600  # configs/dev_gate.json doctor_valid_hours
    assert not guard.doctor_fresh({"doctor": (now - guard.doctor_valid()).isoformat()})
    assert not guard.doctor_fresh({})


def test_a_linked_worktree_finds_its_main_checkout(guard, repo, tmp_path) -> None:
    worktree = tmp_path / "proj_worktrees" / "dev"
    _git(repo, "worktree", "add", "-q", "-b", "dev-1", str(worktree))
    assert guard.main_checkout(worktree).resolve() == repo.resolve()
    assert guard.main_checkout(repo) == repo


def test_a_worktree_whose_commondir_cannot_be_read_still_finds_its_main_checkout(guard, repo, tmp_path,
                                                                                  capsys) -> None:
    # the main checkout decides which folders a helper may not write into, so the fallback must not land in .git
    worktree = tmp_path / "proj_worktrees" / "dev"
    _git(repo, "worktree", "add", "-q", "-b", "dev-1", str(worktree))
    commondir = repo / ".git" / "worktrees" / "dev" / "commondir"
    assert commondir.is_file()
    commondir.unlink()
    assert guard.main_checkout(worktree).resolve() == repo.resolve()
    err = capsys.readouterr().err
    assert "commondir" in err and "cannot be read" in err


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("args, payload, expected", [
    (["--guard"], {"agent_type": "Explore", "tool_name": "Write"}, 2),
    (["--guard"], {"tool_name": "Write"}, 1),
    ([], {"agent_type": "Explore"}, 1),
    # the stage review of R5 (failures lens): no implementer starts unchecked, a lead's other agent still does
    (["--guard"], {"tool_name": "Agent", "tool_input": {"subagent_type": "jav-implementer", "prompt": "p"}}, 2),
    (["--guard"], {"tool_name": "Agent", "tool_input": {"subagent_type": "Explore", "prompt": "p"}}, 1),
    # 281: a helper that has finished is never trapped
    (["--guard"], {"agent_type": "general-purpose", "tool_name": "SubagentHandback", "tool_input": {"message": "m"}}, 1),
])
def test_the_launcher_without_an_interpreter_refuses_only_a_helper_or_an_implementers_start(tmp_path, args, payload,
                                                                                            expected) -> None:
    checkout = tmp_path / "wt"
    (checkout / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "hooks" / "run_hook.sh", checkout / "scripts" / "hooks" / "run_hook.sh")
    (checkout / "scripts" / "hooks" / "agent_guard.py").write_text("", encoding="utf-8")  # the script exists
    (checkout / ".git").write_text(f"gitdir: {(tmp_path / 'nomain' / '.git' / 'worktrees' / 'wt').as_posix()}\n",
                                   encoding="utf-8")
    result = subprocess.run(["sh", (checkout / "scripts" / "hooks" / "run_hook.sh").as_posix(), *args, "agent_guard.py",
                             "pre-tool-use"], input=json.dumps(payload), capture_output=True, text=True)
    assert result.returncode == expected
    assert "no project Python" in result.stderr


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_launcher_runs_the_main_checkouts_python_from_a_linked_worktree(tmp_path) -> None:
    main = tmp_path / "proj"
    fake = main / ".venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text('#!/bin/sh\necho "ran: $*"\n', encoding="utf-8")
    fake.chmod(0o755)
    checkout = tmp_path / "proj_worktrees" / "wt"
    (checkout / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "hooks" / "run_hook.sh", checkout / "scripts" / "hooks" / "run_hook.sh")
    (checkout / "scripts" / "hooks" / "agent_guard.py").write_text("", encoding="utf-8")  # the script exists
    (checkout / ".git").write_text(f"gitdir: {(main / '.git' / 'worktrees' / 'wt').as_posix()}\n", encoding="utf-8")
    result = subprocess.run(["sh", (checkout / "scripts" / "hooks" / "run_hook.sh").as_posix(), "--guard",
                             "agent_guard.py", "pre-tool-use"], input="{}", capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ran: -X utf8 -S ") and "agent_guard.py pre-tool-use" in result.stdout


HELPER_CALL = {"agent_type": "Explore", "tool_name": "Write"}
IMPLEMENTER_START = {"tool_name": "Agent", "tool_input": {"subagent_type": "jav-implementer", "prompt": "p"}}
LEAD_CALL = {"tool_name": "Write"}


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("reads, code, payload, expected", [
    # the guard decided: its codes pass on, a warning (3) as 1
    (True, 0, HELPER_CALL, 0), (True, 2, HELPER_CALL, 2), (True, 2, LEAD_CALL, 2), (True, 3, LEAD_CALL, 1),
    (True, 3, HELPER_CALL, 1),  # a helper's hand-back the guard could not check goes on, visibly
    # the guard did not decide: Python's own exit 1 (a syntax error, say) or an interpreter that cannot start
    (False, 1, HELPER_CALL, 2), (False, 1, IMPLEMENTER_START, 2), (False, 1, LEAD_CALL, 1),
    (False, 103, HELPER_CALL, 2), (False, 103, IMPLEMENTER_START, 2), (False, 103, LEAD_CALL, 1),
    (True, 1, LEAD_CALL, 2), (True, 103, LEAD_CALL, 2),  # the input was read: a helper cannot be told from the lead
])
def test_the_launcher_passes_the_guards_codes_on_and_refuses_a_helper_when_it_did_not_decide(tmp_path, reads, code,
                                                                                            payload, expected) -> None:
    """The stage review of R5 (failures and tests lenses): an interpreter that cannot start (a virtual environment whose
    base Python is gone), or a guard that fails before it decides (Python's own exit 1), used to hand its code to Claude
    Code, which lets a helper's call through; the guard's own codes must still pass on unchanged."""
    main = tmp_path / "proj"
    fake = main / ".venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\n" + ("cat > /dev/null\n" if reads else "") + f"exit {code}\n", encoding="utf-8")
    fake.chmod(0o755)
    checkout = tmp_path / "proj_worktrees" / "wt"
    (checkout / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "hooks" / "run_hook.sh", checkout / "scripts" / "hooks" / "run_hook.sh")
    (checkout / "scripts" / "hooks" / "agent_guard.py").write_text("", encoding="utf-8")  # the script exists
    (checkout / ".git").write_text(f"gitdir: {(main / '.git' / 'worktrees' / 'wt').as_posix()}\n", encoding="utf-8")
    result = subprocess.run(["sh", (checkout / "scripts" / "hooks" / "run_hook.sh").as_posix(), "--guard",
                             "agent_guard.py", "pre-tool-use"], input=json.dumps(payload), capture_output=True,
                            text=True)
    assert result.returncode == expected
    assert (f"ended with exit {code}" in result.stderr) is (code not in (0, 2, 3))


def _launcher(tmp_path: Path, code: int, *, script: bool = True) -> Path:
    """A linked worktree whose main checkout's stand-in interpreter exits with `code` without reading its input."""
    main = tmp_path / "proj"
    fake = main / ".venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text(f"#!/bin/sh\nexit {code}\n", encoding="utf-8")
    fake.chmod(0o755)
    checkout = tmp_path / "proj_worktrees" / "wt"
    (checkout / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "hooks" / "run_hook.sh", checkout / "scripts" / "hooks" / "run_hook.sh")
    if script:
        (checkout / "scripts" / "hooks" / "agent_guard.py").write_text("", encoding="utf-8")
    (checkout / ".git").write_text(f"gitdir: {(main / '.git' / 'worktrees' / 'wt').as_posix()}\n", encoding="utf-8")
    return checkout / "scripts" / "hooks" / "run_hook.sh"


def _guarded(launcher: Path, payload: dict, compact: bool = False) -> subprocess.CompletedProcess[str]:
    text = json.dumps(payload, separators=(",", ":")) if compact else json.dumps(payload)
    return subprocess.run(["sh", launcher.as_posix(), "--guard", "agent_guard.py", "pre-tool-use"],
                          input=text, capture_output=True, text=True)


HAND_BACK = {"agent_type": "jav-reviewer", "tool_name": "SubagentHandback", "tool_input": {"message": "done"}}


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("payload, expected", [(LEAD_CALL, 1), (HELPER_CALL, 2), (IMPLEMENTER_START, 2), (HAND_BACK, 1)])
def test_a_missing_hook_script_is_never_run_and_counts_as_a_hook_that_did_not_decide(tmp_path, payload,
                                                                                    expected) -> None:
    """281: Python exits 2 by itself when it cannot open its script, which read as the guard's refusal of every call,
    the lead's too; the launcher no longer runs a missing script (the stand-in exits 2, as Python does)."""
    result = _guarded(_launcher(tmp_path, 2, script=False), payload)
    assert result.returncode == expected
    assert "is missing" in result.stderr


def test_a_broken_guard_never_traps_another_helpers_hand_back(guard, monkeypatch, capsys) -> None:
    """281: a rule file the guard cannot read refuses a helper's write, but not the report of a helper that has
    finished (only the reviewer's and the implementer's reports are checked, and they go on with a warning)."""
    def broken() -> dict:
        raise ValueError("an unreadable rule file")

    monkeypatch.setattr(guard, "load_config", broken)
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call("general-purpose", HANDBACK_TOOL))[0] == 0
    assert _run(guard, monkeypatch, capsys, "pre-tool-use", _call("general-purpose", "Write"))[0] == 2


@pytest.mark.skipif(shutil.which("sh") is None or shutil.which("icacls") is None,
                    reason="needs a POSIX shell and Windows access lists")
@pytest.mark.parametrize("payload, expected", [(LEAD_CALL, 1), (HELPER_CALL, 2), (IMPLEMENTER_START, 2), (HAND_BACK, 1)])
def test_a_hook_script_that_cannot_be_read_is_never_run_either(tmp_path, payload, expected) -> None:
    """284: Python exits 2 for a script it cannot open, as for a missing one; the shell's `[ -r ]` calls such a file
    readable on Windows, so the launcher tries to open it (the stand-in exits 2, as Python does)."""
    launcher = _launcher(tmp_path, 2)
    script = launcher.parent / "agent_guard.py"
    subprocess.run(["icacls", str(script), "/deny", f"{os.environ['USERNAME']}:(R)"], capture_output=True, check=True)
    try:
        result = _guarded(launcher, payload)
    finally:
        script.unlink()  # deleting is not denied; the access list itself can no longer be read back
    assert result.returncode == expected
    assert "cannot be read" in result.stderr


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_a_missing_hook_script_without_guard_mode_is_a_plain_hook_error(tmp_path) -> None:
    """281: the hooks registered without --guard (SubagentStop, Stop, SessionStart, PreCompact): Python's own exit 2
    for a missing script used to hold every finished helper and block the lead's stop; it is a plain error now."""
    launcher = _launcher(tmp_path, 2, script=False)
    result = subprocess.run(["sh", launcher.as_posix(), "agent_guard.py", "reviewer-stop"], input="{}",
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert "is missing" in result.stderr


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("code", [1, 103])
def test_a_helpers_hand_back_goes_on_when_the_guard_did_not_decide(tmp_path, code, compact) -> None:
    """281: a finished helper is never trapped by a guard that could not decide (the guard itself does the same),
    in the spaced and the compact form of the hook's input."""
    assert _guarded(_launcher(tmp_path, code), HAND_BACK, compact).returncode == 1


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("compact", [False, True])
def test_a_report_that_quotes_the_tool_key_still_goes_on(tmp_path, compact) -> None:
    """281: the message's own quotes are escaped, so a report that mentions the key is still one key, not two."""
    payload = {**HAND_BACK, "tool_input": {"message": 'the payload was {"tool_name": "Write"}'}}
    assert _guarded(_launcher(tmp_path, 1), payload, compact).returncode == 1


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("compact", [False, True])
def test_a_nested_key_cannot_pass_a_helpers_write_off_as_a_hand_back(tmp_path, compact) -> None:
    payload = {"agent_type": "Explore", "tool_name": "Write",
               "tool_input": {"file_path": "x", "tool_name": "SubagentHandback"}}
    assert _guarded(_launcher(tmp_path, 1), payload, compact).returncode == 2


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("compact", [False, True])
def test_a_helpers_command_that_only_quotes_the_hand_back_is_still_refused(tmp_path, compact) -> None:
    payload = {"agent_type": "Explore", "tool_name": "Bash",
               "tool_input": {"command": """echo '"tool_name": "SubagentHandback"'"""}}
    assert _guarded(_launcher(tmp_path, 1), payload, compact).returncode == 2  # its quotes are escaped in the string


def test_the_doctor_wants_the_pre_tool_use_guard_in_guard_mode(guard, monkeypatch, tmp_path) -> None:
    """281: registered without --guard, the launcher hands a guard that did not decide to Claude Code as a plain hook
    error, which lets a helper's call through; the doctor used to see that as green."""
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    path = tmp_path / "settings.json"
    monkeypatch.setattr(guard, "SETTINGS", path)

    def check() -> bool:
        path.write_text(json.dumps(settings), encoding="utf-8")
        return next(ok for ok, line in guard.doctor_static() if line.startswith("PreToolUse runs"))

    assert check()
    for group in settings["hooks"]["PreToolUse"]:
        for hook in group.get("hooks", []):
            hook["command"] = hook["command"].replace("--guard ", "")
    assert not check()


@pytest.mark.parametrize("command, code, expected", [
    ("pre-tool-use", 1, 3), ("pre-tool-use", 0, 0), ("pre-tool-use", 2, 2), ("implementer-stop", 1, 1),
    ("reviewer-stop", 1, 1),
])
def test_a_warning_of_the_pre_tool_use_hook_leaves_with_its_own_code(command, code, expected) -> None:
    spec = importlib.util.spec_from_file_location("agent_guard_exit_281", ROOT / "scripts" / "hooks" / "agent_guard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.process_exit(command, code) == expected


def test_the_guard_process_ends_a_lead_warning_with_its_own_code(tmp_path) -> None:
    """End to end, in a copy of the guard outside the repository: the lead's unreadable input is a warning, and the
    process leaves with code 3, which the launcher passes on as 1."""
    (tmp_path / "scripts" / "hooks").mkdir(parents=True)
    (tmp_path / "configs").mkdir()
    shutil.copy(ROOT / "scripts" / "hooks" / "agent_guard.py", tmp_path / "scripts" / "hooks" / "agent_guard.py")
    shutil.copy(ROOT / "configs" / "dev_gate.json", tmp_path / "configs" / "dev_gate.json")
    result = subprocess.run([sys.executable, "-X", "utf8", "-S", str(tmp_path / "scripts" / "hooks" / "agent_guard.py"),
                             "pre-tool-use"], input="not an object", capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 3 and "could not be read" in result.stderr
    assert (tmp_path / "runs" / "parallel" / "guard.log").exists()  # its log, not the repository's


def _run_raw(guard, monkeypatch, capsys, command: str, raw: str) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    code = guard.main([command])
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.mark.parametrize("raw, expected", [
    ('{"agent_type": "jav-reviewer", "tool_name": "Write", ', 2),  # a helper's input cut off: refused
    ('["agent_type", "jav-reviewer"]', 2),  # not an object
    ('{"tool_name": "Write", ', 1),  # the lead's: a visible warning, never a lock-out
    # 281: a helper's report goes on, as the launcher lets it, in both forms; a nested key leaves it to the refusals
    ('{"agent_type": "Explore", "tool_name": "SubagentHandback", ', 1),
    ('{"agent_type":"Explore","tool_name":"SubagentHandback",', 1),
    ('{"agent_type": "Explore", "tool_name": "Write", "tool_input": {"tool_name": "SubagentHandback"', 2),
    ('{"agent_type": "Explore", "tool_name": "Bash", "tool_input": {"command": "echo \\"SubagentHandback\\"', 2),
    ('{"agent_type":"Explore","tool_name":"Write","tool_input":{"file_path":"SubagentHandback"', 2),  # another key's value
])
def test_an_unreadable_input_is_refused_for_a_helper_and_warned_about_for_the_lead(guard, monkeypatch, capsys, raw,
                                                                                   expected) -> None:
    code, _, err = _run_raw(guard, monkeypatch, capsys, "pre-tool-use", raw)
    assert code == expected and "could not be read" in err
    assert _log(guard)[-1]["decision"] == "unreadable-input"


def test_a_log_that_cannot_be_written_does_not_undo_a_refusal(guard, monkeypatch, capsys, tmp_path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(guard, "GUARD_LOG", blocker / "guard.log")  # its folder is a file: mkdir fails
    code, _, err = _run(guard, monkeypatch, capsys, "pre-tool-use", _call("jav-reviewer", "Write", file_path="x.py"))
    assert code == 2 and "could not be written" in err and "refused" in err


def test_the_doctors_static_checks_see_merge_ff_and_a_worktreeinclude(guard, monkeypatch, repo) -> None:
    monkeypatch.setattr(guard, "ROOT", repo)
    _git(repo, "config", "core.hooksPath", "scripts/githooks")
    _git(repo, "config", "merge.ff", "false")
    checks = dict((line.split(" ")[0] + " " + line.split(" ")[1], ok) for ok, line in guard.doctor_static())
    assert checks["merge.ff ="] and checks["core.hooksPath ="] and checks["no .worktreeinclude"]
    _git(repo, "config", "--unset", "merge.ff")
    (repo / ".worktreeinclude").write_text(".env\n", encoding="utf-8")
    checks = dict((line.split(" ")[0] + " " + line.split(" ")[1], ok) for ok, line in guard.doctor_static())
    assert not checks["merge.ff ="] and not checks["no .worktreeinclude"]


def test_the_doctor_accepts_the_main_checkouts_absolute_hooks_path_from_a_worktree(guard, monkeypatch, repo,
                                                                                    tmp_path) -> None:
    worktree = tmp_path / "proj_worktrees" / "dev"
    _git(repo, "worktree", "add", "-q", "-b", "dev-2", str(worktree))
    monkeypatch.setattr(guard, "ROOT", worktree)
    _git(repo, "config", "core.hooksPath", str(repo / "scripts" / "githooks"))  # as Claude Code rewrites it
    checks = dict((line.split(" ")[0] + " " + line.split(" ")[1], ok) for ok, line in guard.doctor_static())
    assert checks["core.hooksPath ="]
    _git(repo, "config", "core.hooksPath", str(tmp_path / "elsewhere"))
    checks = dict((line.split(" ")[0] + " " + line.split(" ")[1], ok) for ok, line in guard.doctor_static())
    assert not checks["core.hooksPath ="]


def test_an_unreadable_parallel_state_is_never_reset_by_the_doctor(guard, monkeypatch, capsys) -> None:
    monkeypatch.setattr(guard, "canary_check", lambda: (True, "refused and reported"))
    monkeypatch.setattr(guard, "doctor_static", lambda: [(True, "a")])
    guard.STATE.parent.mkdir(parents=True, exist_ok=True)
    guard.STATE.write_text("{not json", encoding="utf-8")
    assert guard.doctor(["--check"]) == 1
    assert "cannot be read" in capsys.readouterr().out
    assert guard.STATE.read_text(encoding="utf-8") == "{not json"  # left as it was, never "the mode is off"


def test_doctor_check_records_the_time_only_when_green(guard, monkeypatch, capsys) -> None:
    monkeypatch.setattr(guard, "canary_check", lambda: (True, "refused and reported"))
    monkeypatch.setattr(guard, "doctor_static", lambda: [(True, "a"), (False, "b")])
    assert guard.doctor(["--check"]) == 1 and not guard.STATE.exists()
    monkeypatch.setattr(guard, "doctor_static", lambda: [(True, "a"), (True, "b")])
    assert guard.doctor(["--check"]) == 0
    assert guard.doctor_fresh(json.loads(guard.STATE.read_text(encoding="utf-8")))
    capsys.readouterr()
