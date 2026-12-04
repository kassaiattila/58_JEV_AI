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


def test_a_native_kind_gone_is_kept_at_the_second_place_too(db, caplog) -> None:
    root, nas = db / "local", db / "nas"
    cache = _native(db)
    first = Path(backup.backup(out_root=root, keep=1, copy_to=nas)["dir"]).name
    (cache / "n1.json").unlink()
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        m = backup.backup(out_root=root, keep=1, copy_to=nas)
    assert m["copy"]["ok"] and m["copy"]["answers_lost"] == {"native/jev": first} and first in _names(nas)
    there = [r.getMessage() for r in caplog.records if "at the second place" in r.getMessage()]
    assert there and "native/jev" in there[0] and backup.NATIVE_ANSWERS_ARCHIVE in there[0]


def test_the_backup_command_names_the_native_archive_and_folder(db, capsys) -> None:
    root = db / "local"
    cache = _native(db)
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 0
    (cache / "n1.json").unlink()
    capsys.readouterr()
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 3
    out = capsys.readouterr().out
    assert ("the saved answers of kind native/jev are gone" in out and f"({backup.NATIVE_ANSWERS_ARCHIVE})" in out
            and f"unpack it into {cache}" in out)  # 309: the folder the backup read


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


def test_a_jev_kind_gone_names_the_answers_folder_and_its_archive(db, caplog) -> None:
    root = db / "local"
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (config.CACHE_DIR / "j1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    first = Path(backup.backup(out_root=root, keep=1)["dir"]).name
    (config.CACHE_DIR / "j1.json").unlink()
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        assert backup.backup(out_root=root, keep=1)["answers_lost"] == {"jev": first}
    said = next(r.getMessage() for r in caplog.records if "kind jev are gone" in r.getMessage())
    assert str(config.CACHE_DIR) in said and backup.ANSWERS_ARCHIVE in said and "provider_cache" not in said


def _refuse_native_walk(monkeypatch) -> None:
    walk = backup._walk

    def refused(folder):
        if folder.name == "provider_cache":
            raise PermissionError("refused")
        return walk(folder)

    monkeypatch.setattr(backup, "_walk", refused)


def test_a_failed_native_archive_claims_no_loss_here_or_at_the_second_place(db, monkeypatch) -> None:
    """The kinds held are unknown when the native archive failed, so no kind is claimed gone (the answers'
    archive is fine): unpacking an old archive would be the wrong advice."""
    root, nas = db / "local", db / "nas"
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (config.CACHE_DIR / "j1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    _native(db)
    assert backup.backup(out_root=root, keep=1, copy_to=nas)["ok"]
    _refuse_native_walk(monkeypatch)
    m = backup.backup(out_root=root, keep=1, copy_to=nas)
    assert m["ok"] is False and m["answers_now"] is None and m["answers_lost"] == {}
    assert m["copy"]["answers_lost"] == {}


def _both_archives_backup(db: Path, root: Path) -> str:
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (config.CACHE_DIR / "j1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    _native(db)
    return Path(backup.backup(out_root=root, keep=1)["dir"]).name


def test_a_damaged_answers_archive_does_not_hide_the_same_backup_s_native_kinds(db) -> None:
    root = db / "local"
    first = _both_archives_backup(db, root)
    (root / first / backup.ANSWERS_ARCHIVE).write_bytes(b"not a zip")  # damaged; its native archive is fine
    (db / "native" / "provider_cache" / "n1.json").unlink()
    m = backup.backup(out_root=root, keep=1)
    assert m["answers_lost"] == {"native/jev": first} and first in _names(root)


def test_a_backup_holding_only_native_answers_with_an_unreadable_manifest_is_unsure(db) -> None:
    """309 (T-estimate-uto-305): before 305 a backup holding only the native archive was passed over; now it may be the
    only holder of a native kind, so an unreadable manifest names it as unsure, as with the other archive. 311: that it
    stays is not under test here: the pruning never removes a backup whose manifest cannot be read."""
    root, old = db / "local", "20200101-000000"
    (root / old).mkdir(parents=True)
    (root / old / backup.NATIVE_ANSWERS_ARCHIVE).write_bytes(b"invented")
    (root / old / "manifest.json").write_text("{ damaged", encoding="utf-8")
    m = backup.backup(out_root=root, keep=5)
    assert m["answers_unsure"] == [old]


def test_a_backup_whose_two_archives_cannot_be_read_is_named_once(db, monkeypatch) -> None:
    root = db / "local"
    first = _both_archives_backup(db, root)
    kinds = backup._answer_kinds

    def unreadable(archive):
        if archive.parent.name == first:
            raise PermissionError("refused")
        return kinds(archive)

    monkeypatch.setattr(backup, "_answer_kinds", unreadable)
    m = backup.backup(out_root=root, keep=1)
    assert m["answers_unsure"] == [first] and first in _names(root)
