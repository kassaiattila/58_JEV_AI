"""281 (plan R, C6): the merge gate lets a branch into main only with a recorded PASS verdict on each required lens.

The repositories here are synthetic; the git hooks are the project's own (`scripts/githooks/`, through an absolute
`core.hooksPath`), run with this test's interpreter (`JAV_HOOK_PYTHON`). The verdict records and the reviewers'
transcripts are written the way `scripts/hooks/agent_guard.py` and Claude Code write them.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jav.devtools import merge_gate

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "scripts" / "githooks"
AT = "@"
CONFIG = {"lenses": {"required": ["rules", "tests", "failures"], "advisory": ["types", "comments"]},
          "max_runs_per_lens": 2, "since": None}


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["JAV_HOOK_PYTHON"] = Path(sys.executable).as_posix()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=_env())
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {proc.stdout}\n{proc.stderr}")
    return proc


def _sha(cwd: Path, rev: str) -> str:
    return _git(cwd, "rev-parse", rev).stdout.strip()


def _commit(cwd: Path, name: str, text: str, message: str) -> str:
    (cwd / name).write_text(text, encoding="utf-8")
    _git(cwd, "add", name)
    _git(cwd, "commit", "-q", "-m", message)
    return _sha(cwd, "HEAD")


@pytest.fixture()
def repo(tmp_path) -> Path:
    """main: a = 1, b = 2; stage-1: a = 2; side: b = 3 (conflicts with main). The gate's hooks are installed last, so
    building the history runs none of them."""
    main = tmp_path / "proj"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.email", "t" + AT + "example.com")
    _git(main, "config", "user.name", "Test")
    _commit(main, "a.py", "a = 1\n", "init")
    (main / "b.py").write_text("b = 1\n", encoding="utf-8")
    _git(main, "add", "b.py")
    _git(main, "commit", "-q", "-m", "chore: b (0)")
    _git(main, "switch", "-q", "-c", "stage-1")
    _commit(main, "a.py", "a = 2\n", "feat: a is two (1)")
    _git(main, "switch", "-q", "-c", "side", "main")
    _commit(main, "b.py", "b = 3\n", "feat: b is three (2)")
    _git(main, "switch", "-q", "main")
    _commit(main, "b.py", "b = 2\n", "feat: b is two (0)")
    _git(main, "config", "core.hooksPath", HOOKS.as_posix())
    _git(main, "config", "merge.ff", "false")
    return main


def _record(main: Path, sha: str, lens: str, *, verdict: str = "PASS", target: str = "main", run: int = 1,
            findings: list | None = None, agent: str = "r1", transcript: bool = True, agent_type: str = "jav-reviewer",
            other_report: bool = False, as_text: int = 0, transcript_agent: str | None = None) -> Path:
    """A verdict record as the role guard writes it, with the reviewer's transcript: the report handed back through
    SubagentHandback, or (`as_text`) a plain final message in that many text parts (the SubagentStop route)."""
    block = {"schema": "jav.review/2", "lens": lens, "scope": "stage", "target": target, "branch": "stage-1",
             "head_sha": sha, "verdict": verdict, "findings": findings or []}
    message = f"Reviewed through the {lens} lens.\n\n```json\n{json.dumps(block, indent=2)}\n```\n"
    folder = main / "runs" / "review" / sha[:12]
    folder.mkdir(parents=True, exist_ok=True)
    transcripts = main.parent / "transcripts"
    transcripts.mkdir(exist_ok=True)
    path = transcripts / f"agent-{agent}-{lens}-{run}.jsonl"
    if transcript:
        handed = message + ("tampered" if other_report else "")
        if as_text:
            cut = len(handed) // as_text
            pieces = [handed[i * cut:(i + 1) * cut if i < as_text - 1 else len(handed)] for i in range(as_text)]
            content = [{"type": "text", "text": piece} for piece in pieces]
        else:
            content = [{"type": "tool_use", "name": "SubagentHandback", "input": {"message": handed}}]
        who = transcript_agent or agent
        entries = [{"type": "user", "agentId": who, "message": {"role": "user", "content": "review"}},
                   {"type": "assistant", "agentId": who, "message": {"role": "assistant", "content": content}}]
        path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
        path.with_suffix(".meta.json").write_text(json.dumps({"agentType": agent_type}), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    record = {"schema": "jav.review-record/1", "lens": lens, "run": run, "head_sha": sha, "base_sha": None,
              "verdict": block, "agent_id": agent, "agent_type": "jav-reviewer", "session_id": "s1",
              "transcript_path": str(path), "recorded_at": "2026-11-28T12:00:00+00:00",
              "message_sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(), "hook_input_keys": []}
    target_file = folder / f"{lens}-{run}.json"
    target_file.write_text(json.dumps(record), encoding="utf-8")
    return target_file


def _pass_all(main: Path, sha: str, target: str = "main") -> None:
    for lens in CONFIG["lenses"]["required"]:
        _record(main, sha, lens, target=target)


def _merge(cwd: Path, branch: str, message: str, *extra: str) -> subprocess.CompletedProcess[str]:
    msg = cwd.parent / "merge-msg.txt"
    msg.write_text(message, encoding="utf-8")
    proc = _git(cwd, "merge", *extra, "-F", str(msg), branch, check=False)
    return proc


def _line(sha: str) -> str:
    return f"Review-Verdict: PASS {sha[:12]} (rules, tests, failures)"


def _abort(cwd: Path) -> None:
    _git(cwd, "merge", "--abort", check=False)


# --- the hooks, end to end ----------------------------------------------------------------------------------------

def test_a_merge_without_verdicts_is_refused(repo) -> None:
    head = _sha(repo, "main")
    proc = _merge(repo, "stage-1", "merge: stage 1 (1)\n")
    assert proc.returncode != 0
    assert "merge gate: the merge is refused" in proc.stderr and "no rules verdict" in proc.stderr
    _abort(repo)
    assert _sha(repo, "main") == head


def test_pass_on_each_required_lens_and_the_line_let_the_merge_through(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    proc = _merge(repo, "stage-1", f"merge: stage 1 (1)\n\n{_line(sha)}\n")
    assert proc.returncode == 0, proc.stderr
    parents = _git(repo, "log", "-1", "--format=%P").stdout.split()
    assert parents[1] == sha and len(parents) == 2


def test_pre_merge_commit_names_the_merged_branch_from_the_reflog_action(repo, monkeypatch) -> None:
    # git writes MERGE_HEAD only after pre-merge-commit: there `git merge` names what it merges in GIT_REFLOG_ACTION
    monkeypatch.setenv("GIT_REFLOG_ACTION", "merge stage-1")
    assert merge_gate.merge_heads(repo) == [_sha(repo, "stage-1")]
    assert merge_gate.hook_check(repo) == 1  # no verdicts: refused before the message step
    _pass_all(repo, _sha(repo, "stage-1"))
    assert merge_gate.hook_check(repo) == 0
    monkeypatch.setenv("GIT_REFLOG_ACTION", "merge no-such-branch")
    assert merge_gate.merge_heads(repo) == []  # left to commit-msg, which has MERGE_HEAD
    monkeypatch.setenv("GIT_REFLOG_ACTION", "pull origin main")
    assert merge_gate.merge_heads(repo) == []


def test_a_merge_message_without_the_verdict_line_is_refused(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    proc = _merge(repo, "stage-1", "merge: stage 1 (1)\n")
    assert proc.returncode != 0 and _line(sha) in proc.stderr
    _abort(repo)


def test_a_verdict_on_an_older_commit_does_not_count(repo) -> None:
    old = _sha(repo, "stage-1")
    _pass_all(repo, old)
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "switch", "-q", "stage-1")
    new = _commit(repo, "a.py", "a = 22\n", "fix: a (1)")
    _git(repo, "switch", "-q", "main")
    _git(repo, "config", "core.hooksPath", HOOKS.as_posix())
    proc = _merge(repo, "stage-1", f"merge: stage 1 (1)\n\n{_line(old)}\n")
    assert proc.returncode != 0 and f"no rules verdict on {new[:12]}" in proc.stderr
    _abort(repo)


def test_a_conflicted_merge_is_checked_when_it_is_committed(repo) -> None:
    proc = _merge(repo, "side", "merge: side (2)\n")
    assert proc.returncode != 0 and "CONFLICT" in proc.stdout
    (repo / "b.py").write_text("b = 23\n", encoding="utf-8")
    _git(repo, "add", "b.py")
    refused = _git(repo, "commit", "--no-edit", check=False)
    assert refused.returncode != 0 and "no rules verdict" in refused.stderr
    sha = _sha(repo, "side")
    _pass_all(repo, sha)
    message = repo.parent / "merge-msg.txt"
    message.write_text(f"merge: side (2)\n\n{_line(sha)}\n", encoding="utf-8")
    done = _git(repo, "commit", "-F", str(message), check=False)
    assert done.returncode == 0, done.stderr
    assert _git(repo, "log", "-1", "--format=%P").stdout.split()[1] == sha


def test_merging_main_into_a_branch_is_not_guarded(repo) -> None:
    _git(repo, "switch", "-q", "stage-1")
    proc = _merge(repo, "main", "merge: main into stage 1\n")
    assert proc.returncode == 0, proc.stderr


def test_an_octopus_merge_is_refused(repo) -> None:
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "switch", "-q", "-c", "other", "main~1")
    _commit(repo, "c.py", "c = 1\n", "feat: c (3)")
    _git(repo, "switch", "-q", "main")
    _git(repo, "config", "core.hooksPath", HOOKS.as_posix())
    for branch in ("stage-1", "other"):
        _pass_all(repo, _sha(repo, branch))
    proc = _git(repo, "merge", "-m", "merge: two at once", "stage-1", "other", check=False)
    assert proc.returncode != 0 and "octopus" in proc.stderr
    _abort(repo)


def test_a_merge_from_a_linked_worktree_finds_the_main_checkouts_verdicts(repo, tmp_path) -> None:
    _git(repo, "switch", "-q", "stage-1")
    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", str(worktree), "main")
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)  # the verdicts live in the main checkout's runs/review
    proc = _merge(worktree, "stage-1", f"merge: stage 1 (1)\n\n{_line(sha)}\n")
    assert proc.returncode == 0, proc.stderr


def test_the_hooks_find_the_main_checkouts_python_from_a_linked_worktree(repo, tmp_path) -> None:
    _git(repo, "switch", "-q", "stage-1")
    worktree = tmp_path / "wt2"
    _git(repo, "worktree", "add", "-q", str(worktree), "main")
    fake = repo / ".venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    env = _env()
    env.pop("JAV_HOOK_PYTHON")
    script = f'. "{(HOOKS / "hook-python.sh").as_posix()}"; printf "%s" "$py"'
    out = subprocess.run(["sh", "-c", script], cwd=worktree, capture_output=True, text=True, env=env)
    assert Path(out.stdout) == fake, out.stderr


# --- the verdicts -------------------------------------------------------------------------------------------------

def test_a_fail_counts_until_an_appeal_passes_within_the_run_cap(repo) -> None:
    sha = _sha(repo, "stage-1")
    finding = {"id": "F1", "severity": "blocking", "rule": "r", "where": "a.py:1", "evidence": "e", "fix": "f"}
    _pass_all(repo, sha)
    _record(repo, sha, "tests", verdict="FAIL", findings=[finding], run=1)
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "tests: FAIL" in result.problems[0] and "1 blocking" in result.problems[0]
    _record(repo, sha, "tests", run=2, agent="r2")  # the appeal: the later run counts
    assert merge_gate.evaluate(repo, sha, "main", CONFIG).ok
    _record(repo, sha, "tests", run=3, agent="r3")
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "ran 3 times" in result.problems[0]


def test_an_override_lets_an_unreviewed_commit_through_with_its_own_line(repo) -> None:
    sha = _sha(repo, "stage-1")
    with pytest.raises(merge_gate.GateError, match="DECISIONS"):
        merge_gate.record_override(repo, sha, "the owner said so", "x")
    with pytest.raises(merge_gate.GateError, match="reason"):
        merge_gate.record_override(repo, sha, "DECISIONS 281", " ")
    path = merge_gate.record_override(repo, sha, "DECISIONS 281", "a disputed blocking finding")
    assert json.loads(path.read_text(encoding="utf-8"))["head_sha"] == sha
    with pytest.raises(merge_gate.GateError, match="already recorded"):
        merge_gate.record_override(repo, sha, "DECISIONS 281", "again")
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert result.ok and merge_gate.verdict_line(result, CONFIG) == f"Review-Verdict: OVERRIDE {sha[:12]} (DECISIONS 281)"
    proc = _merge(repo, "stage-1", f"merge: stage 1 (1)\n\nReview-Verdict: OVERRIDE {sha[:12]} (DECISIONS 281)\n")
    assert proc.returncode == 0, proc.stderr


def test_a_verdict_for_another_target_does_not_count(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha, target="gate-281")
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "for a merge into 'gate-281'" in result.problems[0]


@pytest.mark.parametrize("kwargs, expected", [
    ({"transcript": False}, "transcript is missing"),
    ({"other_report": True}, "is not in its reviewer's transcript"),
    ({"agent_type": "general-purpose"}, "is not a jav-reviewer's"),
])
def test_a_record_that_does_not_match_its_reviewers_transcript_does_not_count(repo, kwargs, expected) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    _record(repo, sha, "rules", **kwargs)
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and expected in result.problems[0]
    assert merge_gate.evaluate(repo, sha, "main", CONFIG, transcripts=False).ok


def test_the_status_and_the_verdict_line(repo, monkeypatch, capsys) -> None:
    sha = _sha(repo, "stage-1")
    monkeypatch.chdir(repo)
    assert merge_gate.main(["verdict-line", "stage-1"]) == 1
    assert "no rules verdict" in capsys.readouterr().err
    _pass_all(repo, sha)
    _record(repo, sha, "types", verdict="FAIL", findings=[
        {"id": "T1", "severity": "minor", "rule": "r", "where": "a.py:1", "evidence": "e", "fix": "f"}])
    assert merge_gate.main(["verdict-line", "stage-1"]) == 0
    assert capsys.readouterr().out.strip() == _line(sha)
    assert merge_gate.main(["status", "stage-1"]) == 0
    out = capsys.readouterr().out
    assert "rules (required): PASS (run 1 of at most 2; 0 blocking, 0 major, 0 minor)" in out
    assert "types (advisory): FAIL" in out and "comments (advisory): no verdict" in out


# --- the parallel mode's stage branch -------------------------------------------------------------------------------

def _parallel(repo: Path, stage: str = "stage-1") -> None:
    state = repo / ".claude" / "parallel" / "state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"enabled": True, "stage_branch": stage}), encoding="utf-8")


def test_the_stage_branch_is_guarded_only_in_the_parallel_mode(repo) -> None:
    side = _sha(repo, "side")
    assert not merge_gate.gate_applies(repo, "stage-1", side)
    _parallel(repo)
    assert merge_gate.gate_applies(repo, "stage-1", side)
    assert not merge_gate.gate_applies(repo, "stage-1", _sha(repo, "main"))  # main merged in
    assert merge_gate.gate_applies(repo, "main", side)


def test_a_slice_merges_into_the_stage_branch_only_within_its_manifest(repo) -> None:
    _parallel(repo)
    side = _sha(repo, "side")
    assert "no slice manifest" in merge_gate.slice_scope_problems(repo, repo, "stage-1", side)[0]
    folder = repo / "runs" / "parallel" / "stage-1" / "slices"
    folder.mkdir(parents=True)
    manifest = {"schema": "jav.slice/2", "stage_branch": "stage-1", "slice": "S1", "touches": ["a.py"],
                "branch": "side"}
    (folder / "S1.json").write_text(json.dumps(manifest), encoding="utf-8")
    problems = merge_gate.slice_scope_problems(repo, repo, "stage-1", side)
    assert problems and "outside its manifest's touches: b.py" in problems[0]
    manifest["touches"] = ["*.py"]
    (folder / "S1.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert merge_gate.slice_scope_problems(repo, repo, "stage-1", side) == []


# --- the audit ----------------------------------------------------------------------------------------------------

def _reviewed_merge(repo: Path, branch: str) -> str:
    sha = _sha(repo, branch)
    _pass_all(repo, sha)
    proc = _merge(repo, branch, f"merge: {branch}\n\n{_line(sha)}\n")
    assert proc.returncode == 0, proc.stderr
    return sha


def test_the_audit_is_off_until_since_is_set(repo) -> None:
    result = merge_gate.audit(repo, CONFIG)
    assert result.ok and "not active" in result.summary


def test_the_audit_passes_reviewed_merges_and_finds_a_direct_commit(repo) -> None:
    since = _sha(repo, "main")
    _reviewed_merge(repo, "stage-1")
    config = dict(CONFIG, since=since)
    result = merge_gate.audit(repo, config)
    assert result.ok and "1 merge(s)" in result.summary
    _commit(repo, "c.py", "c = 1\n", "feat: straight onto main")
    result = merge_gate.audit(repo, config)
    assert not result.ok and "without a merge" in result.problems[0]


def test_the_audit_finds_a_cherry_pick_and_a_merge_without_its_line(repo) -> None:
    since = _sha(repo, "main")
    _git(repo, "cherry-pick", "side", check=False)  # conflicts with main's b = 2
    _git(repo, "cherry-pick", "--abort", check=False)
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "cherry-pick", "stage-1")
    _git(repo, "merge", "--no-ff", "-m", "merge: side without a review", "side", check=False)
    (repo / "b.py").write_text("b = 23\n", encoding="utf-8")
    _git(repo, "add", "b.py")
    _git(repo, "commit", "-q", "--no-edit")
    result = merge_gate.audit(repo, dict(CONFIG, since=since))
    kinds = " | ".join(result.problems)
    assert not result.ok and "without a merge" in kinds and "no `Review-Verdict` line" in kinds


def test_the_audit_checks_the_verdict_files_where_they_exist(repo) -> None:
    since = _sha(repo, "main")
    sha = _reviewed_merge(repo, "stage-1")
    (repo / "runs" / "review" / sha[:12] / "tests-1.json").unlink()
    result = merge_gate.audit(repo, dict(CONFIG, since=since))
    assert not result.ok and "no tests verdict" in result.problems[0]


def test_on_a_machine_without_verdict_files_the_audit_checks_the_lines_only(repo, tmp_path) -> None:
    since = _sha(repo, "main")
    _reviewed_merge(repo, "stage-1")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(repo), str(clone))
    result = merge_gate.audit(clone, dict(CONFIG, since=since), ref="origin/main")
    assert result.ok and "only the lines were checked" in result.summary


def test_the_audit_names_an_unknown_since_and_an_octopus_merge(repo) -> None:
    result = merge_gate.audit(repo, dict(CONFIG, since="no-such-commit"))
    assert not result.ok and "is not a commit" in result.problems[0]
    since = _sha(repo, "main")
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "switch", "-q", "-c", "other", "main~1")
    _commit(repo, "c.py", "c = 1\n", "feat: c (3)")
    _git(repo, "switch", "-q", "main")
    _git(repo, "merge", "-q", "-m", "merge: two at once", "stage-1", "other")
    result = merge_gate.audit(repo, dict(CONFIG, since=since))
    assert not result.ok and "an octopus merge" in result.problems[0]


def test_the_audit_finds_a_rewritten_history(repo) -> None:
    since = _sha(repo, "main")
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "reset", "-q", "--hard", "main~1")
    result = merge_gate.audit(repo, dict(CONFIG, since=since))
    assert not result.ok and "history was rewritten" in result.problems[0]


def test_a_push_of_main_is_refused_when_the_audit_fails(repo, monkeypatch) -> None:
    since = _sha(repo, "main")
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    head = _commit(repo, "c.py", "c = 1\n", "feat: straight onto main")
    monkeypatch.setattr(merge_gate, "load_config", lambda root, rev="HEAD": dict(CONFIG, since=since))
    other = f"refs/heads/stage-1 {_sha(repo, 'stage-1')} refs/heads/stage-1 {'0' * 40}"
    assert merge_gate.hook_pre_push(repo, [other]) == 0
    line = f"refs/heads/main {head} refs/heads/main {'0' * 40}"
    assert merge_gate.hook_pre_push(repo, [line, ""]) == 1


def test_the_command_line_reads_the_push_refs_from_stdin(repo, monkeypatch) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert merge_gate.main(["pre-push", "origin", "url"]) == 0


def _commit_rules(repo: Path, rules: dict, message: str = "chore: the gate's rules") -> None:
    (repo / "configs").mkdir(exist_ok=True)
    (repo / "configs" / "dev_gate.json").write_text(json.dumps(rules), encoding="utf-8")
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "add", "configs/dev_gate.json")
    _git(repo, "commit", "-q", "-m", message)


def test_the_pre_push_hook_hands_the_refs_to_the_data_guard_and_audits_main(repo, tmp_path) -> None:
    fake = tmp_path / "fake"  # a stand-in for the data guard's pre-push step: it records the refs it gets
    (fake / "jav" / "devtools").mkdir(parents=True)
    (fake / "jav" / "__init__.py").write_text("", encoding="utf-8")
    (fake / "jav" / "devtools" / "__init__.py").write_text("", encoding="utf-8")
    seen = tmp_path / "data-guard-refs.txt"
    (fake / "jav" / "devtools" / "data_guard.py").write_text(  # it refuses a push of an archive branch
        f"import sys\nrefs = sys.stdin.read()\nopen({str(seen)!r}, 'w', encoding='utf-8').write(refs)\n"
        "if 'refs/heads/archive' in refs:\n    print('data guard: refused', file=sys.stderr)\n    sys.exit(1)\n",
        encoding="utf-8")
    rules = json.loads((ROOT / "configs" / "dev_gate.json").read_text(encoding="utf-8"))
    _commit_rules(repo, dict(rules, since=_sha(repo, "main")))  # a direct commit on main after `since`
    env = dict(_env(), PYTHONPATH=str(fake))
    hook = (HOOKS / "pre-push").as_posix()

    def push(line: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["sh", hook, "origin", "https://example.invalid/repo.git"], cwd=repo, input=line + "\n",
                              capture_output=True, text=True, env=env)

    stage = f"refs/heads/stage-1 {_sha(repo, 'stage-1')} refs/heads/stage-1 {'0' * 40}"
    assert push(stage).returncode == 0
    assert seen.read_text(encoding="utf-8").strip() == stage
    main_line = f"refs/heads/main {_sha(repo, 'main')} refs/heads/main {'0' * 40}"
    refused = push(main_line)
    assert refused.returncode == 1 and "the push of main is refused" in refused.stderr
    assert "without a merge" in refused.stderr and seen.read_text(encoding="utf-8").strip() == main_line
    # the data guard's refusal stops the push on its own: the merge gate passes every branch but main
    archive = push(f"refs/heads/archive {_sha(repo, 'side')} refs/heads/archive {'0' * 40}")
    assert archive.returncode == 1 and "data guard: refused" in archive.stderr


def test_the_preflight_line_reports_the_audit_and_merge_ff(repo, monkeypatch) -> None:
    from jav.devtools import preflight

    monkeypatch.setattr(preflight, "PROJECT_ROOT", repo)
    since = _sha(repo, "main")
    monkeypatch.setattr(merge_gate, "load_config", lambda root, rev="HEAD": dict(CONFIG, since=since))
    ok, msg = preflight.merge_gate_status()
    assert ok and "0 merge(s)" in msg, msg
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _commit(repo, "c.py", "c = 1\n", "feat: straight onto main")
    ok, msg = preflight.merge_gate_status()
    assert not ok and "without a merge" in msg
    _git(repo, "config", "--unset", "merge.ff")
    ok, msg = preflight.merge_gate_status()
    assert not ok and msg.startswith("merge.ff is not false")

    def broken(root: Path) -> dict:
        raise merge_gate.GateError("no rules")

    monkeypatch.setattr(merge_gate, "load_config", broken)
    assert preflight.merge_gate_status() == (False, "cannot be checked (no rules)")  # never a green layer
    _git(repo, "config", "merge.ff", "false")
    monkeypatch.setattr(merge_gate, "load_config", lambda root, rev="HEAD": dict(CONFIG, since=None))
    ok, msg = preflight.merge_gate_status()
    assert not ok and "not active" in msg  # an audit layer that is off is not a green one


def test_a_fast_forward_candidate_still_meets_the_gate(repo) -> None:
    _git(repo, "config", "core.hooksPath", str(repo / "no-hooks"))
    _git(repo, "switch", "-q", "-c", "ff-1", "main")
    _commit(repo, "d.py", "d = 1\n", "feat: d (4)")
    _git(repo, "switch", "-q", "main")
    _git(repo, "config", "core.hooksPath", HOOKS.as_posix())
    head = _sha(repo, "main")
    proc = _merge(repo, "ff-1", "merge: ff 1 (4)\n")  # merge.ff false: a merge commit, so the hooks run
    assert proc.returncode != 0 and "no rules verdict" in proc.stderr
    _abort(repo)
    assert _sha(repo, "main") == head


@pytest.mark.parametrize("hook", ["pre-merge-commit", "pre-commit", "commit-msg"])
def test_each_merge_layer_refuses_on_its_own(repo, hook) -> None:
    sha = _sha(repo, "stage-1")
    env, args = _env(), []
    if hook == "pre-merge-commit":  # git names the merged branch here, MERGE_HEAD comes later
        env["GIT_REFLOG_ACTION"] = "merge stage-1"
    else:  # a merge being committed: with conflicts (pre-commit), or any merge's message (commit-msg)
        (repo / ".git" / "MERGE_HEAD").write_text(sha + "\n", encoding="utf-8")
    if hook == "commit-msg":  # a well-formed line that no recorded verdict backs
        message = repo.parent / "msg.txt"
        message.write_text(f"merge: stage 1 (1)\n\n{_line(sha)}\n", encoding="utf-8")
        args = [str(message)]
    proc = subprocess.run(["sh", (HOOKS / hook).as_posix(), *args], cwd=repo, capture_output=True, text=True, env=env)
    (repo / ".git" / "MERGE_HEAD").unlink(missing_ok=True)
    assert proc.returncode == 1 and "no rules verdict" in proc.stderr


def test_a_merge_pre_merge_commit_cannot_name_is_refused_by_commit_msg(repo) -> None:
    # git merge keeps a GIT_REFLOG_ACTION it inherits (git pull sets "pull ..."): pre-merge-commit then cannot name the
    # merged commit and lets it pass, so commit-msg, which has MERGE_HEAD, is the layer that refuses
    sha = _sha(repo, "stage-1")
    message = repo.parent / "merge-msg.txt"
    message.write_text(f"merge: pulled\n\n{_line(sha)}\n", encoding="utf-8")
    env = dict(_env(), GIT_REFLOG_ACTION="pull origin stage-1")
    proc = subprocess.run(["git", "merge", "-F", str(message), "stage-1"], cwd=repo, capture_output=True, text=True,
                          env=env)
    assert proc.returncode != 0 and "no rules verdict" in proc.stderr
    _abort(repo)


def test_a_merge_head_that_cannot_be_read_is_an_error(repo) -> None:
    (repo / ".git" / "MERGE_HEAD").mkdir()  # exists, but reading it fails
    try:
        with pytest.raises(merge_gate.GateError, match="MERGE_HEAD cannot be read"):
            merge_gate.merge_heads(repo)
    finally:
        (repo / ".git" / "MERGE_HEAD").rmdir()


@pytest.mark.parametrize("parts", [1, 2])
def test_a_verdict_from_a_plain_final_message_passes_the_transcript_check(repo, parts) -> None:
    sha = _sha(repo, "stage-1")
    for lens in CONFIG["lenses"]["required"]:
        _record(repo, sha, lens, as_text=parts)
    assert merge_gate.evaluate(repo, sha, "main", CONFIG).ok


def test_a_transcript_of_another_agent_does_not_count(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    _record(repo, sha, "rules", transcript_agent="someone-else")
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "belongs to another agent" in result.problems[0]


def test_an_invalid_verdict_record_does_not_count(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    path = repo / "runs" / "review" / sha[:12] / "rules-1.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    for broken in (dict(record, verdict=dict(record["verdict"], lens="tests")),  # a tests verdict filed as rules
                   dict(record, head_sha="0" * 40)):
        path.write_text(json.dumps(broken), encoding="utf-8")
        result = merge_gate.evaluate(repo, sha, "main", CONFIG)
        assert not result.ok and "not a valid verdict record" in result.problems[0]
    path.write_text("{not json", encoding="utf-8")
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "not a valid verdict record" in result.problems[0]


def test_a_slice_outside_its_manifest_is_refused_at_the_stage_branch(repo, monkeypatch) -> None:
    _parallel(repo)
    side = _sha(repo, "side")
    _pass_all(repo, side, target="stage-1")
    folder = repo / "runs" / "parallel" / "stage-1" / "slices"
    folder.mkdir(parents=True)
    manifest = {"schema": "jav.slice/2", "stage_branch": "stage-1", "slice": "S1", "touches": ["a.py"],
                "branch": "side"}
    (folder / "S1.json").write_text(json.dumps(manifest), encoding="utf-8")
    _git(repo, "switch", "-q", "stage-1")
    monkeypatch.setenv("GIT_REFLOG_ACTION", "merge side")
    assert merge_gate.hook_check(repo) == 1  # b.py is outside the slice's touches
    manifest["touches"] = ["*.py"]
    (folder / "S1.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert merge_gate.hook_check(repo) == 0


def test_the_gate_reads_its_rules_from_the_merging_branchs_last_commit(repo) -> None:
    rules = json.loads((ROOT / "configs" / "dev_gate.json").read_text(encoding="utf-8"))
    _commit_rules(repo, rules)
    loosened = dict(rules, lenses={"required": [], "advisory": []})
    (repo / "configs" / "dev_gate.json").write_text(json.dumps(loosened), encoding="utf-8")  # a merged branch's file
    assert merge_gate.load_config(repo)["lenses"]["required"] == rules["lenses"]["required"]
    _git(repo, "commit", "-q", "-am", "chore: no lenses")
    with pytest.raises(merge_gate.GateError, match="at least one lens"):
        merge_gate.load_config(repo)
    _commit_rules(repo, dict(rules, max_runs_per_lens=0), "chore: no runs")
    with pytest.raises(merge_gate.GateError, match="positive whole number"):
        merge_gate.load_config(repo)
    (repo / "configs" / "dev_gate.json").write_text("{not json", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "chore: broken rules")
    with pytest.raises(merge_gate.GateError, match="not valid JSON"):
        merge_gate.load_config(repo)
    with pytest.raises(merge_gate.GateError, match="not an object"):
        merge_gate.check_rules([rules])
    with pytest.raises(merge_gate.GateError, match="positive whole number"):
        merge_gate.check_rules(dict(rules, max_runs_per_lens=True))


def test_an_unreadable_parallel_state_is_an_error_not_the_mode_off(repo) -> None:
    state = repo / ".claude" / "parallel" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text("{not json", encoding="utf-8")
    with pytest.raises(merge_gate.GateError, match="cannot be read"):
        merge_gate.gate_applies(repo, "stage-1", _sha(repo, "side"))


def test_a_record_without_its_agents_description_or_agent_does_not_count(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    path = repo / "runs" / "review" / sha[:12] / "rules-1.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    Path(record["transcript_path"]).with_suffix(".meta.json").unlink()
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "is not a jav-reviewer's" in result.problems[0]
    path.write_text(json.dumps(dict(record, agent_id=None)), encoding="utf-8")
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "names no agent" in result.problems[0]


# --- the gate's follow-up round: no silent fallback ------------------------------------------------------------

def _started(main: Path, sha: str, lens: str, at: str) -> None:
    path = main / "runs" / "review" / sha[:12] / f"{lens}.started.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"started_at": at, "lens": lens, "head_sha": sha}) + "\n")


def test_a_later_run_without_a_record_leaves_no_earlier_pass_standing(repo) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)  # recorded at 12:00
    _started(repo, sha, "rules", "2026-11-28T11:30:00+00:00")  # the run that was recorded
    assert merge_gate.evaluate(repo, sha, "main", CONFIG).ok
    _started(repo, sha, "tests", "2026-11-28T12:30:00+00:00")  # stopped, or its record failed
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and len(result.problems) == 1
    assert "a later tests run" in result.problems[0] and "has no recorded verdict" in result.problems[0]
    assert merge_gate.evaluate(repo, sha, "main", CONFIG, transcripts=False).ok  # the audit of past merges
    _record(repo, sha, "tests", run=2)
    record = repo / "runs" / "review" / sha[:12] / "tests-2.json"
    data = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(json.dumps(dict(data, recorded_at="2026-11-28T12:40:00+00:00")), encoding="utf-8")
    assert merge_gate.evaluate(repo, sha, "main", CONFIG).ok  # the run again: its record is later than its start


@pytest.mark.parametrize("content, expected", [
    (b"{not json\n", "line 1 of the failures start file"),
    (b'{"lens": "failures"}\n', "line 1 of the failures start file"),
    (b"\xff\xfe broken\n", "the failures start file"),
    (None, "the failures start file"),  # a folder where the file should be: it cannot be read
])
def test_a_start_file_that_cannot_be_read_is_named(repo, content, expected) -> None:
    sha = _sha(repo, "stage-1")
    _pass_all(repo, sha)
    path = repo / "runs" / "review" / sha[:12] / "failures.started.jsonl"
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and len(result.problems) == 1
    assert expected in result.problems[0] and str(path) in result.problems[0] and "cannot be read" in result.problems[0]
    assert "a later" not in result.problems[0]  # no advice that a rerun could never follow


@pytest.mark.parametrize("content", [b"\xff\xfe a reason saved in another code page", None])
def test_an_override_that_cannot_be_read_is_named(repo, content) -> None:
    sha = _sha(repo, "stage-1")
    folder = repo / "runs" / "review" / sha[:12]
    folder.mkdir(parents=True)
    if content is None:
        (folder / "override.json").mkdir()
    else:
        (folder / "override.json").write_bytes(content)
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "the override" in result.problems[0] and "cannot be read" in result.problems[0]


def test_the_audit_names_a_merged_commits_override_that_cannot_be_read(repo) -> None:
    since = _sha(repo, "main")
    merged = _reviewed_merge(repo, "stage-1")
    assert merge_gate.audit(repo, dict(CONFIG, since=since)).ok
    (repo / "runs" / "review" / merged[:12] / "override.json").write_bytes(b"\xff\xfe saved in another code page")
    result = merge_gate.audit(repo, dict(CONFIG, since=since))
    assert not result.ok and any("the override" in p and "cannot be read" in p for p in result.problems)


def test_the_status_names_a_problem_that_belongs_to_no_lens(repo, monkeypatch, capsys) -> None:
    sha = _sha(repo, "stage-1")
    folder = repo / "runs" / "review" / sha[:12]
    folder.mkdir(parents=True)
    (folder / "override.json").write_text("{not json", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert merge_gate.main(["status", "stage-1"]) == 1
    out = capsys.readouterr().out
    assert "FAIL: 1 problem(s)" in out and "is not a valid override" in out


def _failing_git(fail: str, real=merge_gate.git_run):
    def run(root, *args):
        if fail in args:
            return subprocess.CompletedProcess(["git", *args], 128, "", f"fatal: {fail} broke")
        return real(root, *args)
    return run


@pytest.mark.parametrize("fail, expected", [("ls-tree", "cannot be looked up"), ("show", "cannot be read")])
def test_a_git_failure_reading_the_rules_stops_the_check(repo, monkeypatch, fail, expected) -> None:
    _commit_rules(repo, dict(CONFIG, max_runs_per_lens=1))
    monkeypatch.setattr(merge_gate, "git_run", _failing_git(fail))
    with pytest.raises(merge_gate.GateError, match=expected):
        merge_gate.load_config(repo)


def test_git_that_cannot_be_run_stops_the_check(repo, monkeypatch) -> None:
    def no_git(*_args, **_kwargs):
        raise FileNotFoundError("git")
    monkeypatch.setattr(merge_gate.subprocess, "run", no_git)
    with pytest.raises(merge_gate.GateError, match="git cannot be run"):
        merge_gate.load_config(repo)


@pytest.mark.parametrize("content", ["{not json", json.dumps({"schema": "jav.review-override/1", "head_sha": "0" * 40}),
                                     "[]"])
def test_a_damaged_override_is_named_never_read_as_none_or_as_one(repo, content) -> None:
    sha = _sha(repo, "stage-1")
    folder = repo / "runs" / "review" / sha[:12]
    folder.mkdir(parents=True)
    (folder / "override.json").write_text(content, encoding="utf-8")
    _pass_all(repo, sha)  # even with every lens passed: the file must be looked at
    result = merge_gate.evaluate(repo, sha, "main", CONFIG)
    assert not result.ok and "is not a valid override" in result.problems[0] and result.override is None
    with pytest.raises(merge_gate.GateError, match="is not a valid override"):
        merge_gate.record_override(repo, sha, "DECISIONS 281", "the owner decided")


def test_an_unreadable_slice_manifest_is_named(repo) -> None:
    _parallel(repo)
    folder = repo / "runs" / "parallel" / "stage-1" / "slices"
    folder.mkdir(parents=True)
    (folder / "S1.json").write_text("{not json", encoding="utf-8")
    problems = merge_gate.slice_scope_problems(repo, repo, "stage-1", _sha(repo, "side"))
    assert len(problems) == 1 and "S1.json cannot be read" in problems[0]
    (folder / "S1.json").write_text("[]", encoding="utf-8")
    assert "is not an object" in merge_gate.slice_scope_problems(repo, repo, "stage-1", _sha(repo, "side"))[0]


def test_the_rules_fall_back_to_the_own_checkout_only_where_the_commit_has_none(repo, tmp_path) -> None:
    own = merge_gate.load_config(repo)  # the test repository's commits have no rules file
    assert own == merge_gate.check_rules(json.loads((ROOT / "configs" / "dev_gate.json").read_text(encoding="utf-8")))
    with pytest.raises(merge_gate.GateError, match="is not a commit"):
        merge_gate.load_config(repo, "no-such-branch")
    outside = tmp_path / "not-a-repository"
    outside.mkdir()
    with pytest.raises(merge_gate.GateError, match="is not a commit"):
        merge_gate.load_config(outside)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _git(fresh, "init", "-q", "-b", "main")
    assert merge_gate.load_config(fresh) == own  # no commit yet
    rules = dict(CONFIG, max_runs_per_lens=1)
    _commit_rules(repo, rules)
    assert merge_gate.load_config(repo)["max_runs_per_lens"] == 1
    assert merge_gate.load_config(repo, _sha(repo, "stage-1"))["max_runs_per_lens"] == own["max_runs_per_lens"]


def test_a_push_of_main_is_audited_with_the_pushed_commits_rules(repo, capsys) -> None:
    _commit_rules(repo, dict(CONFIG, since=_sha(repo, "main")))
    _commit(repo, "c.py", "c = 1\n", "feat: straight onto main")
    head = _sha(repo, "main")
    _git(repo, "switch", "-q", "stage-1")  # the checked-out branch has no rules of its own: the audit would be off
    line = f"refs/heads/main {head} refs/heads/main {'0' * 40}"
    assert merge_gate.hook_pre_push(repo, [line]) == 1
    assert "without a merge" in capsys.readouterr().err


def test_a_push_with_the_audit_off_says_so(repo, capsys) -> None:
    _commit_rules(repo, dict(CONFIG, since=None))
    line = f"refs/heads/main {_sha(repo, 'main')} refs/heads/main {'0' * 40}"
    assert merge_gate.hook_pre_push(repo, [line]) == 0
    assert "the audit of main is off for this push" in capsys.readouterr().err
