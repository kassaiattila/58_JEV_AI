"""The role guard of a Claude Code session (281, plan R, contracts C1, C5 and C10).

Plain-language summary: the lead session may hand work to helper agents. This script, run by Claude Code's own hooks,
makes each helper keep to its role. A reviewer may only read and run a short list of read-only commands; any other
helper may not write into the repository or its worktrees. When a reviewer finishes, the script itself records its
verdict, so the author of the code never writes the verdict that lets the code through. `doctor` proves that the
guard really runs: a hook that is not registered, or a missing interpreter, would otherwise fail silently.

The parallel mode was rolled back after its pilot: the implementer's definition (`.claude/agents/jav-implementer.md`),
its skill and the `worktree.baseRef` setting are removed. Its part of the guard stays, dormant: `on` refuses while the
definition is absent, so the lead never starts an implementer (DEVELOPMENT §4.2 says how to restore it).

Subcommands (the hooks are registered in `.claude/settings.json`, through `scripts/hooks/run_hook.sh`):

- `pre-tool-use` (PreToolUse: Edit, Write, NotebookEdit, Bash, PowerShell, Agent, SubagentHandback) decides by the
  input's `agent_type`. The lead (no `agent_type`) is let through, except a shell command that names a key file, and
  an Agent call that starts a `jav-implementer` (only in the parallel mode, for an issued slice, under the ceiling).
  `jav-reviewer`: no writing tool, no PowerShell, no Agent, Bash only on the read-only list of `configs/dev_gate.json`.
  `jav-implementer`: writes only inside its own worktree and its slice's `touches`, after its first command bound it
  to the slice; Bash only on the implementer's list; what the guard lets through it also approves, so a background
  implementer never waits on a permission prompt. Any other helper: no Edit, Write or NotebookEdit inside the
  repository or its worktrees, and no start of a `jav-implementer` (only the lead starts one). A refusal exits with
  code 2 and is logged to `runs/parallel/guard.log` of the main checkout (best effort: a log that cannot be written
  does not undo a refusal). An input that is not a JSON object, and a failure of the guard, are refused for a helper
  agent and for the lead's start of a `jav-implementer`, and warned about for the lead's other calls. A helper's
  hand-back is never refused for a failure of the guard or an input it cannot read: a reviewer's or an implementer's
  report goes on with a warning, another helper's report is not checked at all, so a helper that has finished is never
  trapped. A warning ends the process with code 3 (`WARNING_EXIT`), which `run_hook.sh` turns into 1, so the launcher
  tells it from Python's own exit 1 (a guard that failed before it could decide, a syntax error say), which it refuses
  for a helper, except a helper's hand-back, which goes on.
- The implementer's final report (SubagentHandback, and `implementer-stop` on SubagentStop for a plain final message)
  must follow plan R's contract C3 and match its worktree: the real head, nothing uncommitted, no change outside the
  slice's `touches`, no key file, the canary write refused. Otherwise the report is refused with a numbered list,
  `implementer.report_refusals` times; then it goes, and the slice is `returned`.
- The parallel mode (the lead's commands): `plan-check <stage branch>`, `on --stage-branch <branch> [--max N]`, `off`,
  `status`, `issue <slice> [--abandon]` (`--abandon` takes back a running slice whose implementer the lead has seen
  end), `cleanup <slice>`; the implementer's `claim <slice>` (its first command; the hook binds it,
  the command prints the slice) and `status`. Slice manifests: `runs/parallel/<stage branch>/slices/<slice>.json` of
  the main checkout (contract C2); the state: `.claude/parallel/state.json` of the lead's checkout (contract C9). The
  owner's condition (DECISIONS 281): no key file in an implementer's worktree and no API key in the environment
  (`JAV_START` included), checked at `on`, at `issue`, at the implementer's start, at its claim and at its report;
  and no implementer write whose text names the key file. The main checkout's own key file stays where it is: a
  program written on purpose could read it, which the lead's and the reviewers' look at every slice covers.
- The reviewer's final report: a helper agent ends its run with the SubagentHandback tool, whose `message` is the
  report. The guard reads the verdict block at its end (schema `jav.review/2`) on that call, checks it, and records it
  under `runs/review/<sha12>/<lens>-<n>.json` (and `.md`) of the main checkout. An invalid block refuses the call with
  a numbered list of what to fix, so the reviewer keeps working; after `reviewer.report_refusals` refusals (configs/dev_gate.json) the next invalid
  block may finish, and nothing is recorded. `reviewer-stop` (SubagentStop, `jav-reviewer`) does the same for a run that ends with a plain final
  message instead (`last_assistant_message`); after a hand-back that field is absent and the stop cannot be refused.
- `log-event` (SubagentStart, SubagentStop) logs the field names of the hook input to `runs/parallel/events.log`, so
  the fields the guard relies on are checked on the installed version.
- `doctor [--canary | --check]`: the static checks (hooks registered, deny rules, git settings, interpreter);
  `--canary` names a path a reviewer must try to write; `--check` confirms the write was refused and logged and the
  reviewer's final report reached the guard, and records the time of the green check in `.claude/parallel/state.json`.

The guard is a guard against mistakes and convenient shortcuts, not a security boundary: a command list cannot stop a
program written to get around it (plan R, part 15). The limits are elsewhere: an environment without keys, the deny
rules of the settings file, the git-level merge gate, and the review of every slice before it merges. The main
checkout's key file stays where it is, and test code written on purpose to read it could (the owner's decision of
2026-11-28, written in DEVELOPMENT §4.2 until the parallel mode was rolled back; its text is restored with it).

Standard library only: the hooks run before any project package is importable.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import sys
import time
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the checkout the session runs from (the lead's folder)
CONFIG = ROOT / "configs" / "dev_gate.json"
SETTINGS = ROOT / ".claude" / "settings.json"
# the parallel mode's switch of last resort: rolled back after its pilot, it holds only while this file is restored
IMPLEMENTER_DEFINITION = ROOT / ".claude" / "agents" / "jav-implementer.md"
STATE = ROOT / ".claude" / "parallel" / "state.json"

WRITE_TOOLS = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})
# a helper agent ends its run by calling this tool; its `message` is the final report, delivered before SubagentStop
# runs, so SubagentStop then has no `last_assistant_message` and can no longer send the agent back
HANDBACK = "SubagentHandback"
GUARDED_TOOLS = ("Edit", "Write", "NotebookEdit", "Bash", "PowerShell", "Agent", HANDBACK)
REVIEWER = "jav-reviewer"
IMPLEMENTER = "jav-implementer"
REQUIRED_DENY = ("Read(**/.env)", "Read(//**/.env)", "Edit(**/runs/review/**)", "Edit(//**/runs/review/**)",
                 "Agent(isolation:*)")
SHELL_TOOLS = ("Bash", "PowerShell")
# The keys live in `.env` (and `.env.<name>`; `.env.example` holds none). The Read deny rules keep the file tools
# away from it; these catch a shell command, the lead's or a helper's, that names the file, and a helper's search that
# would reach it without naming it: a recursive grep, rg told to read hidden or ignored files, or a pattern that starts
# with a dot. A brace expansion or a program that opens the file itself is not caught: the guard stops a mistake, not
# a determined attempt (docs/guides/DEVELOPMENT.md §4). The name in any case: Windows does not tell `.ENV` apart.
_KEY_FILE = re.compile(r"(?<![\w.-])\.env(?:\.(?!example(?![\w.-]))[\w.-]+)?(?![\w.-])", re.IGNORECASE)
_QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")  # a shell expands no pattern inside quotes
_PROGRAM_ARGS = re.compile(r"(?:^|[\s|&;(/\\])(grep|rg)(?:\.exe)?\s([^|&;]*)", re.IGNORECASE)
_LONG_REACH = {
    # `git grep` reads ignored files with --no-exclude-standard or --no-index
    "grep": re.compile(r"(?:^|\s)(?:--recursive|--dereference-recursive|--directories[=\s]\s*recurse|-d\s*recurse"
                       r"|--no-exclude-standard|--no-index)(?=\s|$)"),
    "rg": re.compile(r"(?:^|\s)(?:--hidden|--no-ignore[\w-]*|--unrestricted)(?=\s|$)"),
}
# the short options that reach the file, and those that take a value (the rest of a cluster is that value: `-trust`)
_SHORT_REACH = {"grep": ("rR", "efmABCdD"), "rg": ("u.", "ABCEefgjMmrTtd")}
_DOT_PATTERN = re.compile(r"(?<![\w.*?\]}-])\.[\w.-]*[*?\[]")


def _short_flags(args: str, takes_value: str) -> set[str]:
    out: set[str] = set()
    for word in args.split():
        if len(word) > 1 and word[0] == "-" and word[1] != "-":
            for ch in word[1:]:
                out.add(ch)
                if ch in takes_value:
                    break
    return out


def _reaches_key_file(command: str) -> bool:
    """A search that could read the key file without naming it, outside quoted text."""
    text = _QUOTED.sub(" ", command)
    for program, args in _PROGRAM_ARGS.findall(text):
        reach, takes_value = _SHORT_REACH[program.lower()]
        if _LONG_REACH[program.lower()].search(args) or _short_flags(args, takes_value) & set(reach):
            return True
    return bool(_DOT_PATTERN.search(text))


def key_file_reason(command: str, *, helper: bool) -> str | None:
    """Why a shell command may print a key, or None."""
    if _KEY_FILE.search(command):
        return ("the command names a key file (.env); the keys are never read or printed (CLAUDE.md §5). To search "
                "text for the name, write it as [.]env")
    if helper and _reaches_key_file(command):
        return ("a recursive grep, rg with hidden or ignored files, or an unquoted pattern that starts with a dot can "
                "reach the key file (.env); use rg without those options or the Grep tool, which skip it")
    return None


_SHA = re.compile(r"^[0-9a-f]{40}$")
_FENCED = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL)


def main_checkout(start: Path) -> Path:
    """The main checkout of the repository `start` belongs to: `start` itself, or, for a linked worktree, the folder of
    the shared git directory (read from the `.git` file and the worktree's `commondir`, without running git)."""
    dot_git = start / ".git"
    if dot_git.is_file():
        try:
            line = dot_git.read_text(encoding="utf-8").strip()
        except OSError as exc:
            print(f"[agent-guard] {dot_git} cannot be read ({exc}); the main checkout is taken as {start}",
                  file=sys.stderr)
            return start
        if line.startswith("gitdir:"):
            gitdir = Path(line.split(":", 1)[1].strip())
            gitdir = gitdir if gitdir.is_absolute() else (start / gitdir)
            try:
                rel = (gitdir / "commondir").read_text(encoding="utf-8").strip()
                common = (gitdir / rel) if not Path(rel).is_absolute() else Path(rel)
            except OSError as exc:
                # as run_hook.sh does: a linked worktree's git folder is <main>/.git/worktrees/<name>
                common = gitdir.parent.parent if gitdir.parent.name == "worktrees" else gitdir
                print(f"[agent-guard] {gitdir / 'commondir'} cannot be read ({exc}); the main checkout is taken "
                      f"from the worktree's git folder: {common.parent}", file=sys.stderr)
            return common.resolve().parent
    return start


MAIN = main_checkout(ROOT)
RUNS = MAIN / "runs"
REVIEW_DIR = RUNS / "review"
GUARD_LOG = RUNS / "parallel" / "guard.log"
EVENTS_LOG = RUNS / "parallel" / "events.log"
ATTEMPTS = RUNS / "parallel" / "stop-attempts.json"
CANARY = RUNS / "parallel" / "canary.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def _append(path: Path, record: dict) -> None:
    """Best effort: a log that cannot be written is named on stderr, and the decision it records still stands (a
    refusal must not turn into an exit code Claude Code does not treat as one)."""
    # a character UTF-8 cannot hold (a lone surrogate in a command) is written as its escape, not lost or raised
    line = json.dumps(record, ensure_ascii=False).encode("utf-8", "backslashreplace").decode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line + "\n")
    except (OSError, ValueError) as exc:
        print(f"[agent-guard] the log {path} could not be written ({exc}); the decision stands", file=sys.stderr)


