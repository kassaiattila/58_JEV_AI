"""284 (W7): a stage's deliberate breakages kept in the repository and run by a tool.

The breakages that prove a test fails when a switch is broken lived in throw-away scripts: after a fixing round the
earlier ones had to be run again by hand, their lines went stale with the code, and once a test failing without any
breakage made a whole set look caught. The tool refuses a file with uncommitted changes (where a breakage an
interrupted run left shows), checks every line is still in its file once (a stale one is an error), runs each
breakage's tests unbroken first, as they will run under it, and stops unless they pass, then applies each breakage
alone and puts the file back from its copy, whatever happens. Only failing tests catch a breakage; tests that cannot
run under it are an error of the breakage. Invented files in a temporary folder; a stand-in runner where no real test
is needed, and one real pytest run.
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
    (tmp_path / "tests" / "test_other.py").write_text("", encoding="utf-8")
    return tmp_path


def _code(root: Path) -> str:
    return (root / "code.py").read_bytes().decode("utf-8")


def _catching(root: Path, seen: list[str]):
    """A stand-in runner: the tests fail (pytest's 1) exactly when the edge is included."""
    def run(tests):
        seen.append(_code(root))
        return (1, "1 failed") if ">= 3" in _code(root) else (0, "1 passed")
    return run


def test_a_caught_breakage_is_reported_and_the_file_is_put_back_byte_for_byte(repo) -> None:
    seen: list[str] = []
    found = breakages.load([_kit(repo, [_entry()])], repo)
    [outcome] = breakages.run(found, root=repo, runner=_catching(repo, seen), check_git=False)
    assert (outcome.status, outcome.caught) == ("caught", True)
    assert seen == [CODE, CODE.replace("n > 3", "n >= 3")]  # unbroken first, then broken
    assert (repo / "code.py").read_bytes() == CODE.encode("utf-8")


def test_a_missed_breakage_is_reported(repo) -> None:
    found = breakages.load([_kit(repo, [_entry(new="n > 4")])], repo)
    [outcome] = breakages.run(found, root=repo, runner=_catching(repo, []), check_git=False)
    assert outcome.status == "missed" and (repo / "code.py").read_bytes() == CODE.encode("utf-8")


def test_tests_that_cannot_run_under_a_breakage_are_its_error_not_a_catch(repo) -> None:
    """A collection or usage error (pytest's 2 to 5) is no failing test: the breakage itself is wrong."""
    def collection_error(tests):
        return (2, "ERROR collecting tests/test_code.py\nSyntaxError") if ">= 3" in _code(repo) else (0, "passed")

    [outcome] = breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=collection_error,
                              check_git=False)
    assert (outcome.status, outcome.caught) == ("error", False) and "SyntaxError" in outcome.detail


def test_tests_failing_without_any_breakage_stop_the_run_before_anything_is_broken(repo) -> None:
    seen: list[str] = []

    def red(tests):
        seen.append(_code(repo))
        return 1, "FAILED tests/test_code.py::test_edge"

    with pytest.raises(breakages.BreakageError, match="fail without any breakage") as refused:
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=red, check_git=False)
    assert "tests/test_code.py" in str(refused.value) and "test_edge" in str(refused.value) and seen == [CODE]


def test_each_test_set_runs_unbroken_as_it_will_run_under_its_breakages(repo) -> None:
    """A set that fails on its own is refused, though it might pass run together with the others."""
    asked: list[tuple[str, ...]] = []

    def alone_red(tests):
        asked.append(tuple(tests))
        return (1, "isolation") if tests == ["tests/test_other.py"] else (0, "passed")

    kit = _kit(repo, [_entry(), _entry(id="limit-other", new="n > 2", tests=["tests/test_other.py"])])
    with pytest.raises(breakages.BreakageError, match="tests/test_other.py"):
        breakages.run(breakages.load([kit], repo), root=repo, runner=alone_red, check_git=False)
    assert asked == [("tests/test_code.py",), ("tests/test_other.py",)] and _code(repo) == CODE


@pytest.mark.parametrize("old,times", [("n > 9", 0), ("n", 3)], ids=["gone", "ambiguous"])
def test_a_stale_line_is_an_error_and_nothing_runs(repo, old, times) -> None:
    ran: list[object] = []
    found = breakages.load([_kit(repo, [_entry(old=old, new="n > 8")])], repo)
    assert breakages.stale(found, repo) == [f"limit-edge: its line is in code.py {times} times"]
    with pytest.raises(breakages.BreakageError, match="stale"):
        breakages.run(found, root=repo, runner=lambda t: ran.append(t) or (0, ""), check_git=False)
    assert ran == []


def test_a_missing_file_and_a_breakage_left_in_place_are_named(repo) -> None:
    (repo / "code.py").write_bytes(CODE.replace("n > 3", "n >= 3").encode("utf-8"))  # an interrupted run's leftover
    found = breakages.load([_kit(repo, [_entry(), _entry(id="gone", file="missing.py")])], repo)
    assert breakages.stale(found, repo, dirty=["code.py"]) == [
        "limit-edge: its breakage seems left in code.py (its replacement is there, its line is not): an interrupted "
        "run? undo it from `git diff -- code.py`", "gone: the file is missing"]


