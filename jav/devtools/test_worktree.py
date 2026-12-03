"""The full test suite in a separate git worktree (231, DECISIONS 231): `python -m jav.cli test-worktree`.

Plain-language summary: the full Python and UI test suites take about five minutes, and while they run nobody may
change the code, because the tests read the working tree. This command copies the current state of the work (the
checked-out commit plus every changed and new file) into a second working tree next to the project and runs both
suites there, so work goes on in the main folder meanwhile. The local-only inputs some tests need (the OCR language
data, the UI's installed packages, the internal documents) are linked or copied in, so the result is the same as in
the main folder. Each run's raw outputs are kept under `runs/test-worktree/<timestamp>/`.

- `prepare()` makes or refreshes the test worktree: the checked-out commit, the changed and new files copied, the
  deleted ones removed, the local-only inputs in place.
- `run()` prepares it and runs pytest and the UI checks there with the main folder's Python (`jav/devtools/preflight.py`
  `run_pytest` and `run_ui_checks`, side by side), with the legacy project's location set, since its default is the
  folder next to the project.
- 286: on a machine short of memory a whole run was stopped by the machine, so the suite can also run in parts, one
  after another (`part` / `ui_part`, each well under ten minutes). Before a run the command says the free memory and
  the running Python and Node processes (`memory_note`); each run keeps a record of the code state it tested
  (`state_digest`), and the end of a run says which parts of that state are green so far (`coverage`).

Layer: development tool; it runs git and the test runners, never the store.
"""

from __future__ import annotations

import csv
import hashlib
import os
import shutil
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from jav.core import doc_scope, jsonfile
from jav.core.config import LEGACY_ROOT_ENV, OLD_PROJECT_ROOT, PROJECT_ROOT
from jav.core.digest import file_sha256
from jav.devtools import preflight

WORKTREE = PROJECT_ROOT.parent / f"{PROJECT_ROOT.name}_worktrees" / "test-run"
RUNS = PROJECT_ROOT / "runs" / "test-worktree"
LINKED = ("tools/tessdata", "ui/node_modules")  # large, local-only and only read by the tests: linked, not copied
# 286 (the test run on a machine short of memory): a part of the Python tests runs in at most this many processes
# (plan 285's parts ran with three, each under ten minutes); a whole run takes about this much free memory (six test
# processes at their peak, the UI's tests and type check beside them); a run's record for `coverage`
PART_TEST_WORKERS = 3
MAX_PARTS = 64
WHOLE_RUN_GB = preflight.MAX_TEST_WORKERS * preflight.GB_PER_TEST_WORKER + 2.0
RECORD = "record.json"
WATCHED_PROCESSES = ("python", "node")
PROCESS_LIST_TIMEOUT_S = 30  # a process list that does not answer must not hold the run before it starts


class WorktreeError(RuntimeError):
    """The test worktree could not be made or refreshed."""


def _git(*args: str, cwd: Path = PROJECT_ROOT) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise WorktreeError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def changed_paths(root: Path = PROJECT_ROOT) -> tuple[list[str], list[str]]:
    """The work beyond the checked-out commit, as paths relative to `root`: (changed or new files, deleted files).
    Ignored files are not part of it."""
    # 265 (code review TOOL-02): without rename detection, so a renamed file's old path counts as deleted (it stayed in
    # the test worktree, and the suite could pass on a file the work no longer has)
    tracked = [p for p in _git("diff", "--name-only", "--no-renames", "-z", "HEAD", cwd=root).split("\0") if p]
    new = [p for p in _git("ls-files", "--others", "--exclude-standard", "-z", cwd=root).split("\0") if p]
    present = sorted({p for p in tracked + new if (root / p).is_file()})
    deleted = sorted({p for p in tracked if not (root / p).exists()})
    return present, deleted


def _link(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":  # a directory junction needs no special right on Windows
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(target), str(source)], capture_output=True, text=True)
        if r.returncode != 0:
            raise WorktreeError(f"junction {target} -> {source}: {(r.stderr or r.stdout).strip()}")
    else:
        target.symlink_to(source, target_is_directory=True)