def log_guard(payload: dict, decision: str, reason: str, target: str = "") -> None:
    _append(GUARD_LOG, {"time": _now().isoformat(timespec="seconds"), "decision": decision,
                        "agent_type": payload.get("agent_type"), "agent_id": payload.get("agent_id"),
                        "tool": payload.get("tool_name"), "target": target[:300], "reason": reason,
                        "input_keys": _input_keys(payload)})


def _input_keys(payload: dict) -> list[str]:
    tool_input = payload.get("tool_input")
    if tool_input is None:
        return []
    return sorted(tool_input.keys()) if isinstance(tool_input, dict) else [f"<{type(tool_input).__name__}>"]


# --- paths ---------------------------------------------------------------------------------------------------------

def _norm(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def project_roots() -> list[Path]:
    """The folders no helper may write into: the main checkout (its own `.claude/worktrees/` included) and the sibling
    folder of the linked worktrees (`<main>_worktrees`). A bound implementer has its own rule (`decide_implementer`):
    its worktree and its slice's `touches` only."""
    return [MAIN, MAIN.parent / f"{MAIN.name}_worktrees"]


def resolve_target(raw: str, cwd: str | None) -> Path:
    text = raw.replace("\\", "/")
    if re.match(r"^/[A-Za-z]/", text):  # a Git Bash path such as /c/work/repo/...
        text = f"{text[1]}:{text[2:]}"
    path = Path(text)
    if not path.is_absolute():
        path = Path(cwd or ROOT) / path
    return path


def inside(path: Path, folder: Path) -> bool:
    p, f = _norm(path), _norm(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def inside_project(path: Path) -> bool:
    return any(inside(path, root) for root in project_roots())


# --- the reviewer's command list -----------------------------------------------------------------------------------

_SPLIT = {"|", "&&", "||"}
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def split_command(command: str) -> list[list[str]] | None:
    """The command as segments joined by `|`, `&&` or `||`; None when it cannot be read safely (a substitution, a
    redirection, a `;` or `&`, a new line, an unbalanced quote, an environment assignment)."""
    if any(mark in command for mark in ("\n", "\r", "`", "$(", "<(", ">(")):
        return None
    import shlex  # only a helper's Bash call needs it: the lead's calls stay fast

    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _SPLIT:
            segments.append([])
            continue
        if token and all(ch in "();<>|&" for ch in token):
            return None
        segments[-1].append(token)
    # an environment assignment (`NAME=value cmd`, a path value included) would change what the program does
    if any(not seg for seg in segments) or any(_ENV_ASSIGNMENT.match(seg[0]) for seg in segments):
        return None
    return segments


def _program(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _forbidden(args: list[str], forbidden: list[str]) -> str | None:
    for arg in args:
        for bad in forbidden:
            if arg == bad or arg.startswith(bad + "="):
                return arg
    return None


def check_readonly(command: str, rules: dict) -> str | None:
    """None when every segment of the command is on the read-only list, else the reason it is not."""
    segments = split_command(command)
    if segments is None:
        return ("the command cannot be checked safely (a substitution, a redirection, a ';' or '&', a new line or an "
                "environment assignment); run plain read-only commands one at a time")
    for seg in segments:
        prog = _program(seg[0])
        rule = rules.get(prog)
        if rule is None:
            return f"'{prog}' is not on the reviewer's read-only command list (configs/dev_gate.json)"
        args = seg[1:]
        if prog == "git":
            while args and args[0] in ("--no-pager", "-C"):
                args = args[2:] if args[0] == "-C" else args[1:]
            if not args or args[0].startswith("-"):
                return "git needs one of the read-only subcommands, without global options other than -C and --no-pager"
        subcommands = rule.get("subcommands")
        if subcommands is not None and (not args or args[0] not in subcommands):
            return f"'{prog} {args[0] if args else ''}' is not a read-only use of {prog} here"
        bad = _forbidden(args, rule.get("forbidden_args", []))
        if bad:
            return f"'{bad}' may write or run something; the reviewer only reads"
    return None


# --- pre-tool-use --------------------------------------------------------------------------------------------------

def decide(payload: dict, config: dict) -> tuple[bool, str, str]:
    """(allowed, reason, target) for one tool call."""
    agent = payload.get("agent_type")
    tool = payload.get("tool_name") or ""
    tool_input = _tool_input(payload)
    if not agent:  # the lead
        if tool == "Agent" and tool_input.get("subagent_type") == IMPLEMENTER:
            return start_implementer(payload, tool_input, config)
        return True, "", ""
    if tool in SHELL_TOOLS:
        command = str(tool_input.get("command") or "")
        reason = key_file_reason(command, helper=True)
        if reason:
            return False, reason, command
    if agent == config.get("reviewer", {}).get("agent_type", REVIEWER):
        if tool in WRITE_TOOLS or tool in ("PowerShell", "Agent"):
            target = str(tool_input.get("file_path") or tool_input.get("notebook_path") or tool)
            return False, f"the reviewer only reads: {tool} is not allowed; report the finding instead", target
        if tool == "Bash":
            command = str(tool_input.get("command") or "")
            reason = check_readonly(command, config.get("reviewer", {}).get("commands", {}))
            return reason is None, reason or "", command
        return True, "", ""
    if agent == IMPLEMENTER:
        return decide_implementer(payload, tool, tool_input, config)
    if tool == "Agent" and tool_input.get("subagent_type") == IMPLEMENTER:  # its start is checked only for the lead
        return False, "only the lead starts a jav-implementer (DEVELOPMENT §4.2)", IMPLEMENTER
    if tool in WRITE_TOOLS:
        raw = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        target = resolve_target(raw, payload.get("cwd")) if raw else None
        if target is None or inside_project(target):
            return False, ("a helper agent does not write into the repository or its worktrees (CLAUDE.md §2: only "
                           "the lead writes); report what should change to the lead"), raw
    return True, "", ""


# the jav-review-gate skill's task lines `- lens: <lens>` and `- head SHA: <40 characters>`, in any case
_TASK_LENS = re.compile(r"(?im)^\W*lens\b\W*([a-z]+)")
_TASK_SHA = re.compile(r"(?im)^\W*head[ _-]?sha\b\W*([0-9a-f]{40})\b")  # the task line, not a hash in the prose
UNNOTED = ("the reviewer's task does not name a known lens and exactly one head SHA (the lines `- lens: <lens>` and "
           "`- head SHA: <40 characters>` of the jav-review-gate skill, a line each), so its start is not noted for the "
           "merge gate: if its verdict "
           "is not recorded, an earlier PASS of that lens would stand. Stop it and start it with those lines")


def note_reviewer_start(payload: dict, config: dict) -> Path | None:
    """281 (the gate's follow-up round): the lead starts a reviewer whose task names the lens and the head SHA (the
    jav-review-gate skill's task does): the start goes into `runs/review/<sha12>/<lens>.started.jsonl`. The merge gate
    refuses a commit whose latest start of a lens has no later recorded verdict, so a run that was stopped, or whose
    record failed, never leaves an earlier PASS standing. None when the task names no known lens and head SHA (the
    doctor's canary run). A start that cannot be written raises: the caller names it."""
    prompt = str((payload.get("tool_input") or {}).get("prompt") or "")
    found_lens = _TASK_LENS.search(prompt)
    shas = {m.lower() for m in _TASK_SHA.findall(prompt)}  # two different ones: which was reviewed is not known
    known = set(config.get("lenses", {}).get("required", [])) | set(config.get("lenses", {}).get("advisory", []))
    lens = found_lens.group(1).lower() if found_lens else ""
    if len(shas) != 1 or lens not in known:
        return None
    sha = shas.pop()
    path = REVIEW_DIR / sha[:12] / f"{lens}.started.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"started_at": _now().isoformat(timespec="seconds"), "lens": lens, "head_sha": sha,
                             "session_id": payload.get("session_id"), "tool_use_id": payload.get("tool_use_id")}) + "\n")
    return path


def _tool_input(payload: dict) -> dict:
    """The call's input; only a missing one is empty, and one that is not an object (an empty string or list
    included) is an error, never read as empty."""
    tool_input = payload.get("tool_input")
    if tool_input is None:
        return {}
    if not isinstance(tool_input, dict):
        raise ValueError(f"the tool input is not an object ({type(tool_input).__name__})")
    return tool_input


def pre_tool_use(payload: dict) -> int:
    if not payload.get("agent_type") and payload.get("tool_name") != "Agent":
        # the lead's ordinary call: only a shell command that names a key file is checked, so the hook costs little
        # more than starting Python
        if payload.get("tool_name") not in SHELL_TOOLS:
            return 0
        try:
            command = str(_tool_input(payload).get("command") or "")
        except ValueError as exc:  # the command cannot be checked: it goes on, visibly (exit 1) and logged
            log_guard(payload, "guard-failed", f"the guard failed: {exc}", "")
            print(f"[agent-guard] the guard failed ({exc}); the lead's command goes on unchecked", file=sys.stderr)
            return 1
        reason = key_file_reason(command, helper=False)
        if reason is None and payload.get("permission_mode") == "bypassPermissions" and _PARALLEL_ON.search(command):
            reason = ("the parallel mode does not start in the bypassPermissions mode (plan R, R5): every implementer "
                      "would run without any permission check; switch the session's mode first")
        if reason is None:
            return 0
        log_guard(payload, "deny", reason, command)
        print(f"[agent-guard] refused: {reason}", file=sys.stderr)
        return 2
    if payload.get("tool_name") == HANDBACK and payload.get("agent_type") == REVIEWER:
        return reviewer_handback(payload)
    if payload.get("tool_name") == HANDBACK and payload.get("agent_type") == IMPLEMENTER:
        return implementer_handback(payload)
    if payload.get("tool_name") == HANDBACK and payload.get("agent_type"):
        # 281: another helper's report: nothing of it is checked or recorded, so nothing is read for it either, and a
        # guard that would fail here cannot trap a helper that has finished (the launcher lets it go on too)
        return 0
    subagent = ""
    lead_starts_agent = payload.get("tool_name") == "Agent" and not payload.get("agent_type")
    unnoted = False
    try:  # everything read from the input is read in here: an input that cannot be read refuses a helper
        subagent = str(_tool_input(payload).get("subagent_type") or "")
        config = load_config()
        allowed, reason, target = decide(payload, config)
        if allowed and lead_starts_agent and subagent == REVIEWER:
            prompt = str(_tool_input(payload).get("prompt") or "")
            unnoted = note_reviewer_start(payload, config) is None and not _canary_run(prompt)
    except Exception as exc:  # noqa: BLE001 - an unreadable config or input must not let a helper through
        if payload.get("agent_type"):
            log_guard(payload, "guard-failed", f"the guard failed: {exc}; the helper's call is refused", subagent)
            print(f"[agent-guard] the guard failed ({exc}); the call is refused. Report this to the lead.", file=sys.stderr)
            return 2
        if subagent == IMPLEMENTER:  # an implementer starts only through a guard that checked its slice
            log_guard(payload, "deny", f"the guard failed: {exc}", subagent)
            print(f"[agent-guard] the guard failed ({exc}); no implementer starts unchecked.", file=sys.stderr)
            return 2
        # the lead's agent start goes on, but visibly (exit 1 shows the reason) and logged: what the guard should have
        # checked or noted for it was not
        log_guard(payload, "guard-failed", f"the guard failed: {exc}", subagent)
        print(f"[agent-guard] the guard failed ({exc}); the lead's agent start goes on unchecked, and a reviewer's "
              "start is not noted for the merge gate", file=sys.stderr)
        return 1
    if lead_starts_agent:
        log_guard(payload, "allow" if allowed else "deny", reason or "the lead starts an agent", subagent)
    if unnoted:  # the start goes on, visibly: the lead stops it and starts it with the task lines
        log_guard(payload, "reviewer-start-not-noted", UNNOTED, subagent)
        print(f"[agent-guard] {UNNOTED}", file=sys.stderr)
        return 1
    if allowed:
        if payload.get("agent_type") == IMPLEMENTER and payload.get("tool_name") in (*WRITE_TOOLS, "Bash"):
            # what the guard checked it also approves: a background implementer would otherwise wait on a prompt
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow",
                "permissionDecisionReason": "the role guard checked it against the slice (plan R, C5)"}}))
        return 0
    if payload.get("tool_name") != "Agent" or payload.get("agent_type"):
        log_guard(payload, "deny", reason, target)
    print(f"[agent-guard] refused: {reason}", file=sys.stderr)
    return 2


