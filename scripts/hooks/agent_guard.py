"""The role guard of a Claude Code session (281, plan R, contracts C1, C5 and C10).

Plain-language summary: the lead session may hand work to helper agents. This script, run by Claude Code's own hooks,
makes each helper keep to its role. A reviewer may only read and run a short list of read-only commands; any other
helper may not write into the repository or its worktrees. When a reviewer finishes, the script itself records its
verdict, so the author of the code never writes the verdict that lets the code through. `doctor` proves that the
guard really runs: a hook that is not registered, or a missing interpreter, would otherwise fail silently.

Subcommands (the hooks are registered in `.claude/settings.json`, through `scripts/hooks/run_hook.sh`):

- `pre-tool-use` (PreToolUse: Edit, Write, NotebookEdit, Bash, PowerShell, Agent, SubagentHandback) decides by the
  input's `agent_type`. The lead (no `agent_type`) is let through, except an Agent call that starts a
  `jav-implementer` outside the parallel mode. `jav-reviewer`: no writing tool, no PowerShell, no Agent, Bash only on
  the read-only list of `configs/dev_gate.json`. `jav-implementer`: refused until its guard arrives (plan R, R5). Any
  other helper: no Edit, Write or NotebookEdit inside the repository or its worktrees. A refusal exits with code 2 and
  is logged to `runs/parallel/guard.log` of the main checkout (best effort: a log that cannot be written does not undo
  a refusal). An input that is not a JSON object is refused for a helper agent and warned about for the lead.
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
program written to get around it (plan R, part 15). The hard limits are elsewhere: no keys in a worktree, the deny
rules of the settings file and the git-level merge gate.

Standard library only: the hooks run before any project package is importable.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the checkout the session runs from (the lead's folder)
CONFIG = ROOT / "configs" / "dev_gate.json"
SETTINGS = ROOT / ".claude" / "settings.json"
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
    folder of the linked worktrees (`<main>_worktrees`). A bound implementer's own worktree becomes the exception with
    its guard (plan R, R5); until then every implementer call is refused."""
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
    if any(not seg for seg in segments) or any("=" in seg[0] and "/" not in seg[0] for seg in segments):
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

def parallel_enabled() -> bool:
    try:
        return bool(json.loads(STATE.read_text(encoding="utf-8")).get("enabled"))
    except (OSError, ValueError):
        return False


def decide(payload: dict, config: dict) -> tuple[bool, str, str]:
    """(allowed, reason, target) for one tool call."""
    agent = payload.get("agent_type")
    tool = payload.get("tool_name") or ""
    tool_input = _tool_input(payload)
    if not agent:  # the lead
        if tool == "Agent" and tool_input.get("subagent_type") == IMPLEMENTER and not parallel_enabled():
            return False, ("a jav-implementer starts only in the parallel mode, with an issued slice "
                           "(agent_guard.py on; plan R, R5)"), IMPLEMENTER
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
        return False, ("the jav-implementer's guard is not built yet (plan R, R5); stop and report to the lead"), tool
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
        if reason is None:
            return 0
        log_guard(payload, "deny", reason, command)
        print(f"[agent-guard] refused: {reason}", file=sys.stderr)
        return 2
    if payload.get("tool_name") == HANDBACK and payload.get("agent_type") == REVIEWER:
        return reviewer_handback(payload)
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
            print(f"[agent-guard] the guard failed ({exc}); the call is refused. Report this to the lead.", file=sys.stderr)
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
    import subprocess

    return subprocess.run(["git", "-C", str(MAIN), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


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
    checks.append((_hook_registered(settings, "PreToolUse", list(GUARDED_TOOLS), "agent_guard.py pre-tool-use"),
                   f"PreToolUse runs agent_guard.py pre-tool-use for {', '.join(GUARDED_TOOLS)}"))
    checks.append((_hook_registered(settings, "SubagentStop", [REVIEWER], "agent_guard.py reviewer-stop"),
                   "SubagentStop runs agent_guard.py reviewer-stop for jav-reviewer"))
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


class StateUnreadable(RuntimeError):
    """The parallel state file exists but cannot be read."""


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


def _unreadable(raw: str, command: str) -> int:
    """An input the guard cannot read: refused (exit 2) when it comes from a helper agent (it names an `agent_type`),
    as run_hook.sh refuses one without an interpreter; for the lead a visible warning (exit 1), so a broken input
    never locks the lead out of repairing the installation."""
    helper = '"agent_type"' in raw
    log_guard({"agent_type": "unknown" if helper else None}, "unreadable-input",
              f"{command}: the hook input is not a JSON object", raw[:200])
    if command == "pre-tool-use" and helper:
        print("[agent-guard] refused: the hook input could not be read; report this to the lead", file=sys.stderr)
        return 2
    print(f"[agent-guard] {command}: the hook input could not be read; nothing was checked", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows cp1250 trap: the hook's output is UTF-8
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except ValueError:  # a redirected or closed stream
                pass
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else ""
    if command in ("pre-tool-use", "reviewer-stop", "log-event"):
        payload, raw = _payload()
        if payload is None:
            return _unreadable(raw, command)
        if command == "pre-tool-use":
            return pre_tool_use(payload)
        if command == "log-event":
            return log_event(payload)
        try:
            code, output = reviewer_stop(payload)
        except Exception as exc:  # noqa: BLE001 - a failed recording lets the reviewer stop; the gate then refuses
            print(f"[agent-guard] the verdict could not be recorded ({exc}); the merge gate will refuse", file=sys.stderr)
            return 1
        if output is not None:
            print(json.dumps(output, ensure_ascii=False))
        return code
    if command == "doctor":
        return doctor(args[1:])
    print("usage: agent_guard.py pre-tool-use | reviewer-stop | log-event | doctor [--canary | --check]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
