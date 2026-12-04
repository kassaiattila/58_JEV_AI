"""295 (T-rontas-probasor-egyszerre, T-elavult-rontassorok): a breakage run and a full test run never go side by side,
and the start-up check names every stale kit line.

Plain-language summary: a breakage run applies a deliberate fault to a source file for a moment; a full test run in the
separate test worktree carries the uncommitted changes, so one started meanwhile took the fault with it and failed
(handoffs 320, 321). A breakage run now holds the machine's full test run lock, and whichever comes second is refused
by name. Old kits had lines the code had moved away from, so the runner refused those kits whole; the start-up check
now names every stale line with its kit. Invented files in a temporary folder; nothing real is broken.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jav.core import lock
from jav.devtools import breakages, preflight, test_worktree


def _kit(root: Path, name: str = "900-x.json", old: str = "n > 3") -> Path:
    path = root / "tests" / "breakages" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"meta": {"stage": "900"}, "breakages": [
        {"id": "limit-edge", "file": "code.py", "old": old, "new": "n >= 3", "tests": ["tests/test_code.py"],
         "why": "the edge is excluded"}]}), encoding="utf-8")
    return path


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "code.py").write_text("def limit(n):\n    return n > 3\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_code.py").write_text("", encoding="utf-8")
    return tmp_path


def _catching(root: Path):
    return lambda tests: (1, "1 failed") if ">= 3" in (root / "code.py").read_text(encoding="utf-8") else (0, "passed")


def test_the_tests_have_a_full_run_lock_of_their_own(tmp_path_factory) -> None:
    assert preflight.FULL_RUN_LOCK.is_relative_to(tmp_path_factory.getbasetemp())


def test_a_breakage_run_is_refused_while_a_full_test_run_holds_the_machine(repo) -> None:
    found = breakages.load([_kit(repo)], repo)
    with preflight.full_run_lock():
        with pytest.raises(breakages.BreakageError, match="holds this machine"):
            breakages.run(found, root=repo, runner=lambda tests: pytest.fail("tests ran"), check_git=False)
    assert "n > 3" in (repo / "code.py").read_text(encoding="utf-8")  # nothing was broken
    assert not (repo / breakages.NOTE).exists()
    [outcome] = breakages.run(found, root=repo, runner=_catching(repo), check_git=False)  # free again
    assert outcome.status == "caught"


def test_a_full_test_run_is_refused_while_a_breakage_run_goes(repo, monkeypatch) -> None:
    monkeypatch.setattr(test_worktree, "_run", lambda **k: pytest.fail("a full test run started beside a breakage"))
    said = []

    def runner(tests):
        with pytest.raises(test_worktree.WorktreeError, match="a breakage run is going on this machine") as refused:
            test_worktree.run(ui=False, worktree=repo / "wt")
        said.append(str(refused.value))
        return _catching(repo)(tests)

    [outcome] = breakages.run(breakages.load([_kit(repo)], repo), root=repo, runner=runner, check_git=False)
    assert outcome.status == "caught" and len(said) == 2  # unbroken first, then under the breakage


def test_the_command_says_the_refusal(repo, capsys) -> None:
    kit = _kit(repo)
    with preflight.full_run_lock():
        assert breakages.main(["run", str(kit)], root=repo, runner=lambda tests: pytest.fail("tests ran")) == 2
    assert capsys.readouterr().out.startswith(f"refused: {breakages.heavy_run()}")


def test_the_start_up_check_passes_kits_whose_lines_are_in_place(repo) -> None:
    assert preflight.breakage_kits_status(repo / "none") == (True, "no breakage kit")
    _kit(repo)
    ok, said = preflight.breakage_kits_status(repo)
    assert ok and said.startswith("1 kit(s), 1 line(s), every line in place (note: ")  # a folder without git: said
    assert said.endswith("; a breakage left in place is not told from a stale line)")


def test_the_start_up_check_names_a_stale_line_with_its_kit(repo) -> None:
    _kit(repo)
    _kit(repo, "901-y.json", old="n < 0")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.startswith("1 stale line(s) (`python -m jav.devtools.breakages check <kit>`): ")
    assert "; 901-y.json limit-edge: its line is in code.py 0 times" not in said and "900-x.json" not in said
    assert ": 901-y.json limit-edge: its line is in code.py 0 times (note: " in said


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=", *args],
                   cwd=repo, capture_output=True, check=True)


def test_the_start_up_check_names_a_breakage_a_stopped_run_left(repo) -> None:
    """Review F1: a line gone from a file with uncommitted changes, the breakage's own text there instead, is a breakage
    a stopped run left, not a stale line (retargeting the kit onto it would keep the fault)."""
    _kit(repo)
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "invented")  # a repository of its own, without hooks
    (repo / "code.py").write_text("def limit(n):\n    return n >= 3\n", encoding="utf-8")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.endswith("900-x.json limit-edge: its breakage seems left in code.py (its replacement is "
                                    "there, its line is not): an interrupted run? undo it from `git diff -- code.py`")


def test_the_start_up_check_counts_the_stale_lines_past_those_it_names(repo) -> None:
    for n in range(preflight.STALE_SHOWN + 2):
        _kit(repo, f"9{n:02d}-z.json", old=f"gone {n}")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.startswith(f"{preflight.STALE_SHOWN + 2} stale line(s)") and "; and 2 more (note: " in said
    assert said.count("its line is in code.py 0 times") == preflight.STALE_SHOWN


def test_the_start_up_check_waits_for_a_breakage_run_going_in_its_folder(repo) -> None:
    """Review: the breakage it applies is in the source right now; neither a stale line nor a left breakage."""
    _kit(repo)
    with lock.single_instance(repo / breakages.RUN_LOCK):
        ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.startswith("a breakage run is going in this folder: the kits are checked once it ends")
    assert preflight.breakage_kits_status(repo)[0]  # once it ends


@pytest.mark.parametrize("named", [3, ""])
def test_a_kit_naming_no_file_is_named_not_a_traceback(repo, named) -> None:
    """A number, or (301) an empty name: no file either way."""
    (repo / "tests" / "breakages").mkdir(parents=True)
    (repo / "tests" / "breakages" / "903-nofile.json").write_text(json.dumps({"breakages": [
        {"id": "x", "file": named, "old": "a", "new": "b", "tests": ["tests/test_code.py"]}]}), encoding="utf-8")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.startswith("1 stale line(s)") and "903-nofile.json: breakage x names no file" in said


def test_the_start_up_check_is_refused_by_name_beside_another_heavy_run(monkeypatch, capsys) -> None:
    """Review: a full start-up check that comes second says so, as the test worktree and a breakage run do."""
    monkeypatch.setattr(preflight, "run_tests", lambda folder: pytest.fail("the tests ran beside another heavy run"))
    with preflight.full_run_lock():
        assert preflight.preflight() == 2
    assert capsys.readouterr().out == f"no start-up check: {preflight.HEAVY_RUN}\n"


def test_the_start_up_check_names_a_kit_that_cannot_be_read(repo) -> None:
    (repo / "tests" / "breakages").mkdir(parents=True)
    (repo / "tests" / "breakages" / "902-broken.json").write_text("{", encoding="utf-8")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and "902-broken.json: not a readable kit" in said


def test_the_start_up_check_holds_the_machine_while_its_tests_run(tmp_path, monkeypatch) -> None:
    """301 (T-eszkoz-or-uto-295): the full start-up check holds the machine's lock while its tests run, so a breakage
    run or another full run started meanwhile is refused (since 265 only the refusal of a second one was tested)."""
    seen: list[bool] = []

    class Stop(Exception):
        pass

    def run_tests(folder):
        seen.append(lock.is_held(preflight.FULL_RUN_LOCK))
        raise Stop

    monkeypatch.setattr(preflight, "log_folder", lambda: tmp_path)
    monkeypatch.setattr(preflight, "run_tests", run_tests)
    with pytest.raises(Stop):
        preflight.preflight()
    assert seen == [True] and not lock.is_held(preflight.FULL_RUN_LOCK)  # held while they ran, free after


def test_the_tests_own_lock_outlives_a_test_s_monkeypatch_undo(monkeypatch, tmp_path_factory) -> None:
    """301 (T-eszkoz-or-uto-295): the tests' own lock is its own patch (tests/conftest.py), so a test that undoes its
    `monkeypatch` midway still never takes the machine's real lock, as the JEV cache's (288)."""
    monkeypatch.setattr(preflight, "STALE_SHOWN", preflight.STALE_SHOWN + 1)  # anything the test patches itself
    monkeypatch.undo()
    assert preflight.FULL_RUN_LOCK.is_relative_to(tmp_path_factory.getbasetemp())


def test_the_start_up_check_names_a_kit_s_file_it_may_not_open(repo, monkeypatch) -> None:
    """307 (T-eszkoz-or-uto-301), 309: here beside its sibling; the `OSError` half of the stale check's catch."""
    _kit(repo)
    read = breakages._read

    def refused(path):
        if path.name == "code.py":
            raise PermissionError(13, "Access is denied", str(path))
        return read(path)

    monkeypatch.setattr(breakages, "_read", refused)
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and "900-x.json limit-edge: code.py cannot be read (PermissionError)" in said


def test_the_start_up_check_names_a_file_a_kit_names_that_cannot_be_read(repo) -> None:
    """301 (T-eszkoz-or-uto-295): a named file that is not UTF-8 is a stale line with its reason, not a traceback."""
    (repo / "code.py").write_bytes(b"def limit(n):\n    return n \xff 3\n")
    _kit(repo)
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and "900-x.json limit-edge: code.py cannot be read (UnicodeDecodeError)" in said