def test_a_line_only_counted_where_its_replacement_proves_nothing(repo) -> None:
    """In a file without uncommitted changes the replacement can be there anyway; so can a replacement that is part
    of its own line (a breakage that removes something), whatever the file's state: such a stale line is counted."""
    (repo / "code.py").write_bytes((CODE + "# n >= 3 is said here too\r\n").encode("utf-8"))
    [edge] = breakages.load([_kit(repo, [_entry(old="n > 9", new="n >= 3")])], repo)
    assert breakages.stale([edge], repo) == ["limit-edge: its line is in code.py 0 times"]
    [removal] = breakages.load([_kit(repo, [_entry(old="return n > 9\r\n", new="return n")], "r.json")], repo)
    assert breakages.stale([removal], repo, dirty=["code.py"]) == ["limit-edge: its line is in code.py 0 times"]


def test_the_file_is_put_back_when_the_runner_fails(repo) -> None:
    calls = []

    def broken_runner(tests):
        calls.append(tests)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return 0, ""

    with pytest.raises(KeyboardInterrupt):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=broken_runner, check_git=False)
    assert (repo / "code.py").read_bytes() == CODE.encode("utf-8")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=", *args],
                   cwd=repo, capture_output=True, check=True)


def test_a_file_with_uncommitted_changes_is_refused_before_its_lines_are_looked_at(repo) -> None:
    """A breakage an interrupted run left is an uncommitted change: the refusal says so, before calling it stale."""
    _git(repo, "init", "-q")
    _git(repo, "add", "code.py", "tests")
    _git(repo, "commit", "-q", "-m", "invented")  # a repository of its own, without hooks
    assert breakages.uncommitted(["code.py"], repo) == []
    (repo / "code.py").write_bytes(CODE.replace("n > 3", "n >= 3").encode("utf-8"))
    with pytest.raises(breakages.BreakageError, match="uncommitted changes: code.py .*interrupted"):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=lambda t: (0, ""))


def test_git_failing_is_named(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "no-repository"))  # git fails wherever the folder lies
    with pytest.raises(breakages.BreakageError, match="git status failed: .*not a git repository"):
        breakages.uncommitted(["code.py"], tmp_path)


def test_a_changed_file_with_an_accented_name_comes_back_as_it_is_spelt(repo) -> None:
    """git quotes such a name in octal by default; the tool asks for it unquoted and reads it as UTF-8."""
    name = "k\u00f3d.py"
    (repo / name).write_text("x = 1\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", "invented")
    (repo / name).write_text("x = 2\n", encoding="utf-8")
    assert breakages.uncommitted([name], repo) == [name]


@pytest.mark.parametrize("stderr,code,said", [
    ("fatal: detected dubious ownership\nhint: add safe.directory\n", 128,
     "git status failed: fatal: detected dubious ownership hint: add safe.directory"),
    ("", 129, "git status failed: exit code 129, no message"),
    ("x" * 250, 1, "git status failed: " + "x" * 200 + " [...]"),
    ("x" * 200, 1, "git status failed: " + "x" * 200),
], ids=["multi-line", "empty", "long", "at-the-limit"])
def test_gits_message_is_one_line_its_cut_marked_and_an_empty_one_named_by_its_code(repo, monkeypatch, stderr, code,
                                                                                    said) -> None:
    done = subprocess.CompletedProcess(["git"], code, stdout="", stderr=stderr)
    monkeypatch.setattr(breakages.subprocess, "run", lambda *args, **kwargs: done)
    with pytest.raises(breakages.BreakageError) as refused:
        breakages.uncommitted(["code.py"], repo)
    assert str(refused.value) == said


