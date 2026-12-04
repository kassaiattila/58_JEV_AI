"""307 (T-eszkoz-or-uto-301, T-release-uto-306): the developer tools' review leftovers.

Plain-language summary: a breakage run stopped midway leaves a note so the next run can put the file back; a file it
can no longer read is now refused by name instead of ending in a stack trace. The other tests pin what the reviews
found untested: the start-up check names a kit's file it may not open, the machine lock's holders word for word, the
language guard reads a link to a folder (only a real folder, an added nested repository, is passed over), a round that
found every set's cases says nothing of "no case", and a taught pack's activation gate passes over a round that found
no case. Invented files, kits and receipts only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jav.devtools import breakages, lang_guard, preflight
from jav.devtools.breakages import NOTE, BreakageError
from jav.evals import goldens, type_teaching

CODE = "def limit(n):\n    return n > 3\n"
BROKEN = CODE.replace("n > 3", "n >= 3")


def _entry() -> dict:
    return {"id": "limit-edge", "file": "code.py", "old": "n > 3", "new": "n >= 3", "tests": ["tests/test_code.py"],
            "why": "the edge is excluded"}


def _kit(root: Path) -> Path:
    path = root / "tests" / "breakages" / "900-x.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"meta": {"stage": "000"}, "breakages": [_entry()]}), encoding="utf-8")
    return path


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "code.py").write_bytes(CODE.encode("utf-8"))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_code.py").write_text("", encoding="utf-8")
    return tmp_path


def _left_by_a_stopped_run(root: Path) -> None:
    [b] = breakages.load([_kit(root)], root)
    breakages._note(root, b, CODE, BROKEN)
    (root / "code.py").write_bytes(BROKEN.encode("utf-8"))


def test_a_stopped_run_s_file_that_is_not_text_is_refused_by_name(repo) -> None:
    _left_by_a_stopped_run(repo)
    (repo / "code.py").write_bytes(b"def limit(n):\n    return n \xff 3\n")
    with pytest.raises(BreakageError, match=r"code\.py cannot be read after a stopped run left the breakage "
                                            r"limit-edge in it \(UnicodeDecodeError\): nothing put back"):
        breakages.restore_left(repo)
    assert (repo / NOTE).exists()  # the note keeps the original


def test_a_stopped_run_s_file_that_cannot_be_opened_is_refused_by_name(repo, monkeypatch) -> None:
    _left_by_a_stopped_run(repo)

    def refused(path):
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(breakages, "_read", refused)
    with pytest.raises(BreakageError, match=r"cannot be read after a stopped run .* \(PermissionError\)"):
        breakages.restore_left(repo)


def test_the_start_up_check_names_a_kit_s_file_it_may_not_open(repo, monkeypatch) -> None:
    _kit(repo)
    read = breakages._read

    def refused(path):
        if path.name == "code.py":
            raise PermissionError(13, "Access is denied", str(path))
        return read(path)

    monkeypatch.setattr(breakages, "_read", refused)
    ok, said = preflight.breakage_kits_status(repo)
    assert not ok and "900-x.json limit-edge: code.py cannot be read (PermissionError)" in said


def test_the_machine_lock_s_holders_are_named_word_for_word() -> None:
    assert preflight.FULL_RUN_HOLDERS == "a full test run, a before/after comparison or a breakage run"


def test_the_language_guard_reads_a_link_to_a_folder(tmp_path, monkeypatch) -> None:
    (tmp_path / "linked").mkdir()
    monkeypatch.setattr(lang_guard, "files_to_scan", lambda root: ["linked"])
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "linked" or real(self))
    with pytest.raises(lang_guard.UnreadableFile, match="linked could not be read"):
        lang_guard.scan(tmp_path, lang_guard.Guard(version="1", allow=(), baseline={}))


def test_a_round_that_found_every_set_s_cases_says_nothing_of_no_case(tmp_path, capsys) -> None:
    found = goldens.Golden(key="types", layer="type", owner="detect", what="an invented set", engines=("jev",),
                           count=lambda: 2, module=__name__,
                           measure=lambda options: goldens.Outcome(cases=2, answered=2, right=2, scored=2))
    goldens.measure_round([found], goldens.Options(), runs_dir=tmp_path)
    assert "Found no case" not in capsys.readouterr().out


def _receipt(folder: Path, stamp: str, commit: str, row: dict) -> None:
    head = {"receipt": "measure", "commit": commit, "clean": True, "engine": "jev", "use_cache": True}
    (folder / f"{stamp}_measure.jsonl").write_text(json.dumps(head) + "\n" + json.dumps(row) + "\n", encoding="utf-8")


def test_a_taught_pack_s_gate_passes_over_a_round_that_found_no_case(tmp_path, monkeypatch) -> None:
    key, name = "invented_pack", "taught:invented_pack:evaluation"
    measured = {"key": name, "cases": 3, "answered": 3, "right": 3, "scored": 3, "without_result": 0,
                "refused": None, "error": None}
    monkeypatch.setattr(goldens, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(type_teaching, "files_now", lambda k: {})
    _receipt(tmp_path, "20261202_100000", "bbb", {**measured, "cases": 0, "answered": 0, "right": 0, "scored": 0})
    with pytest.raises(type_teaching.TeachingError, match="was never measured"):  # a no-case round alone measured nothing
        type_teaching.evaluation_gate(key, files_then=lambda commit, k: {})
    _receipt(tmp_path, "20261201_100000", "aaa", measured)
    assert type_teaching.evaluation_gate(key, files_then=lambda commit, k: {})["commit"] == "aaa"
