"""Deliberate breakages kept with a stage (284, W7): `python -m jav.devtools.breakages run <kit> [<kit> ...]`.

Plain-language summary: before a stage's head goes to the reviewers, each new switch of the code is broken once on
purpose, to prove that a test fails when it is broken (`docs/guides/DEVELOPMENT.md` §2, "Before the head is fixed").
Those breakages used to live in throw-away scripts: after a fixing round the earlier rounds' breakages had to be run
again by hand, their lines went stale as the code changed, and once a test that failed without any breakage made a
whole set look caught. A kit now keeps a stage's breakages in the repository (`tests/breakages/<stage>-<name>.json`),
and this tool runs them: it first checks that every breakage's line is still in its file exactly once (a stale line is
an error, never skipped), then runs each breakage's tests without any breakage, as they will run under it, and stops
unless they pass, and only then applies each breakage alone, runs its tests and puts the file back from its copy,
whatever happens. Only failing tests (pytest's exit code 1) catch a breakage; a collection or usage error under it
(another code) is an error of the breakage, reported with the end of pytest's output, never counted as caught.

A kit is JSON: `{"meta": {"stage": "284", "note": "..."}, "breakages": [{"id": ..., "file": ..., "old": ...,
"new": ..., "tests": [...], "why": ...}]}`. `old` is the exact text the breakage replaces (it must occur once in
`file`), `new` its replacement, `tests` the test paths or node ids that must fail with it.

286: tests under `ui/` run with the UI's own vitest (in `ui/`, through its JSON report): failing tests catch a
breakage, a test file that cannot load or no test at all is its error, as pytest's codes are read. A breakage names UI
tests or Python tests, never both. Before each breakage is applied, a note with the file's original text is written
(`runs/breakages/in-progress.json`) and removed once the file is back; a run stopped in between (the machine stopped
one for memory on 2026-12-01 and left a breakage in the source) leaves the note, and the next `run` or `check`, or
`restore`, puts the file back from it, but only when the file still holds exactly what the breakage made of it, or (311)
only the beginning of its original, as a write that stopped half way leaves it, and then (316) only while the last
commit holds that original. One run
at a time in a folder (a lock beside the note). 295: and none beside another heavy run on the machine: a run holds the
full test run's lock too (`preflight.full_run_lock`), so a full test run (`test-worktree`, `preflight`), which carries
the uncommitted changes and with them a breakage applied at that moment, and a breakage run never go side by side;
whichever comes second is refused by name.

Layer: development tool; it edits only the files a kit names, one breakage at a time, and puts each back from the copy
it read (never with git), refusing to start while such a file has uncommitted changes, so that an interrupted run is
visible in `git status`, and is put back from the note it left.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from jav.core import jsonfile, lock
from jav.core.config import PROJECT_ROOT
from jav.core.digest import text_sha256

Runner = Callable[[Sequence[str]], tuple[int, str]]  # the tests to run -> pytest's exit code (0: pass) and output
FAILED = 1  # pytest's exit code when tests ran and some failed: the only code that catches a breakage
NOT_RUN = 2  # the code a UI run gets when its tests could not run (pytest's for an interrupted or broken collection)
UI_PREFIX = "ui/"  # 286: a test under it is the UI's, run with vitest
NOTE = Path("runs") / "breakages" / "in-progress.json"  # 286: the original of the file a breakage is applied to
RUN_LOCK = Path("runs") / "breakages" / "run.lock"
KITS = Path("tests") / "breakages"  # 295: where the kits are kept; the start-up check reads every one
def heavy_run() -> str:
    """295: why a breakage run is refused beside another heavy run. 301 (T-eszkoz-or-uto-295): the lock's holders named
    once (`preflight.FULL_RUN_HOLDERS`); a function, so loading this module (the start-up check reads the kits through
    it) never loads the start-up check."""
    from jav.devtools import preflight

    return (f"{preflight.FULL_RUN_HOLDERS} in another folder holds this machine (`test-worktree`, `preflight`); run the "
            "breakages after it: a full test run carries the uncommitted changes, and with them a breakage applied at "
            "that moment")
TESTS_TIMEOUT_S = 15 * 60  # 286: one breakage's tests; a kit's sets take seconds, a looping breakage forever


class BreakageError(ValueError):
    """A kit that cannot run: malformed, a stale line, a file with uncommitted changes, or tests that fail unbroken."""


@dataclass(frozen=True)
class Breakage:
    kit: str
    id: str
    file: str
    old: str
    new: str
    tests: tuple[str, ...]
    why: str = ""


@dataclass(frozen=True)
class Outcome:
    breakage: Breakage
    status: str  # "caught" (its tests failed), "missed" (they passed) or "error" (pytest could not run them)
    detail: str = ""  # the end of pytest's output, for an error

    @property
    def caught(self) -> bool:
        return self.status == "caught"


def load(paths: Sequence[Path], root: Path = PROJECT_ROOT) -> list[Breakage]:
    """The kits' breakages, checked for their shape; a file or test path outside `root` is refused."""
    out: list[Breakage] = []
    for path in paths:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BreakageError(f"{path}: not a readable kit ({type(exc).__name__})") from exc
        entries = data.get("breakages") if isinstance(data, dict) else None
        if not isinstance(entries, list) or not entries:
            raise BreakageError(f"{path}: a kit needs a non-empty 'breakages' list")
        for n, entry in enumerate(entries, 1):
            if not isinstance(entry, dict):
                raise BreakageError(f"{path}: breakage {n} is not an object")
            missing = [k for k in ("id", "file", "old", "new", "tests") if k not in entry]
            if missing:
                raise BreakageError(f"{path}: breakage {n} lacks {', '.join(missing)}")
            if not (isinstance(entry["file"], str) and entry["file"]):  # 295 (review): never a TypeError below
                raise BreakageError(f"{path}: breakage {entry['id']} names no file")
            tests = entry["tests"]
            if not (isinstance(tests, list) and tests and all(isinstance(t, str) and t for t in tests)):
                raise BreakageError(f"{path}: breakage {entry['id']} names no tests")
            if not (isinstance(entry["old"], str) and entry["old"] and isinstance(entry["new"], str)
                    and entry["old"] != entry["new"]):
                raise BreakageError(f"{path}: breakage {entry['id']} needs a non-empty 'old' and a different 'new'")
            if len({is_ui_test(t) for t in tests}) > 1:
                raise BreakageError(f"{path}: breakage {entry['id']} names UI and Python tests: make them two breakages")
            if any(is_ui_test(t) and "::" in t for t in tests):
                raise BreakageError(f"{path}: breakage {entry['id']} names a UI test by a node id: name its file")
            for named in (entry["file"], *(t.split("::", 1)[0] for t in tests)):
                if not (root / named).resolve().is_relative_to(root.resolve()):
                    raise BreakageError(f"{path}: breakage {entry['id']} names a path outside the repository: {named}")
            out.append(Breakage(kit=str(path), id=str(entry["id"]), file=str(entry["file"]), old=entry["old"],
                                new=entry["new"], tests=tuple(tests), why=str(entry.get("why", ""))))
    ids = [b.id for b in out]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise BreakageError(f"a breakage id is used twice: {', '.join(dupes)}")
    return out