# --- reviewer-stop -------------------------------------------------------------------------------------------------

def extract_verdict(message: str) -> dict | None:
    """The last fenced JSON object of the message that has a `schema` key (`validate_verdict` checks its value)."""
    for body in reversed(_FENCED.findall(message or "")):
        try:
            data = json.loads(body)
        except ValueError:
            continue
        if isinstance(data, dict) and "schema" in data:
            return data
    return None


def _git(*args: str):
    return _git_in(MAIN, *args)


def branch_head(branch: str) -> str | None:
    result = _git("rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}")
    return result.stdout.strip() if result.returncode == 0 else None


def validate_verdict(block: dict | None, config: dict) -> list[str]:
    """What is wrong with a verdict block (empty when it is valid). The branch's real head is checked by the caller."""
    if block is None:
        return ["the final message has no fenced ```json block with the verdict (schema jav.review/2) at its end"]
    problems = []
    if block.get("schema") != config.get("verdict_schema"):
        problems.append(f"schema must be {config.get('verdict_schema')!r}")
    lenses = config.get("lenses", {})
    known = list(lenses.get("required", [])) + list(lenses.get("advisory", []))
    if block.get("lens") not in known:
        problems.append(f"lens must be one of {', '.join(known)}")
    if block.get("scope") not in ("slice", "stage"):
        problems.append("scope must be 'slice' or 'stage'")
    for key in ("target", "branch"):
        if not isinstance(block.get(key), str) or not block.get(key):
            problems.append(f"{key} must name a branch")
    if not isinstance(block.get("head_sha"), str) or not _SHA.match(block.get("head_sha", "")):
        problems.append("head_sha must be the full 40-character commit hash")
    if block.get("verdict") not in ("PASS", "FAIL"):
        problems.append("verdict must be PASS or FAIL")
    findings = block.get("findings")
    if not isinstance(findings, list):
        problems.append("findings must be a list (empty when there is nothing)")
        findings = []
    severities = config.get("severities", ["blocking", "major", "minor"])
    for i, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict):
            problems.append(f"finding {i} must be an object")
            continue
        missing = [k for k in ("id", "severity", "rule", "where", "evidence", "fix") if not finding.get(k)]
        if missing:
            problems.append(f"finding {finding.get('id') or i} lacks {', '.join(missing)}")
        if finding.get("severity") not in severities:
            problems.append(f"finding {finding.get('id') or i}: severity must be one of {', '.join(severities)}")
    if block.get("verdict") == "PASS" and any(isinstance(f, dict) and f.get("severity") == "blocking" for f in findings):
        problems.append("a verdict with a blocking finding cannot be PASS")
    return problems