def _internal_docs(worktree: Path, root: Path) -> None:
    """The internal documents, copied: a few tests read them, and git does not carry them (070)."""
    for path in doc_scope.internal_doc_files(root):
        target = worktree / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def prepare(worktree: Path = WORKTREE, root: Path = PROJECT_ROOT) -> tuple[Path, str, int]:
    """Makes or refreshes the test worktree of `root`; returns (its path, the commit, the number of changed files
    copied)."""
    if worktree.resolve() == root.resolve() or root.resolve() in worktree.resolve().parents:
        raise WorktreeError(f"the test worktree may not be the project or inside it: {worktree}")
    head = _git("rev-parse", "HEAD", cwd=root).strip()
    if not (worktree / ".git").exists():
        _git("worktree", "add", "--detach", str(worktree), head, cwd=root)
    else:
        _git("checkout", "--detach", "--force", head, cwd=worktree)
        _git("clean", "-fdq", cwd=worktree)  # untracked, not ignored files only: the links and the copies stay
    present, deleted = changed_paths(root)
    for rel in present:
        target = worktree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, target)
    for rel in deleted:
        (worktree / rel).unlink(missing_ok=True)
    for rel in LINKED:
        if (root / rel).is_dir() and not (worktree / rel).exists():
            _link(root / rel, worktree / rel)
    _internal_docs(worktree, root)
    return worktree, head, len(present) + len(deleted)


def parse_part(text: str) -> tuple[int, int]:
    """286: `K/N` (the K-th of N parts) as a pair; ValueError unless 1 <= K <= N <= `MAX_PARTS`."""
    k, sep, n = text.strip().partition("/")
    if not sep or not k.isdigit() or not n.isdigit():
        raise ValueError(f"a part is K/N, for example 3/8: {text!r}")
    part = int(k), int(n)
    if not 1 <= part[0] <= part[1] <= MAX_PARTS:
        raise ValueError(f"a part needs 1 <= K <= N <= {MAX_PARTS}: {text!r}")
    return part


def part_files(root: Path, part: tuple[int, int]) -> list[str]:
    """286: the test files of one part of the Python suite, as paths relative to `root`: every file pytest collects
    under `tests/` (its default names), sorted, and dealt out in turn, so each part gets fast and slow modules alike
    and the N parts together are the whole suite, each file in exactly one. More parts than files are refused (an
    empty part would make pytest run the whole suite)."""
    k, n = part
    every = sorted({p.relative_to(root).as_posix() for pattern in ("test_*.py", "*_test.py")
                    for p in (root / "tests").rglob(pattern)})
    if n > len(every):
        raise WorktreeError(f"{n} parts for {len(every)} test file(s): give at most {len(every)}")
    return every[k - 1::n]


def state_digest(root: Path = PROJECT_ROOT) -> str:
    """286: the code state a run tests: the checked-out commit and the content of every changed, new or deleted file.
    Parts run one after another count together only when they tested the same state."""
    h = hashlib.sha256(_git("rev-parse", "HEAD", cwd=root).strip().encode())
    present, deleted = changed_paths(root)
    for rel in present:
        h.update(b"\0F" + rel.encode() + b"\0" + file_sha256(root / rel).encode())
    for rel in deleted:
        h.update(b"\0D" + rel.encode())
    return h.hexdigest()[:16]


def count_processes(names: Iterable[str]) -> dict[str, int]:
    """286: how many of the given process names belong to each of `WATCHED_PROCESSES` (`python.exe`, `pythonw`,
    `python3.12` count as python)."""
    counts: dict[str, int] = dict.fromkeys(WATCHED_PROCESSES, 0)
    for name in names:
        low = name.strip().lower().removesuffix(".exe")
        for watched in WATCHED_PROCESSES:
            if low.startswith(watched):
                counts[watched] += 1
    return counts


def running_processes() -> dict[str, int] | None:
    """286: the machine's running Python and Node processes (a stopped run can leave its test processes behind, each
    holding memory); None when the process list cannot be read."""
    windows = os.name == "nt"
    cmd = ["tasklist", "/FO", "CSV", "/NH"] if windows else ["ps", "-A", "-o", "comm="]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=PROCESS_LIST_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):  # no such program, or it did not answer in time
        return None
    if r.returncode != 0:
        return None
    return count_processes(parse_process_list(r.stdout, windows=windows))


def parse_process_list(text: str, *, windows: bool) -> list[str]:
    """286: the process names in a process list: `tasklist /FO CSV /NH`'s first column on Windows, otherwise the
    programs `ps -A -o comm=` names (a path's last part)."""
    if windows:
        return [row[0] for row in csv.reader(text.splitlines()) if row]
    return [PurePosixPath(line.strip()).name for line in text.splitlines() if line.strip()]