def _read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as f:  # the file's own line endings, kept as they are
        return f.read()


def _write(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)


def stale(breakages: Sequence[Breakage], root: Path = PROJECT_ROOT, *, dirty: Collection[str] = ()) -> list[str]:
    """The breakages whose line is not in their file exactly once, each with how often it is there. A line gone from
    a file with uncommitted changes (`dirty`), the breakage's own text there instead, is named as a breakage an
    interrupted run may have left; a replacement that is part of its own line (a breakage that removes something) is
    there whether or not the breakage is, so such a line is only counted."""
    out = []
    for b in breakages:
        path = root / b.file
        try:
            text = _read(path) if path.is_file() else None
        except (OSError, UnicodeDecodeError) as exc:  # 301 (T-eszkoz-or-uto-295): named, never a traceback
            out.append(f"{b.id}: {b.file} cannot be read ({type(exc).__name__})")
            continue
        count = -1 if text is None else text.count(b.old)
        if count == 0 and b.file in dirty and b.new and b.new not in b.old and b.new in text:
            out.append(f"{b.id}: its breakage seems left in {b.file} (its replacement is there, its line is not): "
                       f"an interrupted run? undo it from `git diff -- {b.file}`")
        elif count != 1:
            out.append(f"{b.id}: {'the file is missing' if count < 0 else f'its line is in {b.file} {count} times'}")
    return out