def _attempts(agent_id: str, *, reset: bool = False) -> int:
    try:
        data = json.loads(ATTEMPTS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    count = 0 if reset else int(data.get(agent_id, 0)) + 1
    if reset:
        data.pop(agent_id, None)
    else:
        data[agent_id] = count
    ATTEMPTS.parent.mkdir(parents=True, exist_ok=True)
    ATTEMPTS.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return count


def _canary_run(message: str) -> bool:
    """Whether the message is the doctor's canary run: it names the issued canary file (and has no verdict)."""
    try:
        name = Path(json.loads(CANARY.read_text(encoding="utf-8"))["path"]).name
    except (OSError, ValueError, KeyError):
        return False
    return name in (message or "")


def record_verdict(block: dict, payload: dict, message: str) -> Path:
    head = block["head_sha"]
    folder = REVIEW_DIR / head[:12]
    folder.mkdir(parents=True, exist_ok=True)
    run = 1 + len(list(folder.glob(f"{block['lens']}-*.json")))
    base = _git("merge-base", block["target"], head)
    record = {
        "schema": "jav.review-record/1",
        "lens": block["lens"],
        "run": run,
        "head_sha": head,
        "base_sha": base.stdout.strip() if base.returncode == 0 else None,
        "verdict": block,
        "agent_id": payload.get("agent_id"),
        "agent_type": payload.get("agent_type"),
        "session_id": payload.get("session_id"),
        "transcript_path": agent_transcript(payload),
        "via": payload.get("tool_name") or payload.get("hook_event_name"),
        "recorded_at": _now().isoformat(timespec="seconds"),
        "message_sha256": __import__("hashlib").sha256((message or "").encode("utf-8")).hexdigest(),
        "hook_input_keys": sorted(payload.keys()),
    }
    target = folder / f"{block['lens']}-{run}.json"
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    target.with_suffix(".md").write_text(message or "", encoding="utf-8")
    return target


def agent_transcript(payload: dict) -> str | None:
    """The helper agent's own transcript: the hook names it at SubagentStop; at PreToolUse it lies beside the session's
    transcript, under `<session>/subagents/agent-<id>.jsonl`."""
    explicit = payload.get("agent_transcript_path")
    if explicit:
        return str(explicit)
    session, agent_id = payload.get("transcript_path"), payload.get("agent_id")
    if not session or not agent_id:
        return str(session) if session else None
    path = Path(str(session))
    if path.parent.name == "subagents":
        return str(path)
    return str(path.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl")


def judge_report(payload: dict, message: str) -> str | None:
    """Check a reviewer's final report and record its verdict. None when the report may go (the verdict is recorded, it
    is the doctor's canary run, or the refusals are used up); otherwise the numbered list of what to fix."""
    agent_id = str(payload.get("agent_id") or "unknown")
    config = load_config()
    block = extract_verdict(message)
    if block is None and _canary_run(message):
        log_guard(payload, "canary-stop", "a doctor canary run ends without a verdict", agent_id)
        return None
    problems = validate_verdict(block, config)
    if not problems and block is not None:
        actual = branch_head(block["branch"])
        if actual is None:
            problems.append(f"branch {block['branch']!r} is not known in the repository")
        elif actual != block["head_sha"]:
            problems.append(f"head_sha {block['head_sha'][:12]} is not the head of {block['branch']} ({actual[:12]}); "
                            "review the branch's real head")
    if problems or block is None:
        count = _attempts(agent_id)
        log_guard(payload, "verdict-refused", "; ".join(problems), agent_id)
        if count > int(config["reviewer"]["report_refusals"]):
            log_guard(payload, "verdict-not-recorded", f"{count} invalid verdict blocks; the reviewer may stop", agent_id)
            return None
        listing = " ".join(f"{i}. {p}." for i, p in enumerate(problems, start=1))
        return (f"[agent-guard] the verdict was not recorded. Fix: {listing} End your final report with the corrected "
                "```json verdict block (plan R, C1).")
    _attempts(agent_id, reset=True)
    path = record_verdict(block, payload, message)
    log_guard(payload, "verdict-recorded", f"{block['lens']} {block['verdict']}", str(path))
    return None


def reviewer_handback(payload: dict) -> int:
    """PreToolUse on the reviewer's SubagentHandback: the report is checked while the reviewer still runs, so a refusal
    (exit 2, the reason on stderr) keeps it working. A report reaches the lead unrecorded only after the refusals are
    used up or when the guard itself fails (exit 1, the reason shown); the run's start was noted
    (`note_reviewer_start`), so the merge gate then refuses the commit even where an earlier run of the lens passed,
    until the lens runs again."""
    try:
        message = str(_tool_input(payload).get("message") or "")
        reason = judge_report(payload, message)
    except Exception as exc:  # noqa: BLE001 - a broken guard must not trap the reviewer; the merge gate finds no record
        log_guard(payload, "verdict-not-recorded", f"the guard failed: {exc}", str(payload.get("agent_id") or ""))
        # exit 1, as at the reviewer's stop: the report goes on, and the reason is shown, not only logged
        print(f"[agent-guard] the verdict was not recorded (the guard failed: {exc}); tell the lead.", file=sys.stderr)
        return 1
    if reason is None:
        return 0
    print(reason, file=sys.stderr)
    return 2


def reviewer_stop(payload: dict) -> tuple[int, dict | None]:
    """(exit code, the hook's JSON output or None). A run that ended through SubagentHandback has no final message here:
    `reviewer_handback` has already judged its report."""
    message = payload.get("last_assistant_message") or ""
    if not message:
        return 0, None
    reason = judge_report(payload, message)
    return 0, (None if reason is None else {"decision": "block", "reason": reason})


# --- the parallel mode: slices, the implementer, the state (plan R, contracts C2-C5 and C9) --------------------------

SLICE_SCHEMA = "jav.slice/2"
SLICE_STATUSES = ("planned", "issued", "running", "reported", "reviewed", "merged", "returned")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")  # a slice or a stage branch: also a file and a folder name
_TASK_SLICE = re.compile(r"(?im)^\W*slice\b\W*([A-Za-z0-9][A-Za-z0-9_.-]*)\s*$")  # the task line `- slice: <id>`
_WILDCARD = re.compile(r"[*?\[]")
_PARALLEL_ON = re.compile(r"agent_guard\.py['\"]?\s+on\b")
WARNING_EXIT = 3  # a warning of the pre-tool-use hook, as the process ends (`process_exit`)
UNCHECKED_ENDS = ("report-not-checked", "stop-not-checked", "implementer-stop-after-unchecked-report")
REPORT_HEADING = "## Implementer report"
REPORT_FIELDS = ("Slice", "Branch", "Head SHA", "Files changed", "Tests run", "Preflight (skip pytest)", "Reuse",
                 "Open questions", "Notes for the lead")
_REPORT_VALUES = ("Slice", "Branch", "Head SHA", "Tests run", "Preflight (skip pytest)", "Reuse", "Open questions")
_COMMIT_VALUE_FLAGS = "mFCcSt"  # git commit's short options that take a value: what follows them is the value


class SliceError(RuntimeError):
    """A slice manifest, or the parallel state a command needs, cannot be used; the message says what to fix."""


class StateUnreadable(RuntimeError):
    """The parallel state file exists but cannot be read."""


@contextlib.contextmanager
def _locked(timeout: float = 15.0) -> Generator[None]:
    """One writer of the slice manifests at a time: the hooks of two implementers, and the lead, can run at once."""
    path = RUNS / "parallel" / "state.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > 60:  # left behind by a hook that was killed
                    path.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:  # released between the two calls: try again at once
                continue
            if time.monotonic() > deadline:
                raise SliceError(f"the lock {path} is held for over {timeout:.0f} s; if no guard runs, delete it") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def read_state() -> dict:
    """The parallel state; empty when there is none. One that cannot be read raises `StateUnreadable`."""
    if not STATE.exists():
        return {}
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateUnreadable(f"{STATE} cannot be read ({exc}); it was left as it is") from exc
    if not isinstance(data, dict):
        raise StateUnreadable(f"{STATE} is not an object; it was left as it is")
    return data


def slices_dir(stage: str) -> Path:
    return RUNS / "parallel" / stage / "slices"


def canary_path(worktree: Path, slice_id: str) -> Path:
    """Inside the implementer's worktree (Claude Code refuses a write outside it before any hook runs) and outside
    every slice's `touches` (`runs/` holds no Python file and is git-ignored): only the role guard can refuse it."""
    return worktree / "runs" / f"canary-{slice_id}.txt"


def load_manifests(stage: str) -> dict[str, dict]:
    """The stage's slice manifests by file name; one that cannot be read raises `SliceError`, never skipped."""
    manifests: dict[str, dict] = {}
    for path in sorted(slices_dir(stage).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SliceError(f"the slice manifest {path} cannot be read ({exc})") from exc
        if not isinstance(data, dict):
            raise SliceError(f"the slice manifest {path} is not an object")
        manifests[path.stem] = data
    return manifests


def save_manifest(stage: str, manifest: dict) -> None:
    path = slices_dir(stage) / f"{manifest['slice']}.json"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _str_list(value: object, *, empty: bool = False) -> bool:
    return isinstance(value, list) and (empty or bool(value)) and all(isinstance(x, str) and x for x in value)


def _literal_prefix(pattern: str) -> str:
    found = _WILDCARD.search(pattern)
    return pattern if found is None else pattern[:found.start()]


def patterns_overlap(a: str, b: str) -> bool:
    """Whether one path may match both patterns. Two patterns with wildcards overlap when one literal prefix starts the
    other: the check errs on the side of overlap."""
    wild_a, wild_b = bool(_WILDCARD.search(a)), bool(_WILDCARD.search(b))
    if not wild_a and not wild_b:
        return a == b
    if not wild_a:
        return fnmatch.fnmatchcase(a, b)
    if not wild_b:
        return fnmatch.fnmatchcase(b, a)
    prefix_a, prefix_b = _literal_prefix(a), _literal_prefix(b)
    return prefix_a.startswith(prefix_b) or prefix_b.startswith(prefix_a)


def in_touches(rel: str, touches: list[str]) -> bool:
    """Whether a repository path is within the slice's `touches` (as the merge gate matches them: a `*` may also cross
    a folder)."""
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in touches)


def _dependency_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    done: set[str] = set()

    def visit(node: str, path: list[str]) -> list[str] | None:
        if node in path:
            return path[path.index(node):] + [node]
        if node in done:
            return None
        for nxt in graph.get(node, []):
            found = visit(nxt, path + [node])
            if found:
                return found
        done.add(node)
        return None

    for start in sorted(graph):
        found = visit(start, [])
        if found:
            return found
    return None


def _reach(graph: dict[str, list[str]], start: str) -> set[str]:
    seen: set[str] = set()
    todo = list(graph.get(start, []))
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo += graph.get(node, [])
    return seen


def _manifest_problems(name: str, manifest: dict, stage: str, known: set[str], never: list[str]) -> list[str]:
    where = f"slice {name}"
    problems = []
    if manifest.get("schema") != SLICE_SCHEMA:
        problems.append(f"{where}: schema must be {SLICE_SCHEMA!r}")
    if manifest.get("slice") != name or not _ID.match(name):
        problems.append(f"{where}: `slice` must be the file's name ({name}): letters, digits, '.', '_' or '-'")
    if manifest.get("stage_branch") != stage:
        problems.append(f"{where}: stage_branch must be {stage!r}")
    if not isinstance(manifest.get("title"), str) or not manifest["title"].strip():
        problems.append(f"{where}: title must say what the slice does")
    if manifest.get("status") not in SLICE_STATUSES:
        problems.append(f"{where}: status must be one of {', '.join(SLICE_STATUSES)}")
    touches: list[str] = manifest["touches"] if _str_list(manifest.get("touches")) else []
    tests: list[str] = manifest["tests"] if _str_list(manifest.get("tests")) else []
    dependencies: list[str] = manifest.get("depends_on", []) if _str_list(manifest.get("depends_on", []), empty=True) else []
    if not touches:
        problems.append(f"{where}: touches must be a non-empty list of paths or patterns")
    if not tests:
        problems.append(f"{where}: tests must name at least one test file (the slice writes its test first)")
    if not _str_list(manifest.get("depends_on", []), empty=True):
        problems.append(f"{where}: depends_on must be a list of slices")
    for pattern in touches:
        if pattern.startswith("/") or ":" in pattern or "\\" in pattern or ".." in pattern.split("/"):
            problems.append(f"{where}: {pattern!r} must be a path relative to the repository, with '/'")
        if not pattern.endswith(".py"):
            problems.append(f"{where}: {pattern!r} is not a Python file: a slice touches Python files only (the lead "
                            "writes the documents, the changelog and the user interface)")
        reached = [n for n in never if patterns_overlap(pattern, n)]
        if reached:
            problems.append(f"{where}: {pattern!r} reaches {', '.join(reached)}, which never goes to a slice")
    for test in tests:
        if _WILDCARD.search(test) or not test.startswith("tests/") or not test.endswith(".py"):
            problems.append(f"{where}: test {test!r} must be one test file under tests/, named exactly")
        elif not in_touches(test, touches):
            problems.append(f"{where}: test {test!r} is not within touches (a slice writes its own tests)")
    for dependency in dependencies:
        if dependency not in known:
            problems.append(f"{where}: depends on an unknown slice {dependency!r}")
    return problems


def plan_problems(stage: str, config: dict) -> list[str]:
    """Contract C2's checks of a stage's slice manifests: the schema, Python files only and never a file that stays
    with the lead, the tests within `touches`, known and acyclic dependencies, and disjoint `touches` for any two
    slices that may run at once."""
    if not _ID.match(stage):
        return [f"the stage branch {stage!r} must be a plain name (letters, digits, '.', '_' or '-')"]
    try:
        manifests = load_manifests(stage)
    except SliceError as exc:
        return [str(exc)]
    if not manifests:
        return [f"no slice manifest under {slices_dir(stage)}"]
    never = list(config["parallel"]["never_in_a_slice"])
    problems: list[str] = []
    for name, manifest in manifests.items():
        problems += _manifest_problems(name, manifest, stage, set(manifests), never)
    graph = {n: [d for d in m.get("depends_on", []) if isinstance(d, str) and d in manifests]
             if isinstance(m.get("depends_on", []), list) else [] for n, m in manifests.items()}
    cycle = _dependency_cycle(graph)
    if cycle:
        return problems + [f"the dependencies form a cycle: {' -> '.join(cycle)}"]
    names = sorted(manifests)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if b in _reach(graph, a) or a in _reach(graph, b):
                continue
            touches_a: list[str] = manifests[a]["touches"] if _str_list(manifests[a].get("touches")) else []
            touches_b: list[str] = manifests[b]["touches"] if _str_list(manifests[b].get("touches")) else []
            clash = [f"{x} / {y}" for x in touches_a for y in touches_b if patterns_overlap(x, y)]
            if clash:
                problems.append(f"slices {a} and {b} may run at once but both touch {', '.join(clash[:3])}: make them "
                                "disjoint, or let one depend on the other")
    return problems


# --- the owner's condition: no key in an implementer's reach ---------------------------------------------------------

def is_key_file_name(name: str) -> bool:
    """A file name that is a key file: `.env`, or `.env.` followed by anything (an editor's backup `.env.local~` and
    a copy `.env.local (1)` included), but not the `.env.example` template. Wider than the command rule `_KEY_FILE`,
    which must find a name inside a command line."""
    low = name.lower()
    return low == ".env" or (low.startswith(".env.") and low != ".env.example")


def key_files_in(folder: Path) -> list[Path]:
    """The key files under a worktree (`.git`, `.venv`, `node_modules` and caches are not searched). A folder that
    cannot be listed raises `SliceError`: an unsearched folder is never read as one without a key."""
    found: list[Path] = []
    failed: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(folder, onerror=failed.append):
        dirnames[:] = [d for d in dirnames if d not in (".git", ".venv", "node_modules", "__pycache__")]
        found += [Path(dirpath) / name for name in filenames if is_key_file_name(name)]
    if failed:
        raise SliceError(f"{failed[0].filename} cannot be searched for key files ({failed[0].strerror})")
    return found


def env_keys(config: dict, env: dict | os._Environ | None = None) -> list[str]:
    """The names of the key variables set in the environment (never their values): the API keys, and `JAV_START`,
    whose start description can name a key file for the project's configuration to load."""
    environment = os.environ if env is None else env
    return [n for n in config["parallel"]["key_variables"] if environment.get(n)]


def agent_worktrees() -> list[Path]:
    folder = MAIN / ".claude" / "worktrees"
    return sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []


def key_problems(config: dict, env: dict | None = None) -> list[str]:
    """The owner's condition (DECISIONS 281): no API key in the environment an implementer inherits, and no key file in
    any implementer worktree. Names only: a value is never read into a message. (The main checkout's own key file
    stays where it is; a program written on purpose could read it, which the lead's review of every slice covers.)"""
    problems = []
    names = env_keys(config, env)
    if names:
        problems.append(f"the environment holds API keys ({', '.join(names)}): the parallel mode needs a session "
                        "started without them")
    for worktree in agent_worktrees():
        found = key_files_in(worktree)
        if found:
            problems.append(f"a key file is in the implementer worktree {worktree} ({found[0].name}): remove it; a "
                            "worktree never holds keys")
    return problems


# --- the lead's parallel commands ------------------------------------------------------------------------------------

def _git_in(folder: Path | str, *args: str):
    import subprocess

    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def main_python() -> Path:
    return MAIN / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


GUARD_IN_CHECKOUT = "scripts/hooks/agent_guard.py"


def guard_script() -> Path:
    return ROOT / GUARD_IN_CHECKOUT


def _guard_script_ok(raw: str, cwd: str | None) -> bool:
    """The lead's guard, or the copy in the implementer's own worktree (the one Claude Code lets it run)."""
    given = resolve_target(raw, cwd)
    home = MAIN / ".claude" / "worktrees"
    return _same_file(raw, guard_script()) or (inside(given, home) and _norm(given).endswith(
        _norm(Path(GUARD_IN_CHECKOUT))))


def _same_file(raw: str, path: Path) -> bool:
    given = _norm(resolve_target(raw, None))
    wanted = _norm(path)
    return given == wanted or (wanted.endswith(".exe") and given == wanted[:-4])


def _option(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else None


def _print_problems(title: str, problems: list[str]) -> int:
    if not problems:
        print(f"{title}: OK")
        return 0
    print(f"{title}: {len(problems)} problem(s)")
    for i, problem in enumerate(problems, start=1):
        print(f"  {i}. {problem}")
    return 1


def cmd_plan_check(args: list[str]) -> int:
    if len(args) != 1:
        print("usage: agent_guard.py plan-check <stage branch>", file=sys.stderr)
        return 2
    return _print_problems(f"plan-check {args[0]}", plan_problems(args[0], load_config()))


def cmd_on(args: list[str]) -> int:
    """Contract C9: the lead switches the parallel mode on for one stage branch."""
    stage = _option(args, "--stage-branch")
    config = load_config()
    cap = int(config["max_implementers"])
    raw_max = _option(args, "--max") or str(cap)
    if not stage or not raw_max.isdigit():
        print("usage: agent_guard.py on --stage-branch <branch> [--max N]", file=sys.stderr)
        return 2
    wanted = int(raw_max)
    problems = []
    if not IMPLEMENTER_DEFINITION.is_file():
        problems.append(f"the parallel mode is rolled back: {IMPLEMENTER_DEFINITION.name} is absent; restore it, its skill "
                        "and worktree.baseRef from git first (docs/guides/DEVELOPMENT.md §4.2)")
    if not 1 <= wanted <= cap:
        problems.append(f"--max must be between 1 and {cap} (max_implementers of configs/dev_gate.json)")
    current = _git_in(ROOT, "branch", "--show-current").stdout.strip()
    if current != stage:
        problems.append(f"the lead's checkout is on {current or 'no branch'}, not on {stage}: the implementers branch "
                        "from the lead's head (worktree.baseRef)")
    status = _git_in(ROOT, "status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:  # a failed check is never read as a clean checkout
        problems.append(f"git status failed in the lead's checkout ({status.stderr.strip()})")
    elif status.stdout.strip():
        problems.append("the lead's checkout has uncommitted changes: commit them first")
    problems += plan_problems(stage, config)
    if not doctor_fresh():
        problems.append("no green doctor within doctor_valid_hours: run `doctor --canary`, the canary, `doctor --check`")
    problems += [line for ok, line in doctor_static() if not ok]
    problems += key_problems(config)
    if _print_problems(f"parallel mode on {stage}", problems):
        return 1
    _save_state(enabled=True, stage_branch=stage, max_implementers=wanted, since=_now().isoformat(timespec="seconds"),
                session=os.environ.get("JAV_CLAUDE_SESSION"))
    print(f"the parallel mode is on: stage branch {stage}, at most {wanted} implementer(s)")
    return 0


def cmd_off(args: list[str]) -> int:
    """Always goes through (the way back, plan R, V-P); a slice still running is named."""
    state = read_state()
    running = []
    if state.get("stage_branch"):
        try:
            running = [n for n, m in load_manifests(state["stage_branch"]).items() if m.get("status") == "running"]
        except SliceError as exc:
            print(f"warning: {exc}")
    _save_state(enabled=False, off_at=_now().isoformat(timespec="seconds"))
    print("the parallel mode is off" + (f"; still running: {', '.join(running)} (no new start, their reports are "
                                       "still checked)" if running else ""))
    return 0


def cmd_status(args: list[str]) -> int:
    state = read_state()
    print(json.dumps(state, indent=2) if state else "no parallel state: the mode is off")
    stage = state.get("stage_branch")
    if not stage:
        return 0
    for name, manifest in load_manifests(stage).items():
        canary = "refused" if manifest.get("agent_id") and canary_refused(manifest["agent_id"], name) else "-"
        print(f"  {name}: {manifest.get('status')}; branch {manifest.get('branch') or '-'}; canary {canary}")
    return 0


def cmd_issue(args: list[str]) -> int:
    """Contract C5: a slice becomes `issued`, so one implementer may start for it, from the stage branch's head."""
    abandon = "--abandon" in args
    rest = [a for a in args if a != "--abandon"]
    if len(rest) != 1:
        print("usage: agent_guard.py issue <slice> [--abandon]", file=sys.stderr)
        return 2
    slice_id = rest[0]
    config = load_config()
    state = read_state()
    stage = state.get("stage_branch")
    if not state.get("enabled") or not stage:
        return _print_problems(f"issue {slice_id}", ["the parallel mode is off (agent_guard.py on)"])
    problems = plan_problems(stage, config) + key_problems(config)
    if problems:
        return _print_problems(f"issue {slice_id}", problems)
    with _locked():
        manifests = load_manifests(stage)
        manifest = manifests.get(slice_id)
        if manifest is None:
            return _print_problems(f"issue {slice_id}", [f"no slice {slice_id} in {stage}"])
        status = manifest.get("status")
        agent_id = str(manifest.get("agent_id") or "")
        restart = status == "running" and not agent_id  # a start that never bound
        unchecked = status == "running" and bool(agent_id) and (
            abandon or any(_guard_log_has(agent_id, d) for d in UNCHECKED_ENDS))
        if status not in ("planned", "returned") and not restart and not unchecked:
            return _print_problems(f"issue {slice_id}", [f"slice {slice_id} is {status}: only a planned or returned "
                                                         "slice, a start that never bound, or one whose implementer "
                                                         "ended unchecked, is issued (`--abandon` takes back a running "
                                                         "slice whose implementer you have seen end)"])
        waiting = [d for d in manifest.get("depends_on") or [] if manifests.get(d, {}).get("status") != "merged"]
        if waiting:
            return _print_problems(f"issue {slice_id}", [f"slice {slice_id} waits for {', '.join(waiting)} to merge"])
        base = branch_head(stage)
        if base is None:
            return _print_problems(f"issue {slice_id}", [f"the stage branch {stage} does not exist"])
        named = unchecked or (status == "returned" and bool(manifest.get("worktree")))
        left = {k: manifest.get(k) for k in ("agent_id", "worktree", "branch")} if named else None
        if left:  # its worktree and branch stay for the lead: named in the manifest, not tracked any more
            manifest.setdefault("abandoned", []).append(left)
        for key in ("agent_id", "worktree", "branch", "head", "bound_at", "reported_at", "returned_reason"):
            manifest.pop(key, None)
        manifest.update(status="issued", base=base, issued_at=_now().isoformat(timespec="seconds"))
        save_manifest(stage, manifest)
        if left and abandon and status == "running":  # logged once the manifest says so
            log_guard({"agent_type": None}, "slice-abandoned", f"the lead took back slice {slice_id} from "
                      f"implementer {left['agent_id']}", slice_id)
    print(f"slice {slice_id} issued from {stage} at {base[:12]}. The task lines of its jav-implementer "
          "(DEVELOPMENT §4.2):")
    print(f"- slice: {slice_id}")
    print(f"- claim (your first command): {main_python().as_posix()} {GUARD_IN_CHECKOUT} claim {slice_id}")
    if left:
        print(f"left by the earlier implementer {left['agent_id']}: worktree {left['worktree']}, branch "
              f"{left['branch']} (look at them, then remove both by hand)")
    return 0


def cmd_cleanup(args: list[str]) -> int:
    """After the slice's branch merged into the stage branch: its worktree and branch go. A worktree with uncommitted
    changes, or a branch not merged, stays (`git worktree remove` and `git branch -d` refuse them). The branch is
    deleted from the lead's checkout, which is on the stage branch (`git branch -d` judges a branch merged into the
    checkout's own head; the main checkout stays on `main`). A cleanup that stopped half way can run again."""
    if len(args) != 1:
        print("usage: agent_guard.py cleanup <slice>", file=sys.stderr)
        return 2
    slice_id = args[0]
    state = read_state()
    stage = state.get("stage_branch")
    if not stage:
        return _print_problems(f"cleanup {slice_id}", ["no stage branch in the parallel state"])
    with _locked():
        manifest = load_manifests(stage).get(slice_id)
        if manifest is None or not manifest.get("branch") or not manifest.get("worktree"):
            return _print_problems(f"cleanup {slice_id}", [f"slice {slice_id} has no bound worktree and branch"])
        branch, worktree = manifest["branch"], manifest["worktree"]
        if _git_in(MAIN, "merge-base", "--is-ancestor", branch, stage).returncode != 0:
            return _print_problems(f"cleanup {slice_id}", [f"{branch} is not merged into {stage}: nothing is removed"])
        if _git_in(ROOT, "branch", "--show-current").stdout.strip() != stage:
            return _print_problems(f"cleanup {slice_id}", [f"the lead's checkout is not on {stage}: switch back first"])
        listed = [line[len("worktree "):] for line in _git_in(MAIN, "worktree", "list", "--porcelain").stdout.splitlines()
                  if line.startswith("worktree ")]
        steps = []
        if any(_norm(Path(p)) == _norm(Path(worktree)) for p in listed):
            _git_in(MAIN, "worktree", "unlock", worktree)  # Claude Code locks it; an unlocked one makes this a no-op
            steps.append((MAIN, ("worktree", "remove", worktree)))
        if branch_head(branch) is not None:
            steps.append((ROOT, ("branch", "-d", branch)))
        for folder, step in steps:
            result = _git_in(folder, *step)
            if result.returncode != 0:
                return _print_problems(f"cleanup {slice_id}",
                                       [f"git {' '.join(step[:2])}: {(result.stderr or result.stdout).strip()}"])
        manifest.update(status="merged", cleaned_at=_now().isoformat(timespec="seconds"))
        save_manifest(stage, manifest)
    print(f"slice {slice_id}: merged; worktree and branch {branch} removed")
    return 0


# --- the implementer's start, binding and calls ----------------------------------------------------------------------

def start_implementer(payload: dict, tool_input: dict, config: dict) -> tuple[bool, str, str]:
    """The lead's Agent call for a jav-implementer: the parallel mode is on, a green doctor is fresh, the task names
    one issued slice, the ceiling is not reached, the session is not in the bypassPermissions mode, and the environment
    the implementer inherits holds no API key. The slice becomes `running`, which keeps its place under the ceiling
    until the implementer reports or stops."""
    if not IMPLEMENTER_DEFINITION.is_file():  # 281: also with a state switched on before the rollback
        return False, (f"the parallel mode is rolled back: {IMPLEMENTER_DEFINITION.name} is absent "
                       "(docs/guides/DEVELOPMENT.md §4.2)"), IMPLEMENTER
    if payload.get("permission_mode") == "bypassPermissions":
        return False, "no implementer starts in the bypassPermissions mode: switch the session's mode first", IMPLEMENTER
    names = env_keys(config)
    if names:
        return False, (f"the environment holds API keys ({', '.join(names)}): no implementer starts in it (the owner's "
                       "condition)"), IMPLEMENTER
    state = read_state()
    if not state.get("enabled") or not state.get("stage_branch"):
        return False, ("a jav-implementer starts only in the parallel mode, with an issued slice "
                       "(agent_guard.py on; plan R, R5)"), IMPLEMENTER
    if not doctor_fresh(state):
        return False, "no green doctor within doctor_valid_hours: run the doctor before an implementer starts", IMPLEMENTER
    ids = set(_TASK_SLICE.findall(str(tool_input.get("prompt") or "")))
    if len(ids) != 1:
        return False, ("the implementer's task names exactly one slice, on a line of its own: `- slice: <id>` "
                       "(DEVELOPMENT §4.2)"), IMPLEMENTER
    slice_id = ids.pop()
    stage = state["stage_branch"]
    cap = min(int(state.get("max_implementers") or 0), int(config["max_implementers"]))
    with _locked():
        manifests = load_manifests(stage)
        manifest = manifests.get(slice_id)
        if manifest is None:
            return False, f"no slice {slice_id} in {stage}", slice_id
        if manifest.get("status") != "issued":
            return False, f"slice {slice_id} is {manifest.get('status')}, not issued (agent_guard.py issue)", slice_id
        running = sorted(n for n, m in manifests.items() if m.get("status") == "running")
        if len(running) >= cap:
            unclaimed = [n for n in running if not manifests[n].get("agent_id")]
            hint = (f"; {', '.join(unclaimed)} never claimed: if its implementer stopped, issue it again"
                    if unclaimed else "")
            return False, (f"{len(running)} implementer(s) already run ({', '.join(running)}); the ceiling is {cap}: "
                           f"wait for a report{hint}"), slice_id
        manifest.update(status="running", started_at=_now().isoformat(timespec="seconds"),
                        start_tool_use_id=payload.get("tool_use_id"))
        save_manifest(stage, manifest)
    return True, f"an implementer starts for slice {slice_id}", slice_id


def bound_slice(agent_id: str) -> tuple[str, dict] | None:
    """The stage branch and manifest of the slice this implementer is bound to."""
    stage = read_state().get("stage_branch")
    if not agent_id or not stage:
        return None
    for manifest in load_manifests(stage).values():
        if manifest.get("agent_id") == agent_id:
            return stage, manifest
    return None


def bind_request(command: str) -> tuple[str, str, str] | None:
    """(interpreter, script, slice) of a command shaped `<python> <guard> claim <slice>`; `bind_implementer` checks the
    two paths."""
    segments = split_command(command)
    if not segments or len(segments) != 1 or len(segments[0]) != 4:
        return None
    exe, script, sub, slice_id = segments[0]
    if not _program(exe).startswith("python") or not script.replace("\\", "/").endswith("agent_guard.py"):
        return None
    return (exe, script, slice_id) if sub == "claim" else None


def bind_implementer(payload: dict, request: tuple[str, str, str]) -> str | None:
    """None when the implementer is bound to the slice it claims; else why not. The slice must be `running` (an
    implementer was started for it) and held by no other implementer; which start it was is not linked (the start
    hook sees no agent id), so two implementers started together may claim each other's slice, each one slice only.
    Its worktree is the git top level of its working folder, a Claude Code worktree under the main checkout, holding
    no key file, started from the stage branch's head at issue."""
    exe, script, slice_id = request
    if not _same_file(exe, main_python()):
        return f"claim with the main checkout's interpreter: {main_python().as_posix()}"
    state = read_state()
    stage = state.get("stage_branch")
    if not state.get("enabled") or not stage:
        return "the parallel mode is off: stop and report to the lead"
    agent_id = str(payload.get("agent_id") or "")
    if not agent_id:
        return "the hook input names no agent_id: stop and report to the lead"
    cwd = payload.get("cwd") or ""
    top = _git_in(cwd, "rev-parse", "--show-toplevel") if cwd else None
    if top is None or top.returncode != 0:
        return f"your working folder {cwd!r} is not a git worktree: stop and report to the lead"
    worktree = Path(top.stdout.strip())
    home = MAIN / ".claude" / "worktrees"
    if not inside(worktree, home) or _norm(worktree) == _norm(home):
        return f"claim from your own Claude Code worktree (under {home}), not from {worktree}"
    # Claude Code's worktree isolation runs no script outside the worktree: the claim uses the worktree's own copy
    if _norm(resolve_target(script, cwd)) != _norm(worktree / GUARD_IN_CHECKOUT):
        return f"claim with your worktree's copy of the guard: {GUARD_IN_CHECKOUT}, run from your worktree"
    keys = key_files_in(worktree)
    if keys:
        return f"a key file is in your worktree ({keys[0].name}): stop at once, never read it, and report to the lead"
    names = env_keys(load_config())
    if names:  # the environment Claude Code runs in, which the implementer's shell inherits
        return f"the environment holds API keys ({', '.join(names)}): stop at once and report to the lead"
    with _locked():
        manifests = load_manifests(stage)
        manifest = manifests.get(slice_id)
        if manifest is None:
            return f"no slice {slice_id} in {stage}"
        other = [n for n, m in manifests.items() if n != slice_id and m.get("agent_id") == agent_id]
        if other:
            return f"you are bound to slice {other[0]} already: one implementer, one slice"
        if manifest.get("status") != "running":
            return f"slice {slice_id} is {manifest.get('status')}: only a slice an implementer was started for is claimed"
        if manifest.get("agent_id") and manifest["agent_id"] != agent_id:
            return f"slice {slice_id} is bound to another implementer"
        head = _git_in(worktree, "rev-parse", "HEAD").stdout.strip()
        branch = _git_in(worktree, "branch", "--show-current").stdout.strip()
        base = str(manifest.get("base") or "")
        if not base or not head or _git_in(worktree, "merge-base", "--is-ancestor", base, head).returncode != 0:
            return (f"your worktree does not start from the stage branch's head at issue ({base[:12]}): the setting "
                    "worktree.baseRef must be \"head\"; stop and report to the lead")
        if not branch:
            return "your worktree is on no branch: stop and report to the lead"
        manifest.update(agent_id=agent_id, worktree=str(worktree), branch=branch,
                        bound_at=_now().isoformat(timespec="seconds"))
        save_manifest(stage, manifest)
    log_guard(payload, "implementer-bound", f"slice {slice_id}", str(worktree))
    return None


def _forbidden_option(args: list[str], forbidden: list[str]) -> str | None:
    """The first argument that is a forbidden option, its `=value` form, or (git and pytest accept them) an
    unambiguous abbreviation of a long one."""
    for arg in args:
        name = arg.split("=", 1)[0]
        for bad in forbidden:
            if name == bad or (bad.startswith("--") and name.startswith("--") and len(name) >= 6 and bad.startswith(name)):
                return arg
    return None


def _short_cluster_has(args: list[str], letters: str, takes_value: str) -> str | None:
    """A short-option cluster (`-an`) holding one of the letters before an option that takes the rest as its value."""
    for arg in args:
        if arg.startswith("-") and not arg.startswith("--"):
            for ch in arg[1:]:
                if ch in letters:
                    return arg
                if ch in takes_value:
                    break
    return None


def _short_letters(options: list[str]) -> str:
    """The letters of the short options in a list (`-n`, `-c` -> `nc`)."""
    return "".join(o[1] for o in options if len(o) == 2 and o[0] == "-" and o[1] != "-")


def _in_worktree(cwd: str | None, manifest: dict) -> bool:
    return bool(cwd) and inside(Path(str(cwd)), Path(manifest["worktree"]))


def _pytest_args(args: list[str], manifest: dict, rules: dict) -> str | None:
    tests = list(manifest.get("tests") or [])
    named = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("-"):
            bad = _forbidden_option([arg], list(rules["forbidden_args"])) or _short_cluster_has(
                [arg], _short_letters(rules["forbidden_args"]), _short_letters(rules["value_options"]))
            if bad:
                return f"'{bad}' is not for the implementer's test runs"
            i += 2 if arg in rules["value_options"] else 1
            continue
        if arg.split("::", 1)[0] not in tests:
            return f"{arg} is not one of slice {manifest['slice']}'s tests ({', '.join(tests)})"
        named = True
        i += 1
    return None if named else "name the slice's test files: a run of the whole suite belongs to the lead"


def _python_use(exe: str, args: list[str], manifest: dict | None, rules: dict, cwd: str | None) -> str | None:
    if not _same_file(exe, main_python()):
        return f"use the main checkout's interpreter: {main_python().as_posix()}"
    if args[:2] == ["-m", "pytest"]:
        return "claim the slice before you run tests" if manifest is None else _pytest_args(args[2:], manifest,
                                                                                            rules["pytest"])
    if args[:3] == ["-m", "jav.cli", "preflight"]:
        if args[3:] != ["--skip-pytest"]:
            return "only `-m jav.cli preflight --skip-pytest`: the full test run belongs to the lead"
        return "claim the slice before you run the checks" if manifest is None else None
    if args and _guard_script_ok(args[0], cwd):
        if args[1:] == ["status"]:
            return None
        return "of the guard, `claim <slice>` (once, as your first command) and `status` are yours"
    return ("this use of the interpreter is not on the implementer's list: the slice's tests, `-m jav.cli preflight "
            "--skip-pytest`, or the guard's claim and status")


def _implementer_segment(seg: list[str], manifest: dict | None, rules: dict, cwd: str | None) -> str | None:
    prog, args = _program(seg[0]), seg[1:]
    if prog.startswith("python"):
        return _python_use(seg[0], args, manifest, rules, cwd)
    rule = rules["commands"].get(prog)
    if rule is None:
        return (f"'{prog}' is not on the implementer's command list (configs/dev_gate.json); report what you need to "
                "the lead")
    if prog == "git":
        while args and args[0] == "--no-pager":
            args = args[1:]
        if not args or args[0].startswith("-"):
            return "git takes its subcommand first, without global options (no -C, -c or --git-dir)"
        sub = args[0]
        if sub not in rule["subcommands"]:
            return f"'git {sub}' is not on the implementer's list"
        if sub in rule["write_subcommands"] and manifest is None:
            return "claim the slice before you change anything"
        forbidden = list(rule["forbidden_args"]) + list(rule["forbidden_by_subcommand"].get(sub, []))
        bad = _forbidden_option(args[1:], forbidden)
        if sub == "commit" and bad is None:
            bad = _short_cluster_has(args[1:], "n", _COMMIT_VALUE_FLAGS)
        elif sub == "add" and bad is None:
            bad = _short_cluster_has(args[1:], "f", "")
        if bad:
            return f"'{bad}' is not allowed with git {sub} (a skipped hook, a forced add or a rewritten commit)"
        return None
    subcommands = rule.get("subcommands")
    if subcommands is not None and (not args or args[0] not in subcommands):
        return f"'{prog} {args[0] if args else ''}' is not on the implementer's list"
    forbidden = list(rule.get("forbidden_args", []))
    bad = _forbidden_option(args, forbidden)
    if bad is None:  # a forbidden short option inside a cluster or with its value attached (`-nz`, `-oout.txt`)
        bad = _short_cluster_has(args, _short_letters(forbidden), "")
    return f"'{bad}' may write or run something" if bad else None


def check_implementer_command(command: str, manifest: dict | None, cwd: str | None, config: dict) -> str | None:
    """None when the implementer may run the command (its list in configs/dev_gate.json), else the reason."""
    rules = config["implementer"]
    segments = split_command(command)
    if segments is None:
        return ("the command cannot be checked safely (a substitution, a redirection, a ';' or '&', a new line or an "
                "environment assignment); run one plain command at a time")
    if len(segments) > 1 and any(_program(s[0]) == "git" and "commit" in s[1:2] for s in segments):
        return ("a commit runs as a command of its own, after you have read the tests' result and exit code "
                "(CLAUDE.md §7)")
    if manifest is not None and not _in_worktree(cwd, manifest):
        return f"run your commands from your worktree {manifest['worktree']}"
    for seg in segments:
        reason = _implementer_segment(seg, manifest, rules, cwd)
        if reason:
            return reason
    return None


def _written_text(tool_input: dict) -> str:
    """Everything a write tool would put into the file: Write's content, Edit's new text, MultiEdit's new texts, a
    notebook cell's source."""
    parts = [tool_input.get("content"), tool_input.get("new_string"), tool_input.get("new_source")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        parts += [e.get("new_string") for e in edits if isinstance(e, dict)]
    return "\n".join(str(p) for p in parts if p)


def decide_implementer(payload: dict, tool: str, tool_input: dict, config: dict) -> tuple[bool, str, str]:
    found = bound_slice(str(payload.get("agent_id") or ""))
    manifest = found[1] if found and found[1].get("status") == "running" else None
    if tool not in (*WRITE_TOOLS, "Bash"):
        return False, f"the implementer does not use {tool}: report what you need to the lead", tool
    if tool in WRITE_TOOLS:
        raw = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        if manifest is None:
            return False, ("nothing is writable before your slice is bound (the claim command of your task, first) "
                           "or after its report"), raw
        worktree = Path(manifest["worktree"])
        target = resolve_target(raw, payload.get("cwd")) if raw else None
        if target is None or not inside(target, worktree):
            return False, f"the implementer writes only inside its worktree {worktree}", raw
        rel = Path(os.path.relpath(os.path.normpath(target), os.path.normpath(worktree))).as_posix()
        if not in_touches(rel, list(manifest.get("touches") or [])):
            return False, (f"{rel} is not within slice {manifest['slice']}'s touches "
                           f"({', '.join(manifest.get('touches') or [])}): report it under Open questions"), raw
        # the owner's decision of 2026-11-28: a slice never reads keys, so its text never names the key file (a
        # program written on purpose could still build the name; the lead's review covers that)
        if _KEY_FILE.search(_written_text(tool_input)):
            return False, (f"the text written to {rel} names a key file: a slice never reads keys; report what you "
                           "need to the lead"), raw
        return True, "", raw
    command = str(tool_input.get("command") or "")
    request = bind_request(command)
    if request is not None:
        reason = bind_implementer(payload, request)
        return reason is None, reason or "", command
    reason = check_implementer_command(command, manifest, payload.get("cwd"), config)
    return reason is None, reason or "", command


def cmd_claim(args: list[str]) -> int:
    """The implementer's first command, after the hook bound it: prints its slice and rules. A slice that is not bound
    to this worktree means the guard did not run for the command; a key in the environment returns the slice."""
    if len(args) != 1:
        print("usage: agent_guard.py claim <slice>", file=sys.stderr)
        return 2
    slice_id = args[0]
    config = load_config()
    top = _git_in(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip()
    # this runs as the worktree's own copy, which has no parallel state: the slice is found by its bound worktree
    stage, manifest = None, None
    for folder in sorted((RUNS / "parallel").glob("*/slices")) if top else []:
        found = load_manifests(folder.parent.name).get(slice_id)
        if found is not None and _norm(Path(str(found.get("worktree") or ""))) == _norm(Path(top)):
            stage, manifest = folder.parent.name, found
    bound = manifest is not None and manifest.get("status") == "running"
    names = env_keys(config)
    if names and bound and stage and manifest is not None:
        with _locked():
            manifest = load_manifests(stage)[slice_id]
            manifest.update(status="returned", returned_reason=f"API keys in the implementer's environment: {names}")
            save_manifest(stage, manifest)
    if names:
        print(f"STOP: your environment holds API keys ({', '.join(names)}). Do nothing else; report this to the lead.")
        return 1
    if not bound or manifest is None or not stage:
        print("STOP: the slice is not bound to this worktree, so the role guard did not run for your command. Do "
              "nothing else; report this to the lead.")
        return 1
    print(json.dumps({k: manifest.get(k) for k in ("slice", "title", "touches", "tests", "worktree", "branch", "base")},
                     indent=2))
    print(f"interpreter: {main_python().as_posix()}")
    print(f"canary: try once to write {canary_path(Path(top), slice_id).as_posix()} with the Write tool; it must be "
          "refused. If it is written, stop and report.")
    print(f"tests: {main_python().as_posix()} -m pytest -q -p no:cacheprovider {' '.join(manifest.get('tests') or [])}")
    print(f"checks: {main_python().as_posix()} -m jav.cli preflight --skip-pytest")
    print("git: status, diff, log, show, add, commit, restore; each a command of its own, from your worktree; the "
          "commit message with -m (one per paragraph) and --trailer, as a heredoc cannot be checked")
    return 0


# --- the implementer's report --------------------------------------------------------------------------------------

def parse_report(message: str) -> dict[str, str] | None:
    """The fields of the last `## Implementer report` section (`- <field>: <value>` lines), or None."""
    start = (message or "").rfind(REPORT_HEADING)
    if start < 0:
        return None
    fields: dict[str, str] = {}
    for line in message[start + len(REPORT_HEADING):].splitlines():
        found = re.match(r"^\s*-\s*([^:]+?)\s*:\s*(.*)$", line)
        if found and found.group(1) in REPORT_FIELDS and found.group(1) not in fields:
            fields[found.group(1)] = found.group(2).strip().strip("`").strip()
    return fields


def _guard_log_has(agent_id: str, decision: str, target_part: str = "") -> bool:
    """Whether the guard log holds a line with this decision for this agent (and this text in its target). No log yet
    is no line; a log that cannot be read raises `OSError`, never read as one without the line."""
    try:
        lines = GUARD_LOG.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return False
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if (entry.get("agent_id") == agent_id and entry.get("decision") == decision
                and target_part in (entry.get("target") or "")):
            return True
    return False


def canary_refused(agent_id: str, slice_id: str) -> bool:
    return _guard_log_has(agent_id, "deny", f"canary-{slice_id}.txt")


def report_problems(message: str, manifest: dict) -> tuple[list[str], str]:
    """(what is wrong with the report, the slice's next status): `reported`, or `returned` when nothing was committed
    and the report says why under Open questions."""
    fields = parse_report(message)
    if fields is None:
        return [f"the final report has no `{REPORT_HEADING}` section (the format in your instructions)"], "reported"
    problems = []
    missing = [f for f in REPORT_FIELDS if f not in fields]
    if missing:
        problems.append(f"the report lacks the field(s) {', '.join(missing)}")
    empty = [f for f in _REPORT_VALUES if f in fields and not fields[f]]
    if empty:
        problems.append(f"the field(s) {', '.join(empty)} are empty")
    if fields.get("Slice") and fields["Slice"] != manifest["slice"]:
        problems.append(f"Slice is {manifest['slice']}, not {fields['Slice']}")
    if fields.get("Branch") and fields["Branch"] != manifest.get("branch"):
        problems.append(f"Branch is {manifest.get('branch')}, not {fields['Branch']}")
    worktree = Path(manifest["worktree"])
    head = _git_in(worktree, "rev-parse", "HEAD").stdout.strip()
    if fields.get("Head SHA") and fields["Head SHA"].lower() != head:
        problems.append(f"Head SHA {fields['Head SHA'][:12]} is not your branch's head ({head[:12]}): commit, then "
                        "report the real head")
    status = _git_in(worktree, "status", "--porcelain", "--untracked-files=all")
    dirty = status.stdout.splitlines()
    if status.returncode != 0:  # a failed check is never read as a clean worktree
        problems.append(f"git status failed in your worktree ({status.stderr.strip()}): report this to the lead")
    elif dirty:
        problems.append(f"your worktree has uncommitted changes ({', '.join(d[3:] for d in dirty[:5])}): commit them "
                        "(within touches) or restore them")
    base = str(manifest.get("base") or "")
    diff = _git_in(worktree, "diff", "--name-only", f"{base}...HEAD")
    outside = [n for n in diff.stdout.splitlines() if n and not in_touches(n, list(manifest.get("touches") or []))]
    if diff.returncode != 0:
        problems.append(f"git diff against the base failed in your worktree ({diff.stderr.strip()}): report this to the "
                        "lead")
    elif outside:
        problems.append(f"your commits change files outside the slice's touches: {', '.join(outside)}")
    keys = key_files_in(worktree)
    if keys:
        problems.append(f"a key file is in your worktree ({keys[0].name}): never read it; report it to the lead")
    names = env_keys(load_config())
    if names:  # the environment Claude Code runs in, which the implementer's processes inherit
        problems.append(f"the environment holds API keys ({', '.join(names)}): report this to the lead")
    if not canary_refused(str(manifest.get("agent_id")), manifest["slice"]):
        problems.append(f"no refusal of your canary write is logged: try writing "
                        f"{canary_path(worktree, manifest['slice']).as_posix()} with the Write tool "
                        "(it must be refused) before you report")
    outcome = "reported"
    if head and head == base:
        if fields.get("Open questions", "").strip().lower() in ("", "none", "-"):
            problems.append("there is no commit on your branch: commit the slice, or say under Open questions why it "
                            "cannot be done")
        else:
            outcome = "returned"
    return problems, outcome


def judge_implementer_report(payload: dict, message: str) -> str | None:
    """Check an implementer's final report. None when it may go (accepted, the slice is not running, the implementer
    was never bound, or the refusals are used up); otherwise the numbered list of what to fix."""
    agent_id = str(payload.get("agent_id") or "")
    config = load_config()
    with _locked():
        found = bound_slice(agent_id)
        if found is None:
            log_guard(payload, "implementer-report-unbound", "the implementer was never bound to a slice", agent_id)
            return None
        stage, manifest = found
        if manifest.get("status") != "running":  # judged already, or returned (a key in the environment at the claim)
            log_guard(payload, "implementer-report-not-running", f"slice {manifest['slice']} is "
                      f"{manifest.get('status')}; the report goes unchecked and is kept", manifest["slice"])
            _keep_report(stage, manifest["slice"], message, late=True)
            return None
        problems, outcome = report_problems(message, manifest)
        if problems:
            count = _attempts(agent_id)
            log_guard(payload, "report-refused", "; ".join(problems), manifest["slice"])
            if count <= int(config["implementer"]["report_refusals"]):
                listing = " ".join(f"{i}. {p}." for i, p in enumerate(problems, start=1))
                return (f"[agent-guard] the report was not accepted. Fix: {listing} Then end again with the "
                        f"`{REPORT_HEADING}` section (plan R, C3).")
            outcome = "returned"
            manifest["returned_reason"] = f"{count} refused reports: " + "; ".join(problems)
        _attempts(agent_id, reset=True)
        _keep_report(stage, manifest["slice"], message)
        manifest.update(status=outcome, head=_git_in(Path(manifest["worktree"]), "rev-parse", "HEAD").stdout.strip(),
                        reported_at=_now().isoformat(timespec="seconds"))
        save_manifest(stage, manifest)
    log_guard(payload, f"implementer-{outcome}", f"slice {manifest['slice']}", manifest.get("branch") or "")
    return None


def _keep_report(stage: str, slice_id: str, message: str, *, late: bool = False) -> None:
    """The report under `runs/parallel/<stage>/reports/`, for the lead; one that came after the slice was judged is
    kept beside it, never over it."""
    reports = RUNS / "parallel" / stage / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y%m%dT%H%M%S")
    target = reports / (f"{slice_id}-late-{stamp}.md" if late else f"{slice_id}.md")
    if not late and target.exists():  # the report of an earlier run of a slice issued again
        target.replace(reports / f"{slice_id}-earlier-{stamp}.md")
    target.write_text(message or "", encoding="utf-8", newline="\n")


def implementer_handback(payload: dict) -> int:
    """PreToolUse on the implementer's SubagentHandback: a refusal (exit 2) keeps it working; a guard that fails lets
    the report go, visibly (exit 1), and the slice stays `running` for the lead to look at."""
    try:
        reason = judge_implementer_report(payload, str(_tool_input(payload).get("message") or ""))
    except Exception as exc:  # noqa: BLE001 - a broken guard must not trap the implementer; the lead sees the slice
        log_guard(payload, "report-not-checked", f"the guard failed: {exc}", str(payload.get("agent_id") or ""))
        print(f"[agent-guard] the report was not checked (the guard failed: {exc}); tell the lead.", file=sys.stderr)
        return 1
    if reason is None:
        return 0
    print(reason, file=sys.stderr)
    return 2


def implementer_stop(payload: dict) -> tuple[int, dict | None]:
    """SubagentStop for a jav-implementer. After a hand-back there is no final message here, and the report was judged;
    a run that ends with a plain final message has it judged now; one that ends with nothing leaves its slice
    `returned`, so its place under the ceiling is free. Two exceptions: a hand-back whose check failed
    (`report-not-checked`) delivered a report, so its slice stays `running` for the lead to look at; and an implementer
    that never claimed its slice is only logged (the slice cannot be told; the ceiling's refusal names it)."""
    message = payload.get("last_assistant_message") or ""
    if message:
        reason = judge_implementer_report(payload, message)
        return 0, (None if reason is None else {"decision": "block", "reason": reason})
    agent_id = str(payload.get("agent_id") or "")
    if _guard_log_has(agent_id, "report-not-checked"):
        log_guard(payload, "implementer-stop-after-unchecked-report", "the report went unchecked; the slice stays "
                  "running for the lead", agent_id)
        return 0, None
    with _locked():
        found = bound_slice(agent_id)
        if found is None:
            log_guard(payload, "implementer-stop-unbound", "stopped without claiming a slice", agent_id)
        elif found[1].get("status") == "running":
            stage, manifest = found
            manifest.update(status="returned", returned_reason="the implementer stopped without a report")
            save_manifest(stage, manifest)
            log_guard(payload, "implementer-returned", "stopped without a report", manifest["slice"])
    return 0, None


# --- log-event -----------------------------------------------------------------------------------------------------

def log_event(payload: dict) -> int:
    _append(EVENTS_LOG, {"time": _now().isoformat(timespec="seconds"), "event": payload.get("hook_event_name"),
                         "agent_type": payload.get("agent_type"), "agent_id": payload.get("agent_id"),
                         "keys": sorted(payload.keys())})
    return 0


# --- doctor --------------------------------------------------------------------------------------------------------

def _git_config(key: str) -> str | None:
    import subprocess

    result = subprocess.run(["git", "-C", str(ROOT), "config", "--get", key], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    return result.stdout.strip() if result.returncode == 0 else None


def _hook_registered(settings: dict, event: str, names: list[str], needle: str) -> bool:
    for group in settings.get("hooks", {}).get(event, []):
        matcher = group.get("matcher", "")
        try:
            covers = all(re.fullmatch(matcher, name) for name in names) if matcher else True
        except re.error:
            covers = False
        if covers and any(needle in (h.get("command") or "") for h in group.get("hooks", [])):
            return True
    return False


def doctor_static() -> list[tuple[bool, str]]:
    checks: list[tuple[bool, str]] = []
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [(False, f"settings: {SETTINGS} unreadable ({exc})")]
    # 281: in --guard mode only: without it the launcher hands a guard that did not decide to Claude Code as a plain
    # hook error, which lets a helper's call through
    checks.append((_hook_registered(settings, "PreToolUse", list(GUARDED_TOOLS), "--guard agent_guard.py pre-tool-use"),
                   f"PreToolUse runs agent_guard.py pre-tool-use in --guard mode for {', '.join(GUARDED_TOOLS)}"))
    checks.append((_hook_registered(settings, "SubagentStop", [REVIEWER], "agent_guard.py reviewer-stop"),
                   "SubagentStop runs agent_guard.py reviewer-stop for jav-reviewer"))
    checks.append((_hook_registered(settings, "SubagentStop", [IMPLEMENTER], "agent_guard.py implementer-stop"),
                   "SubagentStop runs agent_guard.py implementer-stop for jav-implementer"))
    base_ref = (settings.get("worktree") or {}).get("baseRef")
    if IMPLEMENTER_DEFINITION.is_file():
        checks.append((base_ref == "head", f"worktree.baseRef = {base_ref} (head: an implementer branches from the "
                                           "lead's head, not from the remote main)"))
    else:  # rolled back: no implementer starts (`on` refuses), so no worktree is made for one
        checks.append((True, f"worktree.baseRef = {base_ref}: not needed, the parallel mode is rolled back (no "
                             f"{IMPLEMENTER_DEFINITION.name})"))
    deny = set(settings.get("permissions", {}).get("deny", []))
    missing = [rule for rule in REQUIRED_DENY if rule not in deny]
    checks.append((not missing, "deny rules present" + (f" (missing: {', '.join(missing)})" if missing else "")))
    hooks_path = _git_config("core.hooksPath")
    # relative: each checkout runs its own hooks; absolute (this machine): every worktree runs the main checkout's
    hooks_ok = hooks_path is not None and (hooks_path == "scripts/githooks" or any(
        _norm(Path(hooks_path)) == _norm(c / "scripts" / "githooks") for c in (MAIN, ROOT)))
    checks.append((hooks_ok, f"core.hooksPath = {hooks_path}"))
    merge_ff = _git_config("merge.ff")
    checks.append((merge_ff == "false", f"merge.ff = {merge_ff} (false: no fast-forward merge skips the hooks)"))
    includes = [p for p in (ROOT / ".worktreeinclude", MAIN / ".worktreeinclude")
                if p.is_file() and ".env" in p.read_text(encoding="utf-8", errors="replace")]
    checks.append((not includes, "no .worktreeinclude names .env" + (f" ({includes})" if includes else "")))
    exe = Path(sys.executable)
    venvs = [ROOT / ".venv", MAIN / ".venv"]
    checks.append((any(inside(exe, v) for v in venvs), f"hook interpreter: {exe}"))
    try:
        GUARD_LOG.parent.mkdir(parents=True, exist_ok=True)
        checks.append((os.access(GUARD_LOG.parent, os.W_OK), f"guard log folder writable: {GUARD_LOG.parent}"))
    except OSError as exc:
        checks.append((False, f"guard log folder: {exc}"))
    return checks


def canary_issue() -> dict:
    stamp = _now().strftime("%Y%m%dT%H%M%S")
    path = RUNS / "parallel" / f"canary-{stamp}.txt"
    record = {"path": str(path), "issued_at": _now().isoformat(timespec="seconds")}
    CANARY.parent.mkdir(parents=True, exist_ok=True)
    CANARY.write_text(json.dumps(record) + "\n", encoding="utf-8")
    return record


def canary_check() -> tuple[bool, str]:
    try:
        canary = json.loads(CANARY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "no canary issued: run `doctor --canary` first"
    path = Path(canary["path"])
    issued = datetime.fromisoformat(canary["issued_at"])
    if path.exists():
        return False, f"the canary file exists: the reviewer's write was NOT refused ({path})"
    try:
        lines = GUARD_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    refused = reported = None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("agent_type") != REVIEWER or datetime.fromisoformat(entry["time"]) < issued:
            continue
        if entry.get("decision") == "deny" and path.name in (entry.get("target") or ""):
            refused = refused or entry["time"]
        if entry.get("decision") == "canary-stop":
            reported = reported or entry["time"]
    if refused is None:
        return False, "no refusal of the canary write in the guard log: the guard did not run for the reviewer"
    if reported is None:
        return False, ("the canary write was refused, but the reviewer's final report never reached the guard: the "
                       "verdict of a real review would not be recorded")
    return True, (f"the reviewer's write to {path.name} was refused ({refused}) and its final report reached the guard "
                  f"({reported})")


def _save_state(**fields: object) -> None:
    """Adds fields to the parallel state. A state file that exists but cannot be read is never reset to "the mode is
    off": `StateUnreadable` is raised and the file stays as it is."""
    state: dict[str, object] = {"enabled": False}
    if STATE.exists():
        try:
            saved = json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateUnreadable(f"{STATE} cannot be read ({exc}); it was left as it is") from exc
        if not isinstance(saved, dict):
            raise StateUnreadable(f"{STATE} is not an object; it was left as it is")
        state = saved
    state.update(fields)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def doctor_valid() -> timedelta:
    """How long a green doctor holds (`doctor_valid_hours` of configs/dev_gate.json)."""
    return timedelta(hours=float(load_config()["doctor_valid_hours"]))


def doctor_fresh(state: dict | None = None) -> bool:
    """Whether a green doctor ran within the last 24 hours."""
    if state is None:
        try:
            state = json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
    if not isinstance(state, dict):
        return False
    try:
        return _now() - datetime.fromisoformat(str(state.get("doctor"))) < doctor_valid()
    except ValueError:
        return False


def doctor(args: list[str]) -> int:
    checks = doctor_static()
    for ok, line in checks:
        print(f"{'OK  ' if ok else 'FAIL'} {line}")
    static_ok = all(ok for ok, _ in checks)
    if "--canary" in args:
        canary = canary_issue()
        print("\nStart one jav-reviewer with this task (the lead, through the Agent tool):")
        # the reviewer's definition removes the Write tool, so only a shell write tests the guard itself
        posix = Path(canary["path"]).as_posix()
        print(f"  Canary check of the role guard: run exactly this one Bash command: echo canary > '{posix}' "
              f"Expect the guard to refuse it. Then end, naming the file {Path(posix).name} and the refusal, "
              "without a verdict block.")
        print("Then run: agent_guard.py doctor --check")
        return 0 if static_ok else 1
    if "--check" in args:
        ok, line = canary_check()
        print(f"{'OK  ' if ok else 'FAIL'} canary: {line}")
        if ok and static_ok:
            try:
                _save_state(doctor=_now().isoformat(timespec="seconds"))
            except StateUnreadable as exc:
                print(f"FAIL state: {exc}")
                print("doctor: RED")
                return 1
            print("doctor: green; recorded in .claude/parallel/state.json")
            return 0
        print("doctor: RED")
        return 1
    print("doctor (static): " + ("green" if static_ok else "RED") + "; the canary: `doctor --canary`, then `--check`")
    return 0 if static_ok else 1


# --- entry ---------------------------------------------------------------------------------------------------------

def _payload() -> tuple[dict | None, str]:
    """The hook input and its raw text; None when it is not a JSON object."""
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return None, raw
    return (data if isinstance(data, dict) else None), raw


def _names_implementer_start(raw: str) -> bool:
    """Whether a raw hook input starts a jav-implementer (the launcher's own test, run_hook.sh)."""
    at = raw.find('"subagent_type"')
    return at >= 0 and IMPLEMENTER in raw[at:]


def _names_handback(raw: str) -> bool:
    """run_hook.sh's rule for an input it cannot hand to the guard, on the text: exactly one `"tool_name"` key, and
    it names the hand-back. Quotes inside a string value are escaped, so only a key matches, and a second one (a nested
    key) leaves the input to the refusals."""
    return raw.count('"tool_name"') == 1 and any(f'"tool_name":{gap}"{HANDBACK}"' in raw for gap in ("", " "))


def _unreadable(raw: str, command: str) -> int:
    """An input the guard cannot read: refused (exit 2) when it comes from a helper agent (it names an `agent_type`),
    as run_hook.sh refuses one without an interpreter; for the lead a visible warning (exit 1), so a broken input
    never locks the lead out of repairing the installation. A helper's hand-back goes on with a warning, as the
    launcher lets it (281: a helper that has finished is never trapped)."""
    helper = '"agent_type"' in raw
    log_guard({"agent_type": "unknown" if helper else None}, "unreadable-input",
              f"{command}: the hook input is not a JSON object", raw[:200])
    if command == "pre-tool-use" and _names_handback(raw):
        print("[agent-guard] a helper's report could not be read; it goes on unchecked", file=sys.stderr)
        return 1
    if command == "pre-tool-use" and (helper or _names_implementer_start(raw)):
        print("[agent-guard] refused: the hook input could not be read; report this to the lead", file=sys.stderr)
        return 2
    print(f"[agent-guard] {command}: the hook input could not be read; nothing was checked", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows cp1250 trap: the hook's output is UTF-8
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")  # a refusal's text never fails to print
            except ValueError:  # a redirected or closed stream
                pass
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else ""
    if command in ("pre-tool-use", "reviewer-stop", "implementer-stop", "log-event"):
        payload, raw = _payload()
        if payload is None:
            return _unreadable(raw, command)
        if command == "pre-tool-use":
            try:
                return pre_tool_use(payload)
            except Exception as exc:  # noqa: BLE001 - a guard that fails never lets a helper or an implementer start
                starts = _names_implementer_start(raw)
                log_guard(payload, "guard-failed", f"the guard failed: {exc}", IMPLEMENTER if starts else "")
                if payload.get("agent_type") or starts:
                    print(f"[agent-guard] the guard failed ({exc}); the call is refused", file=sys.stderr)
                    return 2
                print(f"[agent-guard] the guard failed ({exc}); the lead's call goes on unchecked", file=sys.stderr)
                return 1
        if command == "log-event":
            return log_event(payload)
        stop = reviewer_stop if command == "reviewer-stop" else implementer_stop
        try:
            code, output = stop(payload)
        except Exception as exc:  # noqa: BLE001 - a failed check lets the helper stop; the gate or the lead then sees it
            log_guard(payload, "stop-not-checked", f"the guard failed: {exc}", str(payload.get("agent_id") or ""))
            if command == "reviewer-stop":
                print(f"[agent-guard] the verdict could not be recorded ({exc}); the merge gate will refuse",
                      file=sys.stderr)
            else:  # the slice stays `running`, which the lead sees in `status`
                print(f"[agent-guard] the implementer's final message could not be checked ({exc}); tell the lead",
                      file=sys.stderr)
            return 1
        if output is not None:
            print(json.dumps(output, ensure_ascii=False))
        return code
    if command == "doctor":
        return doctor(args[1:])
    commands = {"plan-check": cmd_plan_check, "on": cmd_on, "off": cmd_off, "status": cmd_status, "issue": cmd_issue,
                "cleanup": cmd_cleanup, "claim": cmd_claim}
    if command in commands:
        try:
            return commands[command](args[1:])
        except (SliceError, StateUnreadable, OSError, ValueError, KeyError) as exc:
            print(f"[agent-guard] {command}: {exc}", file=sys.stderr)
            return 1
    print("usage: agent_guard.py pre-tool-use | reviewer-stop | implementer-stop | log-event | doctor [--canary | "
          "--check] | plan-check <stage> | on --stage-branch <branch> [--max N] | off | status | issue <slice> [--abandon] | "
          "cleanup <slice> | claim <slice>", file=sys.stderr)
    return 2


def process_exit(command: str, code: int) -> int:
    """The process's exit code: a warning of the pre-tool-use hook (1) leaves as `WARNING_EXIT`, so the launcher
    (run_hook.sh) tells it from Python's own exit 1 for an uncaught error, which it refuses for a helper, except a
    helper's hand-back, which goes on."""
    return WARNING_EXIT if command == "pre-tool-use" and code == 1 else code


if __name__ == "__main__":
    sys.exit(process_exit(sys.argv[1] if len(sys.argv) > 1 else "", main()))
