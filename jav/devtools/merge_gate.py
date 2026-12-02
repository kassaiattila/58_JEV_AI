"""The merge gate (281, plan R, contract C6): code reaches `main` only after an independent, read-only review.

Plain-language summary: before a branch is merged into `main`, three read-only reviewers (the `jav-reviewer` helper
agent, one per lens: rules, tests, failures) look at its latest commit, and the role guard records each verdict. This
gate, run by git itself, lets the merge happen only when each required lens's latest verdict on that very commit is
PASS, within the run cap, or the owner decided an override. Because one git hook alone can be bypassed, the gate has
layers, and an audit of `main`'s history finds anything that went around them.

The layers (installed by `python -m jav.cli hooks-install`, `scripts/githooks/`):

- `git config merge.ff false`: no fast-forward merge, during which no hook runs;
- `pre-merge-commit` → `check`: the ordinary merge (git has not written `MERGE_HEAD` yet; the merged names come from
  `GIT_REFLOG_ACTION`);
- `pre-commit` → `check` while `MERGE_HEAD` exists: a merge with conflicts, where git skips `pre-merge-commit`;
- `commit-msg` → `commit-msg`: for every merge, with or without conflicts, the whole check again with `MERGE_HEAD` in
  place, and the message's `Review-Verdict` line of the merged commit;
- `pre-push` → `pre-push`, and `preflight` → `audit`: every first-parent commit of `main` since `since`
  (`configs/dev_gate.json`) is a two-parent merge whose message names its merged commit in a `Review-Verdict` line;
  where the verdict files exist, they are checked too. A cherry-pick, a rebase, a reset or a direct commit shows up.

Which merges it guards: every merge into `main`; while the parallel mode is on (`.claude/parallel/state.json`), a merge
into its stage branch too, where the merged branch must also stay within its slice manifest's `touches`. A merge of
`main` into a branch is let through; an octopus merge is refused.

Subcommands: `status <branch> [--target T]`, `verdict-line <branch> [--target T]`, `check`, `commit-msg <file>`,
`audit [--ref R]`, `pre-push <remote>` (the refs on stdin), `override --sha S --decision "DECISIONS NNN" --reason R`
(only after the owner's explicit decision; it goes into the handoff).

Standard library only, so the git hooks can run it as a plain script; the verdict files live in the main checkout's
`runs/review/<sha12>/` (found through git's common directory), written by `scripts/hooks/agent_guard.py`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path

PROTECTED = "main"
RECORD_SCHEMA = "jav.review-record/1"
OVERRIDE_SCHEMA = "jav.review-override/1"
REVIEWER = "jav-reviewer"
HANDBACK = "SubagentHandback"
ZERO_SHA = "0" * 40
OWN_ROOT = Path(__file__).resolve().parents[2]  # the checkout this file belongs to
VERDICT_LINE = re.compile(r"^Review-Verdict: (PASS|OVERRIDE) ([0-9a-f]{12}) \(([^)\n]*)\)[ \t]*$", re.MULTILINE)


class GateError(RuntimeError):
    """A git command failed, or a branch or commit does not resolve."""


# --- git and places -------------------------------------------------------------------------------------------------

def git_run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """One git command and its whole result; git that cannot be run at all is a `GateError`."""
    try:
        return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=root, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except OSError as exc:
        raise GateError(f"git cannot be run ({exc})") from exc


def git(root: Path, *args: str, check: bool = True) -> str:
    proc = git_run(root, *args)
    if check and proc.returncode != 0:
        raise GateError(f"git {' '.join(args[:3])}: {proc.stderr.strip()}")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def toplevel(cwd: Path) -> Path:
    return Path(git(cwd, "rev-parse", "--show-toplevel"))


def main_checkout(root: Path) -> Path:
    """The folder of the shared git directory: the main checkout, also from a linked worktree. `data_guard` has its
    own copy (`_main_checkout`, None outside a `.git` folder) because this module stays standard library only, so the
    git hooks can run it as a plain script without the project's packages."""
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common.parent if common.name == ".git" else common


def resolve(root: Path, rev: str) -> str:
    sha = git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", check=False)
    if not sha:
        raise GateError(f"{rev!r} is not a commit in this repository")
    return sha