def memory_note(*, in_parts: bool) -> str:
    """286: said before a run starts: the free memory and the running Python and Node processes, and, when the free
    memory is under what a whole run takes (`WHOLE_RUN_GB`), the advice to run it in parts. Only advice: the run goes
    on either way (a whole run short of memory was stopped by the machine four times on 2026-12-01)."""
    free = preflight.available_memory_gb()
    said = [f"memory: {free:.1f} GB free" if free is not None else "memory: the free amount is unknown"]
    running = running_processes()
    if running is not None:
        said.append("running: " + ", ".join(f"{name} {n}" for name, n in running.items()))
    else:  # said, as unknown memory is: a missing count must not read as none running
        said.append("running processes: unknown")
    if free is not None and free < WHOLE_RUN_GB and not in_parts:
        said.append(f"a whole run takes about {WHOLE_RUN_GB:.0f} GB and may be stopped for memory: run it in parts, "
                    "one after another (--part K/N for the Python tests, --ui-part K/N for the UI's)")
    return "; ".join(said)


def coverage(state: str, runs: Path | None = None) -> str:
    """286: what the runs kept under `runs` say about one code state: for the Python and the UI tests, whether the whole
    suite or every part of one split is green, and when both are, that the whole suite of the state is green, so the
    parts may stand for one whole run. The newest evidence wins: a part's later run replaces its earlier one, a red
    whole run withdraws every split recorded before it, and a red part withdraws an earlier green whole run and the
    other splits recorded before it (their parts may hold its tests), keeping only the other parts of its own split."""
    records, unreadable = [], 0
    for path in sorted((runs or RUNS).glob(f"*/{RECORD}")):
        record = _read_record(path)
        if record is None:  # it could be a newer red run of this state: said, and no whole-suite claim beside it
            unreadable += 1
        elif record.get("state") == state:
            records.append(record)
    # by when each run finished, in seconds since the epoch: the folders are named in local time, which goes back an
    # hour once a year (a record without the time sorts first, in its folder's order)
    records.sort(key=lambda r: r.get("finished") if isinstance(r.get("finished"), (int, float)) else 0)
    said, complete = [], True
    for kind, label in (("python", "Python"), ("ui", "UI")):
        text, green = _coverage_of(kind, [r for r in records if r.get(kind) is not None])
        said.append(f"{label} {text}")
        complete = complete and green
    if unreadable:
        said.append(f"{unreadable} record(s) could not be read")
    return f"this code state ({state}): " + "; ".join(said) + (
        "; the whole suite is green" if complete and not unreadable else "")


def _split(which: object) -> bool:
    """A record's part `[K, N]` within range (1 <= K <= N <= `MAX_PARTS`)."""
    return (isinstance(which, list) and len(which) == 2 and all(isinstance(x, int) for x in which)
            and 1 <= which[0] <= which[1] <= MAX_PARTS)


def _coverage_of(kind: str, records: list[dict[str, object]]) -> tuple[str, bool]:
    if not records:
        return "not run", False
    whole: bool | None = None
    parts: dict[int, dict[int, bool]] = {}
    for record in records:  # oldest first, so the newest evidence is applied last
        which, ok = record[kind], record.get(f"{kind}_ok") is True
        if which == "all":
            whole = ok
            if not ok:  # a red whole run withdraws every split before it
                parts = {}
        elif _split(which):  # a split out of range proves nothing
            k, n = which
            if not ok:  # a red part withdraws an earlier green whole run and the other splits
                if whole:
                    whole = False
                parts = {m: done for m, done in parts.items() if m == n}
            parts.setdefault(n, {})[k] = ok
    if whole:
        return "whole suite green", True
    for n, done in sorted(parts.items()):
        if all(done.get(k) for k in range(1, n + 1)):
            return f"every part of {n} green", True
    valid = [r[kind] for r in records if r[kind] == "all" or _split(r[kind])]
    if not valid:
        return "not green", False
    latest = valid[-1]
    if not isinstance(latest, list):
        return "whole suite not green", False
    green = sorted(k for k, ok in parts.get(latest[1], {}).items() if ok)
    return (f"parts {', '.join(map(str, green))} of {latest[1]} green" if green else f"no part of {latest[1]} green"), False


def _read_record(path: Path) -> dict[str, object] | None:
    """286: a run's record, or None when it is missing or cannot be read (a read error, or not a JSON object)."""
    record = jsonfile.read_tolerant(path)
    return record if isinstance(record, dict) else None


def _state_of(folder: Path) -> str | None:
    record = _read_record(folder / RECORD)  # none (an older run, a stopped one): it belongs to no state
    state = record.get("state") if record is not None else None
    return state if isinstance(state, str) else None