def uncommitted(files: Sequence[str], root: Path = PROJECT_ROOT) -> list[str]:
    """The named files with uncommitted changes (git's porcelain status), which a run must not touch."""
    try:  # git writes UTF-8; a byte the system's code page lacks must not end in a traceback
        result = subprocess.run(["git", "-c", "core.quotepath=false", "status", "--porcelain", "--", *files], cwd=root,
                                capture_output=True,
                                text=True, encoding="utf-8", errors="replace", check=False)
    except OSError as exc:  # no git to run
        raise BreakageError(f"git status could not start ({type(exc).__name__})") from exc
    if result.returncode != 0:
        raise BreakageError(f"git status failed: {_one_line(result.stderr, result.returncode)}")
    return [line[3:] for line in result.stdout.splitlines() if line.strip()]


def _one_line(text: str, code: int, limit: int = 200) -> str:
    """git's message on one line, a cut marked; its exit code when it said nothing."""
    flat = " ".join(text.split())
    if not flat:
        return f"exit code {code}, no message"
    return flat if len(flat) <= limit else flat[:limit] + " [...]"


def pytest_runner(root: Path = PROJECT_ROOT) -> Runner:
    """pytest on the tests; 286: within `TESTS_TIMEOUT_S` (a breakage that makes the code loop would hold the run, the
    breakage in its file and the run's lock for good), a run past it stopped with every process it started and counted
    as an error of the breakage."""
    def run(tests: Sequence[str]) -> tuple[int, str]:
        from jav.devtools import preflight  # loaded only when tests run: the check needs none of it

        done = preflight.run_bounded([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests],
                                     cwd=root, timeout=TESTS_TIMEOUT_S)
        return done.returncode, (done.stdout or "") + (done.stderr or "")
    return run


def is_ui_test(test: str) -> bool:
    """286: a test path under `ui/` (the UI's tests, run with vitest)."""
    return test.replace("\\", "/").startswith(UI_PREFIX)


def vitest_code(report: Path, returncode: int) -> int:
    """286: a vitest run read as pytest's codes: 1 when tests ran and some failed, 0 when every test passed, and
    `NOT_RUN` when no report was written, no test ran, or a test file could not load (as pytest's collection error,
    an error of the breakage, never a catch)."""
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return NOT_RUN
    results = data.get("testResults") if isinstance(data, dict) else None
    if not isinstance(results, list) or not data.get("numTotalTests"):
        return NOT_RUN
    if any(isinstance(r, dict) and r.get("status") == "failed" and not r.get("assertionResults") for r in results):
        return NOT_RUN
    if data.get("numFailedTests"):
        return FAILED
    return 0 if returncode == 0 else NOT_RUN


