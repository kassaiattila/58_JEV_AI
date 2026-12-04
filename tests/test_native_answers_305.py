"""305 (T-estimate-uto-302): the native reading's judgement answers under the lost-answers protection.

Plain-language summary: since v1.93.0 the backup carries the native reading's judgement answers, but if their folder
emptied, the backup still succeeded without a word and the pruning removed, in time, the last backup still holding them.
Now their kinds are counted as `native/<kind>` like the other saved answers: a kind gone is told, here and at the
second place, and its newest holder is kept from pruning until it is back. A refused look at an answers' folder fails
that part only; a measurement that cannot count them says why on the screen and in its receipt. Invented answers only.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from jav.app import work
from jav.cli import main
from jav.core import config, store
from jav.evals import goldens
from jav.runtime import backup


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _native(db: Path) -> Path:
    cache = db / "native" / "provider_cache"
    (cache / "decisions").mkdir(parents=True, exist_ok=True)
    (cache / "n1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    (cache / "decisions" / "d1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    (cache / config.CACHE_VERSIONS_FILE).write_text("{}", encoding="utf-8")
    return cache


def _names(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_dir() and backup._STAMP.match(p.name))


def test_the_native_answers_are_counted_under_their_own_prefix(db) -> None:
    (config.CACHE_DIR).mkdir(parents=True, exist_ok=True)
    (config.CACHE_DIR / "j1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    _native(db)
    m = backup.backup(out_root=db / "local", keep=2)
    assert m["ok"] and m["answers_now"] == {"jev": 1, "native/jev": 1, "native/decisions": 1}


def test_a_native_kind_gone_is_told_and_its_newest_holder_kept_until_it_is_back(db, caplog) -> None:
    root = db / "local"
    cache = _native(db)
    first = Path(backup.backup(out_root=root, keep=1)["dir"]).name
    (cache / "n1.json").unlink()  # the native JEV answers empty; the folder's other answers stay
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        second = backup.backup(out_root=root, keep=1)
    assert second["ok"] and second["answers_lost"] == {"native/jev": first}
    said = [r.getMessage() for r in caplog.records if "kind native/jev are gone" in r.getMessage()]
    assert said and first in said[0] and backup.NATIVE_ANSWERS_ARCHIVE in said[0] and "provider_cache" in said[0]
    assert first in _names(root)  # kept from pruning although keep is 1
    (cache / "n1.json").write_text('{"answer": "invented"}', encoding="utf-8")  # unpacked again
    third = backup.backup(out_root=root, keep=1)
    assert third["answers_lost"] == {} and _names(root) == [Path(third["dir"]).name]


def test_the_whole_native_folder_gone_is_told_kind_by_kind(db) -> None:
    root = db / "local"
    cache = _native(db)
    first = Path(backup.backup(out_root=root, keep=1)["dir"]).name
    for p in sorted(cache.rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()
    m = backup.backup(out_root=root, keep=1)
    assert m["ok"] and m["answers_lost"] == {"native/jev": first, "native/decisions": first}


def test_a_native_kind_gone_is_kept_at_the_second_place_too(db) -> None:
    root, nas = db / "local", db / "nas"
    cache = _native(db)
    first = Path(backup.backup(out_root=root, keep=1, copy_to=nas)["dir"]).name
    (cache / "n1.json").unlink()
    m = backup.backup(out_root=root, keep=1, copy_to=nas)
    assert m["copy"]["ok"] and m["copy"]["answers_lost"] == {"native/jev": first} and first in _names(nas)


def test_the_backup_command_names_the_native_archive_and_folder(db, capsys) -> None:
    root = db / "local"
    cache = _native(db)
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 0
    (cache / "n1.json").unlink()
    capsys.readouterr()
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 3
    out = capsys.readouterr().out
    assert ("the saved answers of kind native/jev are gone" in out and f"({backup.NATIVE_ANSWERS_ARCHIVE})" in out
            and "unpack it into store/native/provider_cache/" in out)


@pytest.mark.parametrize(("kind", "archive"), [("jev", "answer-cache.zip"), ("answers/openai", "answer-cache.zip"),
                                               ("native/jev", "native-answers.zip")])
def test_each_kind_names_its_archive(kind, archive) -> None:
    assert backup.archive_of_kind(kind) == archive


def test_a_refused_look_at_an_answers_folder_fails_that_part_only(db, monkeypatch) -> None:
    cache = _native(db)
    real = Path.is_dir

    def is_dir(self):
        if self == cache:
            raise PermissionError("refused")
        return real(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    m = backup.backup(out_root=db / "local", keep=2)
    entry = next(f for f in m["files"] if f["file"] == backup.NATIVE_ANSWERS_ARCHIVE)
    assert m["ok"] is False and entry["integrity"] == "PermissionError: refused" and m["store_ok"]
    assert Path(m["dir"], "s.sqlite").is_file()  # the store copy stays: a failed part, not a lost backup


def test_a_round_that_cannot_count_the_native_answers_says_why(tmp_path, monkeypatch, capsys) -> None:
    copy = tmp_path / "measure" / "jav-copy.sqlite"
    (copy.parent / "native" / "provider_cache").mkdir(parents=True)
    (copy.parent / "native" / "provider_cache" / "a1.json").write_text("{}", encoding="utf-8")

    def refused(folder):
        raise PermissionError("refused")

    monkeypatch.setattr(backup, "_walk", refused)
    invented = goldens.Golden(key="rules:invented-305", layer="rules", owner="rule_proposal", what="an invented set",
                              engines=(), count=lambda: 1, module=__name__,
                              measure=lambda options: goldens.Outcome(cases=1, answered=1, right=1, scored=1))
    r = goldens.measure_round([invented], goldens.Options(), runs_dir=tmp_path / "runs", store_path=copy)
    head = json.loads(r.receipt.read_text(encoding="utf-8").splitlines()[0])
    assert head["native_answers"] is None and head["native_answers_error"].endswith("PermissionError: refused")
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("The native reading's"))
    assert line.endswith("cannot be counted (" + head["native_answers_error"] + ")") and "see the log" not in line
