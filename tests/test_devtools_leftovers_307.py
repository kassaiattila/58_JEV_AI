"""307 (T-eszkoz-or-uto-301, T-release-uto-306): the developer tools' review leftovers.

Plain-language summary: the reviews found these untested (309: the stopped run's refusals and the start-up check's
unopenable file moved beside their kin, `test_breakages_ui_286` and `test_breakages_machine_295`): the machine lock's
holders word for word, the
language guard reads a link to a folder (only a real folder, an added nested repository, is passed over), a round that
found every set's cases says nothing of "no case", and a taught pack's activation gate passes over a round that found
no case. Invented files, kits and receipts only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jav.devtools import lang_guard, preflight
from jav.evals import goldens, type_teaching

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