def test_gits_output_is_read_as_utf8_whatever_the_code_page(repo, monkeypatch) -> None:
    seen = {}

    def record(*args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(["git"], 0, stdout=" M code.py\n", stderr="")

    monkeypatch.setattr(breakages.subprocess, "run", record)
    assert breakages.uncommitted(["code.py"], repo) == ["code.py"]
    assert (seen["encoding"], seen["errors"]) == ("utf-8", "replace")


def test_git_that_cannot_start_is_named_and_the_check_still_counts_lines(repo, monkeypatch, capsys) -> None:
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(breakages.subprocess, "run", no_git)
    with pytest.raises(breakages.BreakageError, match="could not start \\(FileNotFoundError\\)"):
        breakages.uncommitted(["code.py"], repo)
    _kit(repo, [_entry()])
    assert breakages.main(["check", "kit.json"], root=repo) == 0
    note, last = capsys.readouterr().out.strip().splitlines()
    assert "could not start" in note and last == "1 breakage(s), every line in place"


@pytest.mark.parametrize("content,message", [
    ("{not json", "not a readable kit"),
    (json.dumps({"breakages": []}), "non-empty 'breakages' list"),
    (json.dumps({"breakages": ["text"]}), "breakage 1 is not an object"),
    (json.dumps({"breakages": [{"id": "x"}]}), "lacks file, old, new, tests"),
    (json.dumps({"breakages": [_entry(tests=[])]}), "names no tests"),
    (json.dumps({"breakages": [_entry(new="n > 3")]}), "a different 'new'"),
    (json.dumps({"breakages": [_entry(file="../outside.py")]}), "outside the repository"),
    (json.dumps({"breakages": [_entry(tests=["../outside/test_x.py::test_y"])]}), "outside the repository"),
    (json.dumps([]), "non-empty 'breakages' list"),
], ids=["json", "empty", "not-object", "fields", "no-tests", "same", "outside", "test-outside", "array"])
def test_a_malformed_kit_is_refused(repo, content, message) -> None:
    (repo / "kit.json").write_text(content, encoding="utf-8")
    with pytest.raises(breakages.BreakageError, match=message):
        breakages.load([repo / "kit.json"], repo)


def test_a_missing_kit_is_refused(repo) -> None:
    with pytest.raises(breakages.BreakageError, match="not a readable kit"):
        breakages.load([repo / "no-such-kit.json"], repo)


def test_the_check_names_a_breakage_an_interrupted_run_left(repo, capsys) -> None:
    _git(repo, "init", "-q")
    _git(repo, "add", "code.py", "tests")
    _git(repo, "commit", "-q", "-m", "invented")  # a repository of its own, without hooks
    _kit(repo, [_entry()])
    (repo / "code.py").write_bytes(CODE.replace("n > 3", "n >= 3").encode("utf-8"))
    assert breakages.main(["check", "kit.json"], root=repo) == 2
    assert "its breakage seems left in code.py" in capsys.readouterr().out


def test_one_id_in_two_kits_is_refused(repo) -> None:
    with pytest.raises(breakages.BreakageError, match="used twice"):
        breakages.load([_kit(repo, [_entry()], "a.json"), _kit(repo, [_entry()], "b.json")], repo)


def test_the_command_line_checks_runs_and_answers_with_its_exit_codes(repo, capsys, monkeypatch) -> None:
    kit = _kit(repo, [_entry()])
    def no_repository(files, root):
        raise breakages.BreakageError("git status failed: not a git repository")

    monkeypatch.setattr(breakages, "uncommitted", no_repository)  # whatever folder the test runs in
    assert breakages.main(["check", "kit.json"], root=repo) == 0
    note, last = capsys.readouterr().out.strip().splitlines()  # said, then lines counted
    assert note == ("note: git status failed: not a git repository; a breakage left in place is not told from a "
                    "stale line") and last == "1 breakage(s), every line in place"
    assert breakages.main(["check", str(_kit(repo, [_entry(old="n > 9", new="n > 8")], "stale.json"))], root=repo) == 2
    assert "stale:" in capsys.readouterr().out
    monkeypatch.setattr(breakages, "uncommitted", lambda files, root: [])  # the folder is no repository
    assert breakages.main(["run", str(kit)], root=repo, runner=_catching(repo, [])) == 0
    assert capsys.readouterr().out.splitlines() == ["caught  limit-edge  (code.py)", "1 of 1 caught"]
    missed = _kit(repo, [_entry(new="n > 4")], "missed.json")
    assert breakages.main(["run", str(missed)], root=repo, runner=_catching(repo, [])) == 1
    assert capsys.readouterr().out.splitlines()[0] == "MISSED  limit-edge  (code.py)"
    error = lambda tests: (4, "usage error") if ">= 3" in _code(repo) else (0, "")  # noqa: E731
    assert breakages.main(["run", str(kit)], root=repo, runner=error) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "ERROR   limit-edge  (code.py)" and out[1] == "    usage error"
    assert breakages.main(["run", str(kit)], root=repo, runner=lambda tests: (1, "red")) == 2
    assert capsys.readouterr().out.startswith("refused: these tests fail without any breakage")


def test_a_real_pytest_run_catches_a_failing_test_and_names_a_collection_error(repo) -> None:
    (repo / "limitmod.py").write_text("def limit(n):\n    return n > 3\n", encoding="utf-8")
    (repo / "tests" / "test_limitmod.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\nfrom limitmod import limit\n\n"
        "def test_the_edge_is_excluded():\n    assert not limit(3)\n", encoding="utf-8")
    kit = _kit(repo, [
        {"id": "edge", "file": "limitmod.py", "old": "n > 3", "new": "n >= 3", "tests": ["tests/test_limitmod.py"]},
        {"id": "syntax", "file": "limitmod.py", "old": "return n > 3", "new": "return n >", "tests": ["tests/test_limitmod.py"]},
    ])
    edge, syntax = breakages.run(breakages.load([kit], repo), root=repo, check_git=False)
    assert edge.status == "caught" and syntax.status == "error" and "SyntaxError" in syntax.detail
    assert (repo / "limitmod.py").read_text(encoding="utf-8") == "def limit(n):\n    return n > 3\n"


def test_the_repositorys_kits_are_well_formed() -> None:
    """Every kit kept in the repository loads (whether its lines are still in place is the tool's check during its
    stage: a later stage changes the code a closed stage's kit names)."""
    kits = sorted(Path("tests/breakages").glob("*.json"))
    assert kits and all(b.tests for b in breakages.load(kits))