def vitest_runner(root: Path = PROJECT_ROOT) -> Runner:
    """286: runs UI tests (`ui/...` paths) with the UI's own vitest in `ui/` (never through npx), in two processes as
    the full check does, within `TESTS_TIMEOUT_S`, and answers with pytest's codes (`vitest_code`) and vitest's output."""
    ui = root / "ui"

    def run(tests: Sequence[str]) -> tuple[int, str]:
        from jav.devtools import preflight  # loaded only when tests run

        vitest = preflight.local_bin(ui, "vitest")
        if vitest is None:
            return NOT_RUN, "the UI's vitest is not installed in ui/node_modules (npm ci)"
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "vitest.json"
            done = preflight.run_bounded([str(vitest), "run", "--maxWorkers=2", "--reporter=default", "--reporter=json",
                                          f"--outputFile.json={report}",
                                          *(t.replace("\\", "/")[len(UI_PREFIX):] for t in tests)],
                                         cwd=ui, timeout=TESTS_TIMEOUT_S)
            return vitest_code(report, done.returncode), (done.stdout or "") + (done.stderr or "")
    return run


def default_runner(root: Path = PROJECT_ROOT) -> Runner:
    """286: pytest for Python tests, vitest for the UI's (`load` keeps a breakage's tests to one kind)."""
    python, ui = pytest_runner(root), vitest_runner(root)

    def run(tests: Sequence[str]) -> tuple[int, str]:
        return (ui if is_ui_test(tests[0]) else python)(tests)
    return run


def _note(root: Path, b: Breakage, original: str, broken: str) -> None:
    """286: the note of a breakage about to be applied, written whole before the file is touched."""
    jsonfile.write_atomic(root / NOTE, {"id": b.id, "kit": b.kit, "file": b.file, "original": original,
                                        "broken_sha256": text_sha256(broken), "pid": os.getpid(),
                                        "started": time.strftime("%Y-%m-%dT%H:%M:%S")})


def restore_left(root: Path = PROJECT_ROOT) -> str | None:
    """286: puts back a breakage a stopped run left, from its note: only when the file still holds exactly what the
    breakage made of it, or (311) only the beginning of its original (a write that stopped half way, or a cut made by
    hand: the file is opened for writing first), and then (316) only while its committed text is the note's original,
    so nothing committed since is undone; anything else may be someone's later work, and is refused with where the
    original is. Returns what was done, or None when no note is left. The caller holds the folder's run lock."""
    note = root / NOTE
    if not note.exists():
        return None
    try:
        left = json.loads(note.read_text(encoding="utf-8"))
        file, original, broken_sha256 = str(left["file"]), left["original"], left["broken_sha256"]
        if not isinstance(original, str):
            raise TypeError("the original is not text")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BreakageError(f"the note of a stopped breakage run cannot be read ({note}, {type(exc).__name__}): look at "
                            "`git diff`, undo a breakage left in place by hand, then delete the note") from exc
    path = root / file
    if not path.resolve().is_relative_to(root.resolve()):
        raise BreakageError(f"the note of a stopped breakage run names a file outside the repository: {file} ({note})")
    unreadable = f"{file} cannot be read after a stopped run left the breakage {left.get('id')} in it"
    torn = False
    try:
        now = _read(path) if path.is_file() else None
    except UnicodeDecodeError as exc:  # 311 (T-eszkoz-or-uto-309): a put-back cut inside a character is cut short too
        try:
            now, torn = None, _cut_short(path, original)
        except OSError as err:  # read as text, then not as bytes either: both named
            raise BreakageError(f"{unreadable} ({type(exc).__name__}, then {type(err).__name__}): nothing put back; "
                                f"{_UNDO_OR_WHOLE.format(note=note)}") from err
        if not torn:
            raise BreakageError(f"{unreadable} ({type(exc).__name__}): nothing put back; "
                                f"{_UNDO_OR_WHOLE.format(note=note)}") from exc
    except OSError as exc:  # 307 (T-eszkoz-or-uto-301): named, as the other refusals are
        raise BreakageError(f"{unreadable} ({type(exc).__name__}): nothing put back; "
                            f"{_UNDO_OR_WHOLE.format(note=note)}") from exc
    if now == original:
        _drop_note(note)
        return f"{file} was already back after a stopped run; its note is removed"
    if now is not None and text_sha256(now) == broken_sha256:
        _put_back(path, original, f"{file} cannot be written to put back the breakage {left.get('id')} a stopped run "
                                  "left in it", note)
        return f"{file} put back: a stopped run had left the breakage {left.get('id')} in it"
    cut = torn or (now is not None and original.startswith(now))  # 311: a write that stopped half way (the file is
    since = ""  # opened for writing first), or a cut made by hand; 316: put back only while git still holds the original
    if cut:
        try:
            committed = committed_text(root, file)
        except CommittedTextUnknown as exc:  # 316 review: said as such, not as a changed commit
            since = f" (git cannot say what the last commit holds: {exc})"
        else:  # 316 review: compared as git does (eol=lf): a working file with CRLF is clean against an LF blob
            if committed.replace("\r\n", "\n") == original.replace("\r\n", "\n"):
                _put_back(path, original, f"{file} cannot be written to put back its original", note)
                return (f"{file} held only the beginning of its original after the breakage {left.get('id')} (a write "
                        "that stopped half way, or a cut made by hand); the whole original is put back")
            since = " (and its committed text is not the original now)"
    raise BreakageError(f"{file} changed after a stopped run left the breakage {left.get('id')} in it{since}: nothing put "
                        f"back; {_UNDO_OR_WHOLE.format(note=note)}")