def load_config(root: Path, rev: str = "HEAD") -> dict:
    """The gate's rules: `configs/dev_gate.json` of a commit (`rev`; the merging branch's last commit, `HEAD`, by
    default), never the working tree, which during a merge already holds the merged branch's files, so a branch cannot
    loosen its own gate. Only where that commit has no such file, or there is no commit yet, this file's own
    checkout's; any other git failure stops the check (`GateError`). Checked by `check_rules`."""
    spec = f"{rev}:configs/dev_gate.json"
    has_commit = git_run(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}").returncode == 0
    if not has_commit and (rev != "HEAD" or git_run(root, "rev-parse", "--git-dir").returncode != 0):
        raise GateError(f"{rev!r} is not a commit of a git repository in {root}, so the gate's rules cannot be read")
    listed = git_run(root, "ls-tree", rev, "--", "configs/dev_gate.json") if has_commit else None
    if listed is not None and listed.returncode != 0:
        raise GateError(f"{spec} cannot be looked up: {listed.stderr.strip()}")
    if listed is not None and listed.stdout.strip():
        shown = git_run(root, "show", spec)
        if shown.returncode != 0:
            raise GateError(f"{spec} cannot be read: {shown.stderr.strip()}")
        text, where = shown.stdout, spec
    else:
        path = OWN_ROOT / "configs" / "dev_gate.json"
        try:
            text, where = path.read_text(encoding="utf-8"), str(path)
        except OSError as exc:
            raise GateError(f"no configs/dev_gate.json: the gate's rules are missing ({exc})") from exc
    try:
        config = json.loads(text)
    except ValueError as exc:
        raise GateError(f"{where} is not valid JSON ({exc})") from exc
    return check_rules(config, where)


def check_rules(config: object, where: str = "configs/dev_gate.json") -> dict:
    """The rules the gate cannot do without, refused when missing: no required lens would pass every merge."""
    if not isinstance(config, dict):
        raise GateError(f"{where} is not an object")
    required = (config.get("lenses") or {}).get("required")
    if not isinstance(required, list) or not required or not all(isinstance(x, str) and x for x in required):
        raise GateError(f"{where}: lenses.required must name at least one lens")
    cap = config.get("max_runs_per_lens")
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise GateError(f"{where}: max_runs_per_lens must be a positive whole number")
    return config


def parallel_state(root: Path) -> dict:
    """The parallel mode's state; empty when the file does not exist. A file that exists but cannot be read is an
    error, never "the mode is off", which would stop guarding the stage branch."""
    path = root / ".claude" / "parallel" / "state.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError(f"the parallel mode's state {path} cannot be read ({exc})") from exc
    if not isinstance(data, dict):
        raise GateError(f"the parallel mode's state {path} is not an object")
    return data


