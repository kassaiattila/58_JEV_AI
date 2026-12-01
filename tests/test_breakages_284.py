"""284 (W7): a stage's deliberate breakages kept in the repository and run by a tool.

The breakages that prove a test fails when a switch is broken lived in throw-away scripts: after a fixing round the
earlier ones had to be run again by hand, their lines went stale with the code, and once a test failing without any
breakage made a whole set look caught. The tool checks every line is still in its file once (a stale one is an error),
refuses a file with uncommitted changes, runs the tests unbroken first and stops unless they pass, then applies each
breakage alone and puts the file back from its copy, whatever happens. Invented files in a temporary repository;
a stand-in runner where no real test is needed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jav.devtools import breakages

CODE = "def limit(n):\r\n    return n > 3\r\n"  # Windows line endings, kept as they are


def _kit(root: Path, entries: list[dict], name: str = "kit.json") -> Path:
    path = root / name
    path.write_text(json.dumps({"meta": {"stage": "000"}, "breakages": entries}), encoding="utf-8")
    return path


def _entry(**over) -> dict:
    return {"id": "limit-edge", "file": "code.py", "old": "n > 3", "new": "n >= 3", "tests": ["tests/test_code.py"],
            "why": "the edge is excluded", **over}


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "code.py").write_bytes(CODE.encode("utf-8"))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_code.py").write_text("", encoding="utf-8")
    return tmp_path


def _catching(root: Path, seen: list[str]):
    """A stand-in runner: the tests fail exactly when the edge is included."""
    def run(tests):
        text = (root / "code.py").read_bytes().decode("utf-8")
        seen.append(text)
        return 1 if ">= 3" in text else 0
    return run


def test_a_caught_breakage_is_reported_and_the_file_is_put_back_byte_for_byte(repo) -> None:
    seen: list[str] = []
    found = breakages.load([_kit(repo, [_entry()])], repo)
    [outcome] = breakages.run(found, root=repo, runner=_catching(repo, seen), check_git=False)
    assert outcome.caught and seen == [CODE, CODE.replace("n > 3", "n >= 3")]  # unbroken first, then broken
    assert (repo / "code.py").read_bytes() == CODE.encode("utf-8")


def test_a_missed_breakage_is_reported(repo) -> None:
    found = breakages.load([_kit(repo, [_entry(new="n > 4")])], repo)
    [outcome] = breakages.run(found, root=repo, runner=_catching(repo, []), check_git=False)
    assert not outcome.caught and (repo / "code.py").read_bytes() == CODE.encode("utf-8")


def test_tests_failing_without_any_breakage_stop_the_run_before_anything_is_broken(repo) -> None:
    seen: list[str] = []

    def red(tests):
        seen.append((repo / "code.py").read_bytes().decode("utf-8"))
        return 1

    with pytest.raises(breakages.BreakageError, match="fail without any breakage"):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=red, check_git=False)
    assert seen == [CODE]


@pytest.mark.parametrize("old,times", [("n > 9", 0), ("n", 3)], ids=["gone", "ambiguous"])
def test_a_stale_line_is_an_error_and_nothing_runs(repo, old, times) -> None:
    ran: list[object] = []
    found = breakages.load([_kit(repo, [_entry(old=old)])], repo)
    assert breakages.stale(found, repo) == [f"limit-edge: its line is in code.py {times} times"]
    with pytest.raises(breakages.BreakageError, match="stale"):
        breakages.run(found, root=repo, runner=lambda t: ran.append(t) or 0, check_git=False)
    assert ran == []


def test_the_file_is_put_back_when_the_runner_fails(repo) -> None:
    calls = []

    def broken_runner(tests):
        calls.append(tests)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return 0

    with pytest.raises(KeyboardInterrupt):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=broken_runner, check_git=False)
    assert (repo / "code.py").read_bytes() == CODE.encode("utf-8")


def test_a_file_with_uncommitted_changes_is_refused(repo) -> None:
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",  # noqa: E731
                                     "-c", "core.hooksPath=", *a], cwd=repo, capture_output=True, check=True)
    git("init", "-q")
    git("add", "code.py", "tests")
    git("commit", "-q", "-m", "invented")  # a repository of its own, without hooks
    found = breakages.load([_kit(repo, [_entry()])], repo)
    assert breakages.uncommitted(["code.py"], repo) == []
    (repo / "code.py").write_text("changed", encoding="utf-8")
    with pytest.raises(breakages.BreakageError, match="uncommitted changes"):
        breakages.run(breakages.load([_kit(repo, [_entry(old="changed", new="x")])], repo), root=repo,
                      runner=lambda t: 0)
    assert found and (repo / "code.py").read_text(encoding="utf-8") == "changed"


@pytest.mark.parametrize("entry,message", [
    ({"id": "x"}, "lacks file, old, new, tests"),
    (_entry(tests=[]), "names no tests"),
    (_entry(new="n > 3"), "a different 'new'"),
    (_entry(file="../outside.py"), "outside the repository"),
], ids=["fields", "no-tests", "same", "outside"])
def test_a_malformed_kit_is_refused(repo, entry, message) -> None:
    with pytest.raises(breakages.BreakageError, match=message):
        breakages.load([_kit(repo, [entry])], repo)


def test_one_id_in_two_kits_is_refused(repo) -> None:
    with pytest.raises(breakages.BreakageError, match="used twice"):
        breakages.load([_kit(repo, [_entry()], "a.json"), _kit(repo, [_entry()], "b.json")], repo)


def test_the_repositorys_kits_are_well_formed() -> None:
    """Every kit kept in the repository loads (whether its lines are still in place is the tool's check during its
    stage: a later stage changes the code a closed stage's kit names)."""
    kits = sorted(Path("tests/breakages").glob("*.json"))
    assert kits and all(b.tests for b in breakages.load(kits))