class CommittedTextUnknown(Exception):
    """316: git cannot say what the last commit holds of a file (git missing, no repository, the file never committed,
    a committed file that is not UTF-8 text); the message names which."""


def committed_text(root: Path, file: str) -> str:
    """316 (T-eszkoz-or-uto-311): the file's text in the last commit; `CommittedTextUnknown` naming why when git
    cannot say. A cut-short file is put back only while this is the note's original: a run starts on committed files
    only, so a stop leaves them so, and a cut committed since is not undone."""
    try:  # the blob's bytes, decoded as UTF-8 (the caller compares line endings as git does)
        result = subprocess.run(["git", "show", f"HEAD:{Path(file).as_posix()}"], cwd=root, capture_output=True,
                                check=False)
    except OSError as exc:  # no git to run: nothing to compare with
        raise CommittedTextUnknown(f"git could not start ({type(exc).__name__})") from exc
    if result.returncode != 0:
        raise CommittedTextUnknown(f"git show failed: {_one_line(result.stderr.decode('utf-8', 'replace'), result.returncode)}")
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CommittedTextUnknown("the committed file is not UTF-8 text") from exc


def _cut_short(path: Path, original: str) -> bool:
    """311 (T-eszkoz-or-uto-309): the file holds the beginning of its original and no more (a write that stopped
    half way, maybe inside a character, or a cut made by hand), read as bytes; a read that fails raises, for the
    caller to name."""
    raw = path.read_bytes()
    whole = original.encode("utf-8")
    return len(raw) < len(whole) and whole.startswith(raw)


def _put_back(path: Path, original: str, failed: str, note: Path) -> None:
    """The original written back and the note removed; a write that fails is a named refusal (309, 311)."""
    try:
        _write(path, original)
    except OSError as exc:  # 309 (T-eszkoz-or-uto-307): named, as the read is
        raise BreakageError(f"{failed} ({type(exc).__name__}): {_PUT_BACK_WHOLE.format(note=note)}") from exc
    _drop_note(note)


# 311 (T-eszkoz-or-uto-309): a write that fails may have emptied the file or written part of it (it is opened for
# writing first), so the advice is to put the whole original back, not to undo one breakage
_PUT_BACK_WHOLE = ("it may hold the breakage or only part of its text now; its original is the 'original' of {note}: "
                   "put that back whole by hand, then delete the note")
