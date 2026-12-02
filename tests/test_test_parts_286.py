"""286 (plan 286, S1): the full test suite in parts, and the memory note before a run.

On a machine short of memory a whole test run was stopped by the machine four times in one day. The suite can now run in
parts, one after another: the K-th of N parts of the Python test files (dealt out in turn, in fewer processes) and of
the UI tests (vitest's own split, with the type check, ESLint and the translations in part 1). Each run keeps a record
of the code state it tested, and the end of a run says which parts of that state are green. Before a run the command
says the free memory and the running processes, and advises parts when a whole run would not fit. Synthetic folders
and stand-ins; no test suite is run.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from jav.cli import main
from jav.core.config import LEGACY_ROOT_ENV, OLD_PROJECT_ROOT, PROJECT_ROOT
from jav.devtools import preflight, test_worktree
from jav.devtools.test_worktree import WorktreeError


@pytest.mark.parametrize(("text", "part"), [("3/8", (3, 8)), (" 1/1 ", (1, 1)), ("64/64", (64, 64))])
def test_a_part_is_read_as_k_of_n(text, part) -> None:
    assert test_worktree.parse_part(text) == part


@pytest.mark.parametrize("text", ["0/8", "9/8", "3", "a/b", "3/0", "1/65", "-1/8", "3/8/2", ""])
def test_anything_else_is_not_a_part(text) -> None:
    with pytest.raises(ValueError, match="a part"):
        test_worktree.parse_part(text)


def _suite(root: Path, names: list[str]) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("def test_x():\n    pass\n", encoding="utf-8")


def test_the_parts_together_are_the_whole_suite_each_file_once(tmp_path) -> None:
    names = [f"tests/test_m{i:02d}.py" for i in range(10)] + ["tests/sub/test_deep.py", "tests/check_test.py"]
    _suite(tmp_path, [*names, "tests/conftest.py", "tests/helpers.py", "tests/breakages/kit.json"])
    parts = [test_worktree.part_files(tmp_path, (k, 4)) for k in range(1, 5)]
    flat = [name for part in parts for name in part]
    assert sorted(flat) == sorted(names) and len(flat) == len(set(flat))
    assert parts[0] == sorted(names)[0::4]  # dealt out in turn, so fast and slow modules spread over the parts
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


def test_more_parts_than_files_are_refused(tmp_path) -> None:
    """An empty part would hand pytest no file at all, and pytest would then run the whole suite."""
    _suite(tmp_path, ["tests/test_a.py", "tests/test_b.py"])
    assert test_worktree.part_files(tmp_path, (2, 2)) == ["tests/test_b.py"]
    with pytest.raises(WorktreeError, match="3 parts for 2 test file"):
        test_worktree.part_files(tmp_path, (3, 3))


def _bounded_stand_in(monkeypatch, stdout: str = "1 passed in 0.1s\n", code: int = 0) -> list[list[str]]:
    seen: list[list[str]] = []

    def bounded(cmd, **_kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, code, stdout, "")

    monkeypatch.setattr(preflight, "_bounded", bounded)
    monkeypatch.setattr(preflight, "_prune_logs", lambda _root: None)
    return seen


def test_a_python_part_runs_its_files_in_fewer_processes(tmp_path, monkeypatch) -> None:
    seen = _bounded_stand_in(monkeypatch)
    monkeypatch.setattr(preflight, "parallel_workers", lambda: 5)
    assert preflight.run_pytest(tmp_path, files=["tests/test_a.py", "tests/test_b.py"], max_workers=3) == (
        True, "1 passed in 0.1s")
    cmd = seen[-1]
    assert cmd[3:5] == ["tests/test_a.py", "tests/test_b.py"] and "tests/" not in cmd
    assert cmd[cmd.index("-n") + 1] == "3"
    preflight.run_pytest(tmp_path)  # a whole run: the folder, and the processes the machine allows
    assert "tests/" in seen[-1] and seen[-1][seen[-1].index("-n") + 1] == "5"
    preflight.run_pytest(tmp_path, files=["tests/test_a.py"], max_workers=1)
    assert "-n" not in seen[-1]  # one process gains nothing over xdist's overhead


def test_a_run_that_prunes_nothing_leaves_the_log_folders_to_its_caller(tmp_path, monkeypatch) -> None:
    _bounded_stand_in(monkeypatch)
    pruned: list[Path] = []
    monkeypatch.setattr(preflight, "_prune_logs", pruned.append)
    preflight.run_pytest(tmp_path, prune=False)
    assert pruned == []
    preflight.run_pytest(tmp_path)
    assert pruned == [tmp_path.parent]


def test_an_empty_part_is_refused_before_pytest_runs(tmp_path, monkeypatch) -> None:
    seen = _bounded_stand_in(monkeypatch)
    with pytest.raises(ValueError, match="empty part"):
        preflight.run_pytest(tmp_path, files=[])
    assert seen == []


def _ui_tools(tmp_path: Path) -> Path:
    ui = tmp_path / "ui"
    (ui / "node_modules" / ".bin").mkdir(parents=True)
    for name in ("tsc", "vitest", "eslint"):
        (ui / "node_modules" / ".bin" / f"{name}.cmd").write_text("", encoding="utf-8")
    return ui


def test_a_ui_part_runs_its_share_and_the_static_checks_only_with_part_1(tmp_path, monkeypatch) -> None:
    ui = _ui_tools(tmp_path)
    seen = _bounded_stand_in(monkeypatch, stdout=" Tests  12 passed (12)\n")
    monkeypatch.setattr(preflight.shutil, "which", lambda _name: "node")

    def ran() -> list[str]:
        return [Path(cmd[0]).stem for cmd in seen]

    ok, summary = preflight.run_ui_checks(tmp_path, ui_dir=ui, shard=(2, 3))
    assert ok and ran() == ["vitest"] and "--shard=2/3" in seen[-1]
    assert summary == "type check, ESLint and translations: with part 1; part 2/3: Tests 12 passed (12)"
    seen.clear()
    ok, summary = preflight.run_ui_checks(tmp_path, ui_dir=ui, shard=(1, 3))
    assert ok and ran() == ["tsc", "eslint", "node", "node", "vitest"] and "--shard=1/3" in seen[-1]
    assert summary == "type check, ESLint and translations OK; part 1/3: Tests 12 passed (12)"
    seen.clear()
    ok, summary = preflight.run_ui_checks(tmp_path, ui_dir=ui)  # the whole UI suite, as before
    assert ok and ran()[-1] == "vitest" and not any(arg.startswith("--shard") for arg in seen[-1])
    assert summary == "type check, ESLint and translations OK; Tests 12 passed (12)"


def test_a_failed_translation_check_fails_part_1_before_its_tests(tmp_path, monkeypatch) -> None:
    ui = _ui_tools(tmp_path)
    seen: list[list[str]] = []

    def bounded(cmd, **_kw):
        seen.append(cmd)
        if Path(cmd[0]).stem == "node":
            return subprocess.CompletedProcess(cmd, 1, "", "check-i18n: 2 label(s) without a translation\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(preflight, "_bounded", bounded)
    monkeypatch.setattr(preflight.shutil, "which", lambda _name: "node")
    ok, summary = preflight.run_ui_checks(tmp_path, ui_dir=ui, shard=(1, 3))
    assert not ok and summary == "translations: check-i18n: 2 label(s) without a translation"
    assert [Path(c[0]).stem for c in seen] == ["tsc", "eslint", "node"]  # the tests do not run after it


def test_the_shared_runner_passes_a_parts_options_on_and_keeps_its_defaults(tmp_path, monkeypatch) -> None:
    seen: dict[str, dict[str, object]] = {}

    def tests(_folder, **kw):
        seen["pytest"] = kw
        return True, "tests"

    def checks(_folder, **kw):
        seen["ui"] = kw
        return True, "ui"

    monkeypatch.setattr(preflight, "run_pytest", tests)
    monkeypatch.setattr(preflight, "run_ui_checks", checks)
    assert preflight.run_tests(tmp_path) == ((True, "tests"), (True, "ui"))
    assert seen["pytest"] == {"root": PROJECT_ROOT, "env": None, "files": None, "max_workers": None, "prune": True}
    assert seen["ui"] == {"ui_dir": PROJECT_ROOT / "ui", "shard": None}
    copy = tmp_path / "wt"
    preflight.run_tests(tmp_path, root=copy, env={"A": "1"}, files=["tests/test_a.py"], max_workers=3, prune=False,
                        shard=(2, 3))
    assert seen["pytest"] == {"root": copy, "env": {"A": "1"}, "files": ["tests/test_a.py"], "max_workers": 3,
                              "prune": False}
    assert seen["ui"] == {"ui_dir": copy / "ui", "shard": (2, 3)}


def test_a_failed_type_check_fails_part_1_before_its_tests(tmp_path, monkeypatch) -> None:
    ui = _ui_tools(tmp_path)
    seen = _bounded_stand_in(monkeypatch, stdout="src/a.ts(1,1): error TS2322\n", code=2)
    ok, summary = preflight.run_ui_checks(tmp_path, ui_dir=ui, shard=(1, 3))
    assert not ok and summary.startswith("type check: src/a.ts") and [Path(c[0]).stem for c in seen] == ["tsc"]


@pytest.fixture()
def stand_ins(tmp_path, monkeypatch) -> dict[str, list[dict[str, object]]]:
    calls: dict[str, list[dict[str, object]]] = {"pytest": [], "ui": []}
    monkeypatch.setattr(test_worktree, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(test_worktree, "state_digest", lambda: "0123456789abcdef")
    monkeypatch.setattr(test_worktree, "prepare", lambda _worktree: (tmp_path / "wt", "a" * 40, 2))
    monkeypatch.setattr(test_worktree, "part_files", lambda _root, part: [f"tests/test_{part[0]}_of_{part[1]}.py"])
    monkeypatch.setattr(preflight, "full_run_lock", contextlib.nullcontext)  # this suite may itself run under the lock

    def tests(_folder, **kw):
        calls["pytest"].append(kw)
        return True, "3 passed"

    def checks(_folder, **kw):
        calls["ui"].append(kw)
        return True, "ui green"

    monkeypatch.setattr(preflight, "run_pytest", tests)
    monkeypatch.setattr(preflight, "run_ui_checks", checks)
    return calls


def _record_of(folder: Path) -> dict[str, object]:
    return json.loads((folder / "record.json").read_text(encoding="utf-8"))


def test_a_python_part_runs_only_its_files_and_keeps_a_record(stand_ins, tmp_path) -> None:
    ok, lines, folder = test_worktree.run(part=(2, 8))
    assert ok and stand_ins["ui"] == []
    [kw] = stand_ins["pytest"]
    assert kw["files"] == ["tests/test_2_of_8.py"] and kw["max_workers"] == test_worktree.PART_TEST_WORKERS
    assert kw["root"] == tmp_path / "wt" and kw["env"][LEGACY_ROOT_ENV] == str(OLD_PROJECT_ROOT)
    assert kw["prune"] is False  # the test worktree prunes its run folders itself, keeping this state's
    assert lines[1:3] == ["pytest part 2/8 (1 file(s)): 3 passed",
                          "UI: not run (a Python part; the UI's parts go with --ui-part)"]
    assert lines[3] == "this code state (0123456789abcdef): Python parts 2 of 8 green; UI not run"
    record = _record_of(folder)
    assert isinstance(record.pop("finished"), float)
    assert record == {"state": "0123456789abcdef", "commit": "a" * 40, "python": [2, 8], "python_ok": True, "ui": None,
                      "ui_ok": None}
    assert (folder / "summary.txt").read_text(encoding="utf-8").splitlines() == lines


def test_a_ui_part_runs_only_the_ui(stand_ins, tmp_path) -> None:
    ok, lines, folder = test_worktree.run(ui_part=(1, 3))
    assert ok and stand_ins["pytest"] == [] and stand_ins["ui"][0]["shard"] == (1, 3)
    assert stand_ins["ui"][0]["ui_dir"] == tmp_path / "wt" / "ui"  # the copy's UI, never the main folder's
    assert lines[1:3] == ["pytest: not run (a UI part)", "UI: ui green"]
    assert _record_of(folder)["ui"] == [1, 3] and _record_of(folder)["python"] is None


def test_both_parts_run_side_by_side_and_a_whole_run_is_unchanged(stand_ins) -> None:
    test_worktree.run(part=(1, 8), ui_part=(1, 3))
    assert len(stand_ins["pytest"]) == 1 and stand_ins["ui"][0]["shard"] == (1, 3)
    stand_ins["pytest"].clear()
    stand_ins["ui"].clear()
    ok, lines, folder = test_worktree.run()
    assert stand_ins["pytest"][0]["files"] is None and stand_ins["pytest"][0]["max_workers"] is None
    assert stand_ins["ui"][0]["shard"] is None
    assert lines[1:3] == ["pytest: 3 passed", "UI: ui green"]
    assert (_record_of(folder)["python"], _record_of(folder)["ui"]) == ("all", "all")
    stand_ins["pytest"].clear()
    stand_ins["ui"].clear()
    ok, lines, folder = test_worktree.run(ui=False)
    assert ok and stand_ins["ui"] == [] and not any(line.startswith("UI:") for line in lines)


@pytest.mark.parametrize("kw", [{"part": (1, 0)}, {"part": (0, 3)}, {"ui_part": (2, 1)}, {"part": (1, 65)}])
def test_a_part_out_of_range_is_refused_before_anything_runs(stand_ins, kw) -> None:
    with pytest.raises(WorktreeError, match="a part needs 1 <= K <= N"):
        test_worktree.run(**kw)
    assert stand_ins["pytest"] == [] and stand_ins["ui"] == []


def test_a_ui_part_cannot_go_with_no_ui(stand_ins) -> None:
    with pytest.raises(WorktreeError, match="cannot go with --no-ui"):
        test_worktree.run(ui=False, ui_part=(1, 3))
    assert stand_ins["pytest"] == [] and stand_ins["ui"] == []


def test_a_ui_part_that_ran_nothing_is_not_green(stand_ins, monkeypatch) -> None:
    monkeypatch.setattr(preflight, "run_ui_checks", lambda _folder, **_kw: None)
    ok, lines, folder = test_worktree.run(ui_part=(1, 3))
    assert not ok and lines[2] == "UI: not run (the UI's packages are not installed)"
    assert _record_of(folder)["ui"] is None


@pytest.mark.parametrize("kw", [{"ui_part": (2, 3)}, {}])
def test_a_failed_ui_result_fails_the_run_and_its_record(stand_ins, monkeypatch, kw) -> None:
    monkeypatch.setattr(preflight, "run_ui_checks", lambda _folder, **_kw: (False, "1 failed"))
    ok, lines, folder = test_worktree.run(**kw)
    assert not ok and _record_of(folder)["ui_ok"] is False and "UI: 1 failed" in lines


def test_work_changed_while_it_was_copied_counts_for_no_state(stand_ins, monkeypatch, tmp_path) -> None:
    work = {"state": "0123456789abcdef"}

    def prepare(_worktree):
        work["state"] = "fedcba9876543210"  # a file saved while the work was copied
        return tmp_path / "wt", "a" * 40, 2

    monkeypatch.setattr(test_worktree, "state_digest", lambda: work["state"])
    monkeypatch.setattr(test_worktree, "prepare", prepare)
    monkeypatch.setattr(preflight, "KEEP_LOGS", 1)
    for i in range(3):  # parts of the state the run set out to test stay
        _run_folder(tmp_path / "runs", f"20200101_00000{i}_1", "0123456789abcdef")
    ok, lines, folder = test_worktree.run(part=(1, 8))
    assert [f"20200101_00000{i}_1" for i in range(3)] == sorted(p.name for p in (tmp_path / "runs").iterdir())[:3]
    assert ok and not (folder / "record.json").exists()
    assert lines[-1] == "the work changed while it was copied: this run counts for no code state"


def test_a_run_prunes_the_other_states_runs_and_keeps_its_own(stand_ins, monkeypatch, tmp_path) -> None:
    runs = tmp_path / "runs"
    monkeypatch.setattr(preflight, "KEEP_LOGS", 2)
    for i in range(3):
        _run_folder(runs, f"20200101_00000{i}_1", "0123456789abcdef")  # older parts of the state now tested
    for i in range(4):
        _run_folder(runs, f"20200102_00000{i}_1", "another")
    ok, lines, folder = test_worktree.run(part=(1, 8))
    kept = sorted(p.name for p in runs.iterdir())
    assert [f"20200101_00000{i}_1" for i in range(3)] == kept[:3] and folder.name in kept
    assert kept[3:5] == ["20200102_000002_1", "20200102_000003_1"] and len(kept) == 6
    assert lines[-1].endswith("Python parts 1 of 8 green; UI not run")


def test_a_failed_part_fails_the_run_and_its_record(stand_ins, monkeypatch) -> None:
    monkeypatch.setattr(preflight, "run_pytest", lambda _folder, **_kw: (False, "1 failed"))
    ok, lines, folder = test_worktree.run(part=(1, 8))
    assert not ok and _record_of(folder)["python_ok"] is False
    assert lines[-1].endswith("Python no part of 8 green; UI not run")


def _record(runs: Path, name: str, **fields: object) -> None:
    folder = runs / name
    folder.mkdir(parents=True)
    record = {"state": "s1", "commit": "c", "python": None, "python_ok": None, "ui": None, "ui_ok": None, **fields}
    (folder / "record.json").write_text(json.dumps(record), encoding="utf-8")


def test_the_parts_of_one_state_add_up_to_the_whole_suite(tmp_path) -> None:
    runs = tmp_path / "runs"
    for k in (1, 2):
        _record(runs, f"20261201_10000{k}_1", python=[k, 3], python_ok=True)
    assert test_worktree.coverage("s1", runs) == "this code state (s1): Python parts 1, 2 of 3 green; UI not run"
    _record(runs, "20261201_100003_1", python=[3, 3], python_ok=True, ui=[1, 2], ui_ok=True)
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python every part of 3 green; UI parts 1 of 2 green")
    _record(runs, "20261201_100004_1", ui=[2, 2], ui_ok=True)
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python every part of 3 green; UI every part of 2 green; the whole suite is green")


def test_another_state_a_failed_part_and_a_broken_record_do_not_count(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "a_1", python=[1, 2], python_ok=True)
    _record(runs, "a_2", python=[2, 2], python_ok=False)
    (runs / "a_3").mkdir()
    (runs / "a_3" / "record.json").write_text('{"state": "s1", "pyth', encoding="utf-8")  # a run stopped mid-write
    _record(runs, "a_4", python=[2, 2], python_ok=True, state="other")  # the latest, but of other code
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python parts 1 of 2 green; UI not run; 1 record(s) could not be read")


def test_an_unreadable_record_withdraws_the_whole_suite_claim(tmp_path) -> None:
    """It could be a newer red run of the same state."""
    runs = tmp_path / "runs"
    _record(runs, "u_1", python="all", python_ok=True, ui="all", ui_ok=True)
    assert test_worktree.coverage("s1", runs).endswith("the whole suite is green")
    (runs / "u_2").mkdir()
    (runs / "u_2" / "record.json").write_text("[1, 2]", encoding="utf-8")  # JSON, but not a record
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python whole suite green; UI whole suite green; 1 record(s) could not be read")


def test_the_runs_count_in_the_order_they_finished_not_by_folder_name(tmp_path) -> None:
    """The folders are named in local time, which goes back an hour once a year."""
    runs = tmp_path / "runs"
    _record(runs, "f_1", python=[1, 1], python_ok=False, finished=2000.0)  # sorts first, finished last
    _record(runs, "f_2", python=[1, 1], python_ok=True, finished=1000.0)
    assert "Python no part of 1 green" in test_worktree.coverage("s1", runs)


def test_a_record_without_its_finish_time_counts_before_a_timed_one(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "h_1", python=[1, 1], python_ok=True, finished=1000.0)
    _record(runs, "h_2", python=[1, 1], python_ok=False)  # an older run's record: no time, later folder name
    assert "Python every part of 1 green" in test_worktree.coverage("s1", runs)


def test_a_split_above_the_limit_withdraws_nothing(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "i_1", python=[1, 1], python_ok=True)
    _record(runs, "i_2", python=[1, 65], python_ok=False)
    assert "Python every part of 1 green" in test_worktree.coverage("s1", runs)


def test_a_split_out_of_range_proves_nothing(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "g_1", python=[1, 0], python_ok=True)
    _record(runs, "g_2", python=[0, 0], python_ok=True)
    assert test_worktree.coverage("s1", runs) == "this code state (s1): Python not green; UI not run"


def test_a_later_run_of_a_part_replaces_an_earlier_one(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "b_1", python=[1, 1], python_ok=True)
    assert "Python every part of 1 green" in test_worktree.coverage("s1", runs)
    _record(runs, "b_2", python=[1, 1], python_ok=False)
    assert "Python no part of 1 green" in test_worktree.coverage("s1", runs)


def test_a_green_whole_run_covers_its_suite_until_a_later_one_fails(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "c_1", python="all", python_ok=True, ui="all", ui_ok=True)
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python whole suite green; UI whole suite green; the whole suite is green")
    _record(runs, "c_2", python="all", python_ok=False)
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python whole suite not green; UI whole suite green")


def test_a_red_whole_run_withdraws_the_splits_before_it(tmp_path) -> None:
    runs = tmp_path / "runs"
    for k in (1, 2):
        _record(runs, f"d_{k}", python=[k, 2], python_ok=True)
    _record(runs, "d_3", python="all", python_ok=False)
    assert test_worktree.coverage("s1", runs) == "this code state (s1): Python whole suite not green; UI not run"
    for k in (1, 2):  # newer green parts count again
        _record(runs, f"d_{k + 3}", python=[k, 2], python_ok=True)
    assert "Python every part of 2 green" in test_worktree.coverage("s1", runs)


def test_a_red_part_withdraws_an_earlier_green_whole_run_and_other_splits(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "e_1", python="all", python_ok=True, ui="all", ui_ok=True)
    for k in (1, 2, 3):
        _record(runs, f"e_{k + 1}", python=[k, 3], python_ok=True)
    _record(runs, "e_5", python=[1, 2], python_ok=True)
    _record(runs, "e_6", python=[2, 2], python_ok=False)
    assert test_worktree.coverage("s1", runs) == (
        "this code state (s1): Python parts 1 of 2 green; UI whole suite green")
    _record(runs, "e_7", python=[2, 2], python_ok=True)  # the red part run again, green
    assert test_worktree.coverage("s1", runs).endswith("Python every part of 2 green; UI whole suite green; "
                                                       "the whole suite is green")


def _run_folder(runs: Path, name: str, state: str | None) -> None:
    (runs / name).mkdir(parents=True)
    if state is not None:
        (runs / name / "record.json").write_text(json.dumps({"state": state}), encoding="utf-8")


def test_the_runs_of_the_tested_state_are_never_pruned(tmp_path, monkeypatch) -> None:
    runs = tmp_path / "runs"
    monkeypatch.setattr(preflight, "KEEP_LOGS", 3)
    for i in range(5):
        _run_folder(runs, f"20261201_10{i:02d}00_1", "s1")  # the oldest: a split of this state
    for i in range(6):
        _run_folder(runs, f"20261201_11{i:02d}00_1", "other" if i % 2 else None)
    (runs / "20261201_110000_1" / "record.json").write_text('{"state": "s1", "pyth', encoding="utf-8")  # cut short
    removed = test_worktree.prune_runs("s1", runs)
    assert removed == ["20261201_110000_1", "20261201_110100_1", "20261201_110200_1"]
    assert sorted(p.name for p in runs.iterdir()) == [f"20261201_10{i:02d}00_1" for i in range(5)] + [
        "20261201_110300_1", "20261201_110400_1", "20261201_110500_1"]
    assert test_worktree.prune_runs(None, runs) == [f"20261201_10{i:02d}00_1" for i in range(5)]  # no state: newest 3


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


def test_the_state_follows_the_content_of_the_work_not_only_its_file_list(tmp_path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "a.txt").write_bytes(b"a1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "start")
    clean = test_worktree.state_digest(root)
    (root / "a.txt").write_bytes(b"a2\n")
    changed = test_worktree.state_digest(root)
    (root / "a.txt").write_bytes(b"a3\n")  # the same changed file, other content
    other = test_worktree.state_digest(root)
    assert len({clean, changed, other}) == 3
    (root / "a.txt").write_bytes(b"a2\n")
    assert test_worktree.state_digest(root) == changed
    (root / "b.txt").write_bytes(b"new\n")
    with_new = test_worktree.state_digest(root)
    assert with_new != changed
    (root / "b.txt").unlink()
    (root / "a.txt").unlink()  # a deleted file is part of the state too
    deleted = test_worktree.state_digest(root)
    assert deleted not in {clean, changed, other, with_new}
    (root / "a.txt").write_bytes(b"a1\n")
    assert test_worktree.state_digest(root) == clean
    (root / "c.txt").write_bytes(b"c\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "second")
    assert test_worktree.state_digest(root) != clean  # another commit with a clean tree is another state


def test_the_processes_are_counted_by_name() -> None:
    names = ["python.exe", "pythonw.exe", "python3.12", "node.exe", "Code.exe", "explorer.exe", "PYTHON.EXE"]
    assert test_worktree.count_processes(names) == {"python": 4, "node": 1}


def test_both_process_lists_are_read_on_any_machine() -> None:
    windows = '"python.exe","10","Console","1","9 K"\n"node.exe","11","Console","1","9 K"\n'
    assert test_worktree.parse_process_list(windows, windows=True) == ["python.exe", "node.exe"]
    posix = "/usr/bin/python3\nnode\n\n/bin/bash\n"
    assert test_worktree.parse_process_list(posix, windows=False) == ["python3", "node", "bash"]


def test_a_process_list_that_does_not_answer_in_time_is_unknown(monkeypatch) -> None:
    def slow(cmd, **kw):
        assert kw["timeout"] == test_worktree.PROCESS_LIST_TIMEOUT_S  # a list that never answers must not hold the run
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(test_worktree.subprocess, "run", slow)
    assert test_worktree.running_processes() is None


def test_the_process_list_is_read_from_the_system(monkeypatch) -> None:
    if os.name == "nt":
        listing = ('"python.exe","10","Console","1","9 K"\n"node.exe","11","Console","1","9 K"\n'
                   '"explorer.exe","12","Console","1","9 K"\n')
    else:
        listing = "/usr/bin/python3\nnode\nbash\n"
    answers = [subprocess.CompletedProcess([], 0, listing, ""), subprocess.CompletedProcess([], 1, "", "denied")]

    def run(cmd, **_kw):
        assert cmd[0] == ("tasklist" if os.name == "nt" else "ps")
        return answers.pop(0)

    monkeypatch.setattr(test_worktree.subprocess, "run", run)
    assert test_worktree.running_processes() == {"python": 1, "node": 1}
    assert test_worktree.running_processes() is None  # the list could not be read

    def broken(cmd, **_kw):
        raise OSError("no such program")

    monkeypatch.setattr(test_worktree.subprocess, "run", broken)
    assert test_worktree.running_processes() is None


def test_the_note_advises_parts_only_when_a_whole_run_would_not_fit(monkeypatch) -> None:
    monkeypatch.setattr(test_worktree, "running_processes", lambda: {"python": 4, "node": 2})
    monkeypatch.setattr(preflight, "available_memory_gb", lambda: 6.0)
    note = test_worktree.memory_note(in_parts=False)
    assert note.startswith("memory: 6.0 GB free; running: python 4, node 2; a whole run takes about 11 GB")
    assert "--part K/N" in note and "--ui-part K/N" in note
    assert test_worktree.memory_note(in_parts=True) == "memory: 6.0 GB free; running: python 4, node 2"
    monkeypatch.setattr(preflight, "available_memory_gb", lambda: test_worktree.WHOLE_RUN_GB)
    assert "in parts" not in test_worktree.memory_note(in_parts=False)  # exactly enough is enough
    monkeypatch.setattr(preflight, "available_memory_gb", lambda: test_worktree.WHOLE_RUN_GB - 0.1)
    assert "in parts" in test_worktree.memory_note(in_parts=False)
    monkeypatch.setattr(preflight, "available_memory_gb", lambda: None)
    monkeypatch.setattr(test_worktree, "running_processes", lambda: None)
    assert test_worktree.memory_note(in_parts=False) == "memory: the free amount is unknown; running processes: unknown"


def test_the_command_says_the_memory_first_and_passes_the_parts(monkeypatch, capsys) -> None:
    monkeypatch.setattr(test_worktree, "memory_note", lambda *, in_parts: f"memory note, in parts: {in_parts}")
    seen: dict[str, object] = {}

    def run(**kw):
        seen.update(kw)
        return True, ["a line"], Path("log")

    monkeypatch.setattr(test_worktree, "run", run)
    assert main(["test-worktree", "--part", "2/8"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == ["memory note, in parts: True", "a line"]
    assert seen == {"ui": True, "part": (2, 8), "ui_part": None}
    assert main(["test-worktree"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "memory note, in parts: False"
    assert seen == {"ui": True, "part": None, "ui_part": None}
    assert main(["test-worktree", "--ui-part", "1/3"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "memory note, in parts: True"
    assert seen == {"ui": True, "part": None, "ui_part": (1, 3)}


def test_the_command_refuses_a_ui_part_without_the_ui_and_a_part_that_is_none(monkeypatch, capsys) -> None:
    monkeypatch.setattr(test_worktree, "run", lambda **_kw: pytest.fail("no run may start"))
    assert main(["test-worktree", "--no-ui", "--ui-part", "1/3"]) == 2
    assert "cannot go with --no-ui" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["test-worktree", "--part", "0/8"])
    assert "a part needs 1 <= K <= N" in capsys.readouterr().err
