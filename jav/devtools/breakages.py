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

Layer: development tool; it edits only the files a kit names, one breakage at a time, and puts each back from the copy
it read (never with git), refusing to start while such a file has uncommitted changes, so that an interrupted run is
visible in `git status` and can be undone by hand.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from jav.core.config import PROJECT_ROOT

Runner = Callable[[Sequence[str]], tuple[int, str]]  # the tests to run -> pytest's exit code (0: pass) and output
FAILED = 1  # pytest's exit code when tests ran and some failed: the only code that catches a breakage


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
            tests = entry["tests"]
            if not (isinstance(tests, list) and tests and all(isinstance(t, str) and t for t in tests)):
                raise BreakageError(f"{path}: breakage {entry['id']} names no tests")
            if not (isinstance(entry["old"], str) and entry["old"] and isinstance(entry["new"], str)
                    and entry["old"] != entry["new"]):
                raise BreakageError(f"{path}: breakage {entry['id']} needs a non-empty 'old' and a different 'new'")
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
        text = _read(path) if path.is_file() else None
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
    def run(tests: Sequence[str]) -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests], cwd=root,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        return done.returncode, done.stdout + done.stderr
    return run


def _tail(output: str, lines: int = 12) -> str:
    return "\n".join(output.strip().splitlines()[-lines:])


def run(breakages: Sequence[Breakage], *, root: Path = PROJECT_ROOT, runner: Runner | None = None,
        check_git: bool = True) -> list[Outcome]:
    """Every breakage applied alone and its tests run; each file is put back from its copy, whatever happens.
    `BreakageError` before anything is broken: a stale line, a file with uncommitted changes, or tests that fail
    without any breakage (then every breakage would look caught)."""
    run_tests = runner or pytest_runner(root)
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
        try:
            _write(path, original.replace(b.old, b.new, 1))
            code, output = run_tests(list(b.tests))
        finally:
            _write(path, original)
        status = "caught" if code == FAILED else "missed" if code == 0 else "error"
        outcomes.append(Outcome(b, status, _tail(output) if status == "error" else ""))
    return outcomes


def main(argv: Sequence[str] | None = None, *, root: Path = PROJECT_ROOT, runner: Runner | None = None) -> int:
    """0: every breakage caught (or, for `check`, every line in place); 1: one missed or in error; 2: refused."""
    parser = argparse.ArgumentParser(prog="python -m jav.devtools.breakages", description="Run a stage's deliberate breakages (284, W7).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("run", "apply each breakage alone and run its tests"),
                       ("check", "only check that every breakage's line is still in its file once")):
        p = sub.add_parser(name, help=text)
        p.add_argument("kits", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        breakages = load([k if k.is_absolute() else root / k for k in args.kits], root)
        if args.command == "check":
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
