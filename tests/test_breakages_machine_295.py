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
import tempfile
from pathlib import Path

import pytest

from jav.core.config import PROJECT_ROOT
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


def test_the_tests_have_a_full_run_lock_of_their_own() -> None:
    assert preflight.FULL_RUN_LOCK != Path(tempfile.gettempdir()) / "jav-full-test-run.lock"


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
    assert capsys.readouterr().out.startswith(f"refused: {breakages.HEAVY_RUN}")


def test_the_start_up_check_passes_kits_whose_lines_are_in_place(repo) -> None:
    assert preflight.breakage_kits_status(repo / "none") == (True, "no breakage kit")
    _kit(repo)
    assert preflight.breakage_kits_status(repo) == (True, "1 kit(s), 1 line(s), every line in place")


def test_the_start_up_check_names_a_stale_line_with_its_kit(repo) -> None:
    _kit(repo)
    _kit(repo, "901-y.json", old="n < 0")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.startswith("1 stale line(s) (`python -m jav.devtools.breakages check <kit>`): ")
    assert said.endswith("901-y.json limit-edge: its line is in code.py 0 times") and "900-x.json" not in said


def test_the_start_up_check_counts_the_stale_lines_past_those_it_names(repo) -> None:
    for n in range(preflight.STALE_SHOWN + 2):
        _kit(repo, f"9{n:02d}-z.json", old=f"gone {n}")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and said.startswith(f"{preflight.STALE_SHOWN + 2} stale line(s)") and said.endswith("; and 2 more")
    assert said.count("its line is in code.py 0 times") == preflight.STALE_SHOWN


def test_the_start_up_check_names_a_kit_that_cannot_be_read(repo) -> None:
    (repo / "tests" / "breakages").mkdir(parents=True)
    (repo / "tests" / "breakages" / "902-broken.json").write_text("{", encoding="utf-8")
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and "902-broken.json: not a readable kit" in said


def test_every_kit_of_the_repository_has_its_lines_in_place() -> None:
    ok, said = preflight.breakage_kits_status(PROJECT_ROOT)
    assert ok, said