def prune_runs(state: str | None, runs: Path | None = None) -> list[str]:
    """286: the test worktree's own pruning of its run folders: every run of the code state `state` stays (the parts of
    one split must never push each other out, however many there are), and of the others the newest
    `preflight.KEEP_LOGS`. Returns the folders removed."""
    others = [p for p in preflight.log_folders(runs or RUNS) if state is None or _state_of(p) != state]
    removed = []
    for old in others[:-preflight.KEEP_LOGS]:
        shutil.rmtree(old)
        removed.append(old.name)
    return removed


def run(*, ui: bool = True, worktree: Path = WORKTREE, part: tuple[int, int] | None = None,
        ui_part: tuple[int, int] | None = None) -> tuple[bool, list[str], Path]:
    """Runs pytest (and the UI checks) in the refreshed test worktree: (all green, report lines, the log folder). 265
    (code review TOOL-06): one full run at a time on the machine (`preflight.full_run_lock`), each in a log folder of
    its own (the process id beside the time). 286: `part` runs only that part of the Python tests (`part_files`, in at
    most `PART_TEST_WORKERS` processes) and `ui_part` only that part of the UI's; with one of them alone the other
    suite is not run, with both they run side by side. A part holds the same lock as a whole run."""
    from jav.core import lock

    if ui_part is not None and not ui:
        raise WorktreeError("a UI part runs the UI tests: it cannot go with --no-ui")
    for given in (part, ui_part):  # the command line refuses these too (`parse_part`)
        if given is not None and not 1 <= given[0] <= given[1] <= MAX_PARTS:
            raise WorktreeError(f"a part needs 1 <= K <= N <= {MAX_PARTS}: {given[0]}/{given[1]}")
    try:
        with preflight.full_run_lock():
            return _run(ui=ui, worktree=worktree, part=part, ui_part=ui_part)
    except lock.AlreadyRunning:
        raise WorktreeError("another full test run, a before/after comparison or a breakage run is going on this "
                            "machine; run one at a time") from None  # 295: a breakage run holds the lock too


def _run(*, ui: bool, worktree: Path, part: tuple[int, int] | None,
         ui_part: tuple[int, int] | None) -> tuple[bool, list[str], Path]:
    before = state_digest()
    state: str | None = before
    path, head, changed = prepare(worktree)
    if state_digest() != state:  # a file saved while the work was copied: the copy may hold either version
        state = None
    folder = RUNS / f"{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, LEGACY_ROOT_ENV: str(OLD_PROJECT_ROOT)}
    python = part is not None or ui_part is None
    with_ui = ui and (ui_part is not None or part is None)
    files = part_files(path, part) if part is not None else None
    tests_result, ui_result = preflight.run_tests(folder, root=path, env=env, python=python, ui=with_ui, files=files,
                                                  max_workers=PART_TEST_WORKERS if part is not None else None,
                                                  prune=False, shard=ui_part)
    lines = [f"commit {head[:7]} + {changed} changed file(s), worktree {path}"]
    if tests_result is None:
        lines.append("pytest: not run (a UI part)")
    else:
        which = f" part {part[0]}/{part[1]} ({len(files or [])} file(s))" if part is not None else ""
        lines.append(f"pytest{which}: {tests_result[1]}")
    if ui_result is not None:
        lines.append(f"UI: {ui_result[1]}")
    elif with_ui:
        lines.append("UI: not run (the UI's packages are not installed)")
    elif ui:
        lines.append("UI: not run (a Python part; the UI's parts go with --ui-part)")
    ok = all(result[0] for result in (tests_result, ui_result) if result is not None)
    if ui_part is not None and ui_result is None:  # a UI part that ran nothing proves nothing
        ok = False
    record = {"state": state, "commit": head,
              "python": list(part) if part is not None else ("all" if python else None),
              "python_ok": tests_result[0] if tests_result is not None else None,
              "ui": None if ui_result is None else (list(ui_part) if ui_part is not None else "all"),
              "ui_ok": ui_result[0] if ui_result is not None else None, "finished": time.time()}
    if state is not None:
        jsonfile.write_atomic(folder / RECORD, record)  # whole or not at all
        lines.append(coverage(state))
    else:
        lines.append("the work changed while it was copied: this run counts for no code state")
    (folder / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    prune_runs(state if state is not None else before)  # the runs of the state being tested stay either way
    return ok, lines, folder


__all__ = ["LINKED", "MAX_PARTS", "PART_TEST_WORKERS", "RECORD", "RUNS", "WHOLE_RUN_GB", "WORKTREE", "WorktreeError",
           "changed_paths", "count_processes", "coverage", "memory_note", "parse_part", "parse_process_list",
           "part_files", "prepare", "prune_runs", "run", "running_processes", "state_digest"]
