"""Deliberate breakages kept with a stage (284, W7): `python -m jav.devtools.breakages run <kit> [<kit> ...]`.

Plain-language summary: before a stage's head goes to the reviewers, each new switch of the code is broken once on
purpose, to prove that a test fails when it is broken (`docs/guides/DEVELOPMENT.md` §2, "Before the head is fixed").
Those breakages used to live in throw-away scripts: after a fixing round the earlier rounds' breakages had to be run
again by hand, their lines went stale as the code changed, and once a test that failed without any breakage made a
whole set look caught. A kit now keeps a stage's breakages in the repository (`tests/breakages/<stage>-<name>.json`),
and this tool runs them: it first checks that every breakage's line is still in its file exactly once (a stale line is
an error, never skipped), then runs the kits' tests without any breakage and stops unless they pass, and only then
applies each breakage alone, runs its tests and puts the file back from its copy, whatever happens.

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
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from jav.core.config import PROJECT_ROOT

Runner = Callable[[Sequence[str]], int]  # the tests to run -> pytest's exit code (0: they pass)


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
    caught: bool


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


def stale(breakages: Sequence[Breakage], root: Path = PROJECT_ROOT) -> list[str]:
    """The breakages whose line is not in their file exactly once, each with how often it is there."""
    out = []
    for b in breakages:
        path = root / b.file
        count = _read(path).count(b.old) if path.is_file() else -1
        if count != 1:
            out.append(f"{b.id}: {'the file is missing' if count < 0 else f'its line is in {b.file} {count} times'}")
    return out


def uncommitted(files: Sequence[str], root: Path = PROJECT_ROOT) -> list[str]:
    """The named files with uncommitted changes (git's porcelain status), which a run must not touch."""
    result = subprocess.run(["git", "status", "--porcelain", "--", *files], cwd=root, capture_output=True, text=True,
                            check=False)
    if result.returncode != 0:
        raise BreakageError(f"git status failed: {result.stderr.strip()[:200]}")
    return [line[3:] for line in result.stdout.splitlines() if line.strip()]


def pytest_runner(root: Path = PROJECT_ROOT) -> Runner:
    def run(tests: Sequence[str]) -> int:
        return subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests], cwd=root,
                              capture_output=True, check=False).returncode
    return run


def run(breakages: Sequence[Breakage], *, root: Path = PROJECT_ROOT, runner: Runner | None = None,
        check_git: bool = True) -> list[Outcome]:
    """Every breakage applied alone and its tests run; each file is put back from its copy, whatever happens.
    `BreakageError` before anything is broken: a stale line, a file with uncommitted changes, or tests that fail
    without any breakage (then every breakage would look caught)."""
    run_tests = runner or pytest_runner(root)
    if problems := stale(breakages, root):
        raise BreakageError("stale breakages (bring them up to date with the code): " + "; ".join(problems))
    files = sorted({b.file for b in breakages})
    if check_git and (dirty := uncommitted(files, root)):
        raise BreakageError(f"files with uncommitted changes (commit first): {', '.join(dirty)}")
    every_test = list(dict.fromkeys(t for b in breakages for t in b.tests))
    if run_tests(every_test) != 0:
        raise BreakageError("the kits' tests fail without any breakage; nothing was broken")
    outcomes = []
    for b in breakages:
        path = root / b.file
        original = _read(path)
        try:
            _write(path, original.replace(b.old, b.new, 1))
            caught = run_tests(list(b.tests)) != 0
        finally:
            _write(path, original)
        outcomes.append(Outcome(b, caught))
    return outcomes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jav.devtools.breakages", description="Run a stage's deliberate breakages (284, W7).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("run", "apply each breakage alone and run its tests"),
                       ("check", "only check that every breakage's line is still in its file once")):
        p = sub.add_parser(name, help=text)
        p.add_argument("kits", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        breakages = load(args.kits)
        if args.command == "check":
            if problems := stale(breakages):
                print("stale:\n  " + "\n  ".join(problems))
                return 2
            print(f"{len(breakages)} breakage(s), every line in place")
            return 0
        outcomes = run(breakages)
    except BreakageError as exc:
        print(f"refused: {exc}")
        return 2
    for o in outcomes:
        print(f"{'caught' if o.caught else 'MISSED'}  {o.breakage.id}  ({o.breakage.file})")
    missed = [o for o in outcomes if not o.caught]
    print(f"{len(outcomes) - len(missed)} of {len(outcomes)} caught" + (": a missed breakage needs a test" if missed else ""))
    return 1 if missed else 0


if __name__ == "__main__":
    raise SystemExit(main())