def merge_heads(root: Path) -> list[str]:
    """The commits being merged: `MERGE_HEAD` (one line each). git writes it only after `pre-merge-commit` has run, so
    there the names `git merge` sets in `GIT_REFLOG_ACTION` ("merge <name>...") stand in; a name that does not resolve
    leaves the check to `commit-msg`, which runs with `MERGE_HEAD` in place. Empty when no merge is in progress."""
    path = Path(git(root, "rev-parse", "--git-path", "MERGE_HEAD"))
    path = path if path.is_absolute() else root / path
    try:
        heads = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except FileNotFoundError:
        heads = []
    except OSError as exc:  # a MERGE_HEAD that exists but cannot be read is never "no merge in progress"
        raise GateError(f"MERGE_HEAD cannot be read ({exc})") from exc
    if heads:
        return heads
    words = os.environ.get("GIT_REFLOG_ACTION", "").split()
    if len(words) < 2 or words[0] != "merge":
        return []
    shas = [git(root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", check=False) for name in words[1:]]
    return shas if all(shas) else []


def current_branch(root: Path) -> str:
    return git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False)


def required_lenses(config: dict) -> list[str]:
    return list(check_rules(config)["lenses"]["required"])


# --- verdicts -------------------------------------------------------------------------------------------------------

@dataclass
class LensResult:
    lens: str
    runs: int = 0
    record: dict | None = None
    problem: str | None = None


@dataclass
class Evaluation:
    sha: str
    target: str
    lenses: list[LensResult] = field(default_factory=list)
    override: dict | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _text_digest(text: str) -> str:
    """The sha256 of a report's text, as the role guard records it (`message_sha256`); not a file digest. Its own copy
    of `jav.core.digest.text_sha256`, since this module stays on the standard library (the git hooks run it)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run_number(path: Path) -> int:
    try:
        return int(path.stem.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0


def lens_records(folder: Path, lens: str) -> list[dict]:
    """The recorded runs of one lens on one commit, in run order."""
    out = []
    for path in sorted(folder.glob(f"{lens}-*.json"), key=_run_number):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {"schema": None, "_path": str(path)}
        out.append(data)
    return out


def load_override(folder: Path, sha: str) -> dict | None:
    """The owner's override of `sha`, or None when none is recorded. A file that exists but is not a valid override of
    this commit stops the check (`GateError`): it is never read as no override, nor as one."""
    path = folder / "override.json"
    text = _read_text(path, "the override")
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("schema") == OVERRIDE_SCHEMA and data.get("head_sha") == sha:
        return data
    raise GateError(f"the override {path} is not a valid override of {sha[:12]}: look at it, move it aside, and record "
                    "the owner's override again if there is one")


def _read_text(path: Path, what: str) -> str | None:
    """A file the role guard or the owner wrote, as UTF-8 text; None when it does not exist. A file that cannot be read
    or is not UTF-8 (a hand edit saved in another code page, say) is a `GateError` that names it."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise GateError(f"{what} {path} cannot be read ({exc}): look at it and move it aside") from exc


def reviewer_starts(folder: Path, lens: str) -> list[str]:
    """When a `lens` run on this commit was started (the role guard writes `<lens>.started.jsonl` when the lead starts
    a reviewer whose task names the lens and the head SHA), oldest first. A file or a line that cannot be read is a
    `GateError` that names the file: no later record could ever clear a start at an unknown time."""
    path = folder / f"{lens}.started.jsonl"
    text = _read_text(path, f"the {lens} start file")
    out = []
    for number, line in enumerate((text or "").splitlines(), start=1):
        try:
            out.append(str(json.loads(line)["started_at"]))
        except (ValueError, KeyError, TypeError) as exc:
            raise GateError(f"line {number} of the {lens} start file {path} cannot be read ({exc!r}): look at it and "
                            "move it aside, then run the lens again") from exc
    return sorted(out)


def _report_texts(entry: dict) -> list[str]:
    """The texts an assistant entry of a transcript could have handed back: a SubagentHandback message, each text part,
    and the parts joined."""
    message = entry.get("message")
    if entry.get("type") != "assistant" or not isinstance(message, dict):
        return []
    parts = message.get("content")
    if not isinstance(parts, list):
        return [parts] if isinstance(parts, str) else []
    texts, plain = [], []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "tool_use" and part.get("name") == HANDBACK:
            text = (part.get("input") or {}).get("message")
            if isinstance(text, str):
                texts.append(text)
        elif part.get("type") == "text" and isinstance(part.get("text"), str):
            plain.append(part["text"])
    texts += plain
    if len(plain) > 1:
        texts += ["".join(plain), "\n".join(plain), "\n\n".join(plain)]
    return texts


def transcript_problem(record: dict) -> str | None:
    """Whether the record's report is really in the reviewer's own transcript: the same agent, a `jav-reviewer`, and
    a handed-back report with the recorded hash."""
    lens = record.get("lens")
    raw = record.get("transcript_path")
    path = Path(str(raw)) if raw else None
    if path is None or not path.is_file():
        return f"the {lens} reviewer's transcript is missing ({raw}): run the lens again"
    want, agent = record.get("message_sha256"), record.get("agent_id")
    if not agent or not want:
        return f"the {lens} record names no agent or report hash: run the lens again"
    meta = path.with_suffix(".meta.json")  # Claude Code's description of the helper agent, beside its transcript
    try:
        agent_type = json.loads(meta.read_text(encoding="utf-8")).get("agentType")
    except (OSError, ValueError, AttributeError):
        agent_type = None
    if agent_type != REVIEWER:
        return f"the {lens} transcript is not a {REVIEWER}'s ({agent_type!r}, from {meta.name})"
    agent_seen = report_seen = False
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            agent_seen = agent_seen or entry.get("agentId") == agent
            report_seen = report_seen or any(_text_digest(t) == want for t in _report_texts(entry))
    if not agent_seen:
        return f"the {lens} transcript belongs to another agent than the recorded {agent!r}"
    if not report_seen:
        return f"the {lens} verdict's report is not in its reviewer's transcript: the record does not match the review"
    return None


def evaluate(main: Path, sha: str, target: str, config: dict, *, transcripts: bool = True) -> Evaluation:
    """Whether `sha` may be merged into `target`: an override, or each required lens's latest run PASS, for this commit
    and this target, within the run cap (and, at merge time, found in its reviewer's transcript)."""
    result = Evaluation(sha=sha, target=target)
    folder = main / "runs" / "review" / sha[:12]
    try:
        result.override = load_override(folder, sha)
    except GateError as exc:
        result.problems.append(str(exc))
        return result
    if result.override is not None:
        return result
    cap = int(check_rules(config)["max_runs_per_lens"])
    for lens in required_lenses(config):
        runs = lens_records(folder, lens)
        lens_result = LensResult(lens=lens, runs=len(runs), record=runs[-1] if runs else None)
        result.lenses.append(lens_result)
        latest = lens_result.record
        verdict = (latest or {}).get("verdict") or {}
        if latest is None:
            lens_result.problem = f"no {lens} verdict on {sha[:12]}: run the jav-review-gate skill"
        elif len(runs) > cap:
            lens_result.problem = (f"{lens} ran {len(runs)} times on {sha[:12]} (at most {cap}): only an override "
                                   "decided by the owner lets it through")
        elif latest.get("schema") != RECORD_SCHEMA or latest.get("head_sha") != sha or verdict.get("lens") != lens:
            lens_result.problem = f"the {lens} record of {sha[:12]} is not a valid verdict record"
        elif verdict.get("target") != target:
            lens_result.problem = f"the {lens} verdict is for a merge into {verdict.get('target')!r}, not {target!r}"
        elif verdict.get("verdict") != "PASS":
            counts = _severity_counts(verdict)
            lens_result.problem = f"{lens}: FAIL on {sha[:12]} ({counts}); fix and review the new commit, or appeal"
        elif transcripts:
            lens_result.problem = _later_start_problem(folder, lens, sha, latest) or transcript_problem(latest)
        if lens_result.problem:
            result.problems.append(lens_result.problem)
    return result


def _later_start_problem(folder: Path, lens: str, sha: str, latest: dict) -> str | None:
    """A start of `lens` later than its latest record: the run was stopped, still runs, or its record failed."""
    try:
        starts = reviewer_starts(folder, lens)
    except GateError as exc:
        return str(exc)
    later = [t for t in starts if t > str(latest.get("recorded_at") or "")]
    if not later:
        return None
    return (f"a later {lens} run on {sha[:12]} (started {later[-1]}) has no recorded verdict: wait for it, or run the "
            "lens again (a stopped run or a failed record counts)")


def _severity_counts(verdict: dict) -> str:
    findings = [f for f in verdict.get("findings") or [] if isinstance(f, dict)]
    return ", ".join(f"{sum(1 for f in findings if f.get('severity') == s)} {s}" for s in ("blocking", "major", "minor"))


def verdict_line(evaluation: Evaluation, config: dict) -> str:
    if evaluation.override is not None:
        return f"Review-Verdict: OVERRIDE {evaluation.sha[:12]} ({evaluation.override.get('decision')})"
    return f"Review-Verdict: PASS {evaluation.sha[:12]} ({', '.join(required_lenses(config))})"


# --- which merges, and the slice scope ------------------------------------------------------------------------------

def gate_applies(root: Path, target: str, source: str) -> bool:
    """A merge into `main`, or into the parallel mode's stage branch (except `main` merged into it)."""
    if target == PROTECTED:
        return True
    state = parallel_state(root)
    if state.get("enabled") and target and target == state.get("stage_branch"):
        is_main = subprocess.run(["git", "merge-base", "--is-ancestor", source, PROTECTED], cwd=root,
                                 capture_output=True).returncode == 0
        return not is_main
    return False


def slice_scope_problems(main: Path, root: Path, stage_branch: str, source: str) -> list[str]:
    """A merge into the stage branch brings one issued slice whose changes stay within its manifest's `touches`."""
    folder = main / "runs" / "parallel" / stage_branch / "slices"
    for path in sorted(folder.glob("*.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return [f"the slice manifest {path} cannot be read ({exc}); it may be the one of {source[:12]}: fix it "
                    "before a slice merges"]
        if not isinstance(manifest, dict):
            return [f"the slice manifest {path} is not an object: fix it before a slice merges"]
        branch = manifest.get("branch")
        if not branch or git(root, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}", check=False) != source:
            continue
        touches = list(manifest.get("touches") or [])
        names = git(root, "diff", "--name-only", f"{stage_branch}...{source}").splitlines()
        outside = [n for n in names if n and not any(fnmatchcase(n, p) for p in touches)]
        if outside:
            return [f"slice {manifest.get('slice')} changes files outside its manifest's touches: {', '.join(outside)}"]
        return []
    return [f"no slice manifest names a branch at {source[:12]}: while the parallel mode is on, only an issued slice "
            f"merges into {stage_branch}"]


# --- hooks ----------------------------------------------------------------------------------------------------------

def _merge_in_progress(root: Path) -> tuple[str, str] | None | str:
    """(target, source) of a guarded merge; None when nothing is guarded; a refusal text for an octopus merge."""
    heads = merge_heads(root)
    if not heads:
        return None
    if len(heads) > 1:
        return "an octopus merge (several branches at once) is refused: merge one branch at a time"
    target = current_branch(root)
    return (target, heads[0]) if gate_applies(root, target, heads[0]) else None


def _gate_problems(root: Path, target: str, source: str, config: dict) -> tuple[Evaluation, list[str]]:
    main = main_checkout(root)
    evaluation = evaluate(main, source, target, config)
    problems = list(evaluation.problems)
    state = parallel_state(root)
    if target != PROTECTED and state.get("enabled") and target == state.get("stage_branch"):
        problems += slice_scope_problems(main, root, target, source)
    return evaluation, problems


def hook_check(root: Path) -> int:
    """`pre-merge-commit`, and `pre-commit` while a merge with conflicts is committed."""
    merge = _merge_in_progress(root)
    if merge is None:
        return 0
    if isinstance(merge, str):
        return _refuse([merge])
    _evaluation, problems = _gate_problems(root, *merge, load_config(root))
    return _refuse(problems) if problems else 0


def hook_commit_msg(root: Path, message_file: str) -> int:
    """`commit-msg` of a merge (git runs it with and without conflicts, `MERGE_HEAD` in place): the whole check again,
    and the message's `Review-Verdict` line of the merged commit."""
    merge = _merge_in_progress(root)
    if merge is None:
        return 0
    if isinstance(merge, str):
        return _refuse([merge])
    config = load_config(root)
    evaluation, problems = _gate_problems(root, *merge, config)
    if not problems:
        path = Path(message_file)
        path = path if path.is_absolute() else root / path
        text = path.read_text(encoding="utf-8", errors="replace")
        expected = verdict_line(evaluation, config)
        if expected not in [m.group(0).rstrip() for m in VERDICT_LINE.finditer(text)]:
            problems.append(f"the merge message lacks the line `{expected}` (python -m jav.devtools.merge_gate "
                            "verdict-line <branch>)")
    return _refuse(problems) if problems else 0


def _refuse(problems: list[str]) -> int:
    print("merge gate: the merge is refused", file=sys.stderr)
    for i, problem in enumerate(problems, start=1):
        print(f"  {i}. {problem}", file=sys.stderr)
    print("  The review procedure: .claude/skills/jav-review-gate/SKILL.md. Bypassing the hook (--no-verify) is "
          "forbidden.", file=sys.stderr)
    return 1


# --- audit ----------------------------------------------------------------------------------------------------------

@dataclass
class Audit:
    ok: bool
    summary: str
    problems: list[str] = field(default_factory=list)
    active: bool = True  # False while `since` is unset: the audit layer is off


def audit(root: Path, config: dict, ref: str = PROTECTED, since: str | None = None) -> Audit:
    """`main`'s first-parent history since `since`: two-parent merges, each with the `Review-Verdict` line of its
    merged commit; the verdict files too where this machine has them."""
    since = since or config.get("since")
    if not since:
        return Audit(True, "not active: `since` is not set in configs/dev_gate.json", active=False)
    try:
        since_sha, head = resolve(root, since), resolve(root, ref)
    except GateError as exc:
        return Audit(False, str(exc), [str(exc)])
    if subprocess.run(["git", "merge-base", "--is-ancestor", since_sha, head], cwd=root,
                      capture_output=True).returncode != 0:
        problem = f"{ref}'s history was rewritten: `since` {since_sha[:12]} is not in it"
        return Audit(False, problem, [problem])
    main = main_checkout(root)
    has_verdicts = (main / "runs" / "review").is_dir()
    lines = git(root, "rev-list", "--first-parent", "--parents", f"{since_sha}..{head}").splitlines()
    problems: list[str] = []
    for line in lines:
        sha, *parents = line.split()
        subject = git(root, "log", "-1", "--format=%s", sha)
        if len(parents) == 1:
            problems.append(f"{sha[:12]} {subject!r}: a commit on {ref} without a merge (a direct commit, a "
                            "cherry-pick or a rebase)")
            continue
        if len(parents) > 2:
            problems.append(f"{sha[:12]}: an octopus merge")
            continue
        merged = parents[1]
        body = git(root, "log", "-1", "--format=%B", sha)
        found = [m for m in VERDICT_LINE.finditer(body) if m.group(2) == merged[:12]]
        if not found:
            problems.append(f"{sha[:12]} {subject!r}: no `Review-Verdict` line for the merged {merged[:12]}")
            continue
        if has_verdicts:
            evaluation = evaluate(main, merged, PROTECTED, config, transcripts=False)
            problems += [f"{sha[:12]}: {p}" for p in evaluation.problems]
    where = "" if has_verdicts else "; the verdict files are not on this machine, only the lines were checked"
    summary = f"{len(lines)} merge(s) on {ref} since {since_sha[:12]}, {len(problems)} problem(s){where}"
    return Audit(not problems, summary, problems)


def hook_pre_push(root: Path, ref_lines: list[str]) -> int:
    """Before a push of `main`: the audit of the commit that is pushed, with that commit's own rules. An audit that is
    off (no `since`) is named, not passed in silence."""
    for parts in (line.split() for line in ref_lines):
        if len(parts) != 4 or parts[2] != f"refs/heads/{PROTECTED}" or parts[1] == ZERO_SHA:
            continue
        result = audit(root, load_config(root, parts[1]), ref=parts[1])
        if not result.active:
            print(f"merge gate: the audit of {PROTECTED} is off for this push - {result.summary}", file=sys.stderr)
            continue
        if not result.ok:
            print(f"merge gate: the push of {PROTECTED} is refused - {result.summary}", file=sys.stderr)
            for i, problem in enumerate(result.problems, start=1):
                print(f"  {i}. {problem}", file=sys.stderr)
            return 1
    return 0


# --- override -------------------------------------------------------------------------------------------------------

def record_override(root: Path, sha: str, decision: str, reason: str) -> Path:
    if not re.match(r"^DECISIONS \S", decision or ""):
        raise GateError("--decision names the owner's decision: \"DECISIONS NNN\"")
    if not (reason or "").strip():
        raise GateError("--reason is required")
    full = resolve(root, sha)
    folder = main_checkout(root) / "runs" / "review" / full[:12]
    target = folder / "override.json"
    if target.exists():
        load_override(folder, full)  # a damaged file says so here, instead of passing for a recorded override
        raise GateError(f"an override of {full[:12]} is already recorded: {target}")
    folder.mkdir(parents=True, exist_ok=True)
    record = {"schema": OVERRIDE_SCHEMA, "head_sha": full, "decision": decision, "reason": reason.strip(),
              "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "by": git(root, "config", "user.name", check=False)}
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


# --- status ---------------------------------------------------------------------------------------------------------

def status_text(root: Path, branch: str, target: str) -> tuple[bool, str]:
    config = load_config(root)
    sha = resolve(root, branch)
    main = main_checkout(root)
    evaluation = evaluate(main, sha, target, config)
    lines = [f"merge gate: {branch} @ {sha[:12]} into {target}"]
    if evaluation.override is not None:
        lines.append(f"  override: {evaluation.override.get('decision')} - {evaluation.override.get('reason')}")
    cap = int(check_rules(config)["max_runs_per_lens"])
    folder = main / "runs" / "review" / sha[:12]
    advisory = list((config.get("lenses") or {}).get("advisory") or [])
    for item in evaluation.lenses + [LensResult(lens=a) for a in advisory]:
        runs = lens_records(folder, item.lens) if item.record is None else []
        record = item.record or (runs[-1] if runs else None)
        count = item.runs or len(runs)
        kind = "required" if item.lens in required_lenses(config) else "advisory"
        if record is None:
            lines.append(f"  {item.lens} ({kind}): no verdict")
            continue
        verdict = record.get("verdict") or {}
        state = f"{verdict.get('verdict')} (run {count} of at most {cap}; {_severity_counts(verdict)})"
        lines.append(f"  {item.lens} ({kind}): {state}" + (f" - {item.problem}" if item.problem else ""))
    lines.append(("  PASS: " + verdict_line(evaluation, config)) if evaluation.ok
                 else f"  FAIL: {len(evaluation.problems)} problem(s)")
    shown = {item.problem for item in evaluation.lenses}
    lines += [f"  - {p}" for p in evaluation.problems if p not in shown]  # one that belongs to no lens: a damaged override
    return evaluation.ok, "\n".join(lines)


# --- command line ---------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows cp1250 trap: the gate's output is UTF-8
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except ValueError:  # a redirected or closed stream
                pass
    parser = argparse.ArgumentParser(prog="merge_gate", description="The merge gate (plan R, C6).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "verdict-line"):
        p = sub.add_parser(name)
        p.add_argument("branch")
        p.add_argument("--target", default=PROTECTED)
    sub.add_parser("check")
    p = sub.add_parser("commit-msg")
    p.add_argument("message_file")
    p = sub.add_parser("audit")
    p.add_argument("--ref", default=PROTECTED)
    p.add_argument("--since", default=None)
    p = sub.add_parser("pre-push")
    p.add_argument("remote", nargs="?", default="origin")
    p.add_argument("url", nargs="?", default="")
    p = sub.add_parser("override")
    p.add_argument("--sha", required=True)
    p.add_argument("--decision", required=True)
    p.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    try:
        root = toplevel(Path.cwd())
        if args.command == "status":
            ok, text = status_text(root, args.branch, args.target)
            print(text)
            return 0 if ok else 1
        if args.command == "verdict-line":
            config = load_config(root)
            evaluation = evaluate(main_checkout(root), resolve(root, args.branch), args.target, config)
            if not evaluation.ok:
                return _refuse(evaluation.problems)
            print(verdict_line(evaluation, config))
            return 0
        if args.command == "check":
            return hook_check(root)
        if args.command == "commit-msg":
            return hook_commit_msg(root, args.message_file)
        if args.command == "audit":
            result = audit(root, load_config(root), ref=args.ref, since=args.since)
            print(f"merge gate audit: {result.summary}")
            for i, problem in enumerate(result.problems, start=1):
                print(f"  {i}. {problem}")
            return 0 if result.ok else 1
        if args.command == "pre-push":
            return hook_pre_push(root, sys.stdin.read().splitlines())
        path = record_override(root, args.sha, args.decision, args.reason)
        print(f"override recorded: {path} (name it in the handoff)")
        return 0
    except GateError as exc:
        print(f"merge gate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["Audit", "Evaluation", "GateError", "LensResult", "audit", "check_rules", "evaluate", "gate_applies",
           "hook_check", "load_config", "parallel_state",
           "hook_commit_msg", "hook_pre_push", "main", "main_checkout", "merge_heads", "record_override",
           "slice_scope_problems",
           "status_text", "transcript_problem", "verdict_line"]