# 311: a file that is neither the original, the breakage nor the original's beginning may be later work or a cut-short
# write of the breakage itself
_UNDO_OR_WHOLE = ("its original is the 'original' of {note}: if the file is empty or cut short, put that back whole; if "
                  "it holds later work, undo the breakage by hand; then delete the note")


def _drop_note(note: Path, *, run: bool = False, stopped: BaseException | None = None) -> None:
    """309 (T-eszkoz-or-uto-307): a run's note removed once its file is back; one that cannot be removed is a named
    refusal (the file is back; the next run finds it so and tries again), never a traceback. 311: one already gone is
    no refusal (as before in a run); the run's own note says the run ended there, and what had stopped it."""
    try:
        note.unlink(missing_ok=True)
    except OSError as exc:
        why = f" (stopped by {stopped_by(stopped)})" if stopped else ""
        whose, then = ("this breakage run", f"; the run ended here{why}: run the kit again") if run else (
            "a stopped breakage run", "")
        raise BreakageError(f"the note of {whose} cannot be removed ({note}, {type(exc).__name__}): its file is back; "
                            f"delete the note by hand{then}") from exc


def stopped_by(exc: BaseException) -> str:
    """316 (T-eszkoz-or-uto-311): what stopped a run, by its kind and its message when it has one (an interrupt by
    hand has none: "KeyboardInterrupt", not "KeyboardInterrupt: ")."""
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _tail(output: str, lines: int = 12) -> str:
    return "\n".join(output.strip().splitlines()[-lines:])


def _machine() -> contextlib.ExitStack:
    """295 (T-rontas-probasor-egyszerre): the machine's full test run lock, held for the whole breakage run, or
    `BreakageError` (`heavy_run`) when another heavy run holds it. A full test run takes the same lock, so it is refused
    while a breakage run goes."""
    from jav.devtools import preflight  # here: the start-up check reads the kits through this module

    held = contextlib.ExitStack()
    try:
        held.enter_context(preflight.full_run_lock())
    except lock.AlreadyRunning:
        raise BreakageError(heavy_run()) from None
    return held


def run(breakages: Sequence[Breakage], *, root: Path = PROJECT_ROOT, runner: Runner | None = None,
        check_git: bool = True) -> list[Outcome]:
    """Every breakage applied alone and its tests run; each file is put back from its copy, whatever happens.
    `BreakageError` before anything is broken: a stale line, a file with uncommitted changes, or tests that fail
    without any breakage (then every breakage would look caught). 286: one run at a time in a folder; a breakage a
    stopped run left is put back first (`restore_left`, said on the output), and each breakage's note is kept while it
    is applied. 295: never beside a full test run on the machine (`_machine`)."""
    try:
        with lock.single_instance(root / RUN_LOCK), _machine():
            if done := restore_left(root):
                print(f"note: {done}")
            return _run(breakages, root=root, run_tests=runner or default_runner(root), check_git=check_git)
    except lock.AlreadyRunning:
        raise BreakageError("another breakage run is going in this folder; run one at a time") from None


def _run(breakages: Sequence[Breakage], *, root: Path, run_tests: Runner, check_git: bool) -> list[Outcome]:
    files = sorted({b.file for b in breakages})
    if check_git and (dirty := uncommitted(files, root)):  # first: a breakage an interrupted run left shows here
        raise BreakageError(f"files with uncommitted changes: {', '.join(dirty)} (commit them first; if a run was "
                            "interrupted, a breakage may be left in place: look at `git diff` and undo it)")
    if problems := stale(breakages, root):
        raise BreakageError("stale breakages (bring them up to date with the code): " + "; ".join(problems))
    for tests in dict.fromkeys(b.tests for b in breakages):  # each set as it will run under its breakages
        code, output = run_tests(list(tests))
        if code != 0:
            raise BreakageError(f"these tests fail without any breakage, so nothing was broken: {' '.join(tests)}\n"
                                f"{_tail(output)}")
    outcomes = []
    for b in breakages:
        path = root / b.file
        original = _read(path)
        broken = original.replace(b.old, b.new, 1)
        _note(root, b, original, broken)  # 286: before the file is touched, so a stopped run can be undone
        stopped: BaseException | None = None
        try:
            _write(path, broken)
            code, output = run_tests(list(b.tests))
        except BaseException as exc:  # 311: kept, so a failed put-back below still names what stopped the run
            stopped = exc
            raise
        finally:
            try:
                _write(path, original)
            except OSError as exc:  # 311 (T-eszkoz-or-uto-309): named, as the restore's own write-back is
                during = f"; the run had been stopped by {stopped_by(stopped)}" if stopped else ""
                raise BreakageError(f"{b.file} cannot be written back after the breakage {b.id} ({type(exc).__name__}"
                                    f"{during}): {_PUT_BACK_WHOLE.format(note=root / NOTE)}") from exc
            _drop_note(root / NOTE, run=True, stopped=stopped)  # only once the file is back: a failed write keeps it
        status = "caught" if code == FAILED else "missed" if code == 0 else "error"
        outcomes.append(Outcome(b, status, _tail(output) if status == "error" else ""))
    return outcomes


def main(argv: Sequence[str] | None = None, *, root: Path = PROJECT_ROOT, runner: Runner | None = None) -> int:
    """0: every breakage caught (or, for `check`, every line in place; for `restore`, nothing left or put back); 1: one
    missed or in error; 2: refused."""
    parser = argparse.ArgumentParser(prog="python -m jav.devtools.breakages", description="Run a stage's deliberate breakages (284, W7).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("run", "apply each breakage alone and run its tests"),
                       ("check", "only check that every breakage's line is still in its file once")):
        p = sub.add_parser(name, help=text)
        p.add_argument("kits", nargs="+", type=Path)
    sub.add_parser("restore", help="put back a breakage a stopped run left in place, from the note it left")
    args = parser.parse_args(argv)
    if args.command == "restore":  # 286
        try:
            with lock.single_instance(root / RUN_LOCK):
                done = restore_left(root)
        except lock.AlreadyRunning:
            print("refused: another breakage run is going in this folder")
            return 2
        except BreakageError as exc:
            print(f"refused: {exc}")
            return 2
        print(done or "no breakage left by a stopped run")
        return 0
    try:
        breakages = load([k if k.is_absolute() else root / k for k in args.kits], root)
        if args.command == "check":
            try:  # 286: a breakage a stopped run left is put back from its note first
                with lock.single_instance(root / RUN_LOCK):
                    if done := restore_left(root):
                        print(f"note: {done}")
            except lock.AlreadyRunning:
                print("note: another breakage run is going in this folder; the breakage it applies shows as left")
            try:  # a breakage an interrupted run left shows as an uncommitted change
                dirty = uncommitted(sorted({b.file for b in breakages}), root)
            except BreakageError as exc:  # no repository or no git: said, then lines are only counted
                print(f"note: {exc}; a breakage left in place is not told from a stale line")
                dirty = []
            if problems := stale(breakages, root, dirty=dirty):
                print("stale:\n  " + "\n  ".join(problems))
                return 2
            print(f"{len(breakages)} breakage(s), every line in place")
            return 0
        outcomes = run(breakages, root=root, runner=runner)
    except BreakageError as exc:
        print(f"refused: {exc}")
        return 2
    for o in outcomes:
        print(f"{ {'caught': 'caught', 'missed': 'MISSED', 'error': 'ERROR '}[o.status]}  {o.breakage.id}  ({o.breakage.file})")
        if o.detail:
            print("    " + o.detail.replace("\n", "\n    "))
    caught = sum(o.caught for o in outcomes)
    note = ": a missed breakage needs a test, one in error a breakage that runs" if caught < len(outcomes) else ""
    print(f"{caught} of {len(outcomes)} caught{note}")
    return 0 if caught == len(outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
