"""292: the backup counts the saved answers by kind, and a kind an earlier backup still holds but the new one lacks
(the answer folder, or a part of it, emptied) is told and its newest holder kept from pruning, here and at the second
place, by every backup until the kind is back. Since 290 the kept GPT answers share the folder with JEV's, so a JEV
part gone would not show in the folder's total.

Invented answers only.
"""

from __future__ import annotations

import json
import logging
import shutil
import zipfile
from pathlib import Path

import pytest

from jav.app import work
from jav.cli import main
from jav.core import config, store
from jav.runtime import backup


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _answers(folder: Path, *, jev: bool = True, decisions: bool = True, gpt: bool = True) -> None:
    (folder / "too_large").mkdir(parents=True, exist_ok=True)
    (folder / "_model_versions.json").write_text("{}", encoding="utf-8")
    (folder / "too_large" / "t1.json").write_text("{}", encoding="utf-8")
    if jev:
        for n in (1, 2):
            (folder / f"j{n}.json").write_text('{"answer": "invented"}', encoding="utf-8")
    if decisions:
        (folder / "decisions").mkdir(exist_ok=True)
        (folder / "decisions" / "d1.json").write_text('{"answer": "invented"}', encoding="utf-8")
        (folder / "decisions" / "_model_versions.json").write_text("{}", encoding="utf-8")
    if gpt:
        (folder / "answers" / "openai").mkdir(parents=True, exist_ok=True)
        (folder / "answers" / "openai" / "g1.json").write_text('{"answer": "invented"}', encoding="utf-8")


def _drop_jev(folder: Path) -> None:
    for p in folder.glob("j*.json"):
        p.unlink()


def _names(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_dir() and backup._STAMP.match(p.name))


@pytest.mark.parametrize(("name", "kind"), [
    ("j1.json", "jev"), ("decisions/d1.json", "decisions"), ("answers/openai/g1.json", "answers/openai"),
    ("_model_versions.json", None), ("decisions/_model_versions.json", None), ("too_large/t1.json", None),
    ("decisions/too_large/t2.json", None), ("notes.txt", None)])
def test_each_archived_name_is_an_answer_of_its_kind_or_a_record_of_the_folder(name, kind) -> None:
    assert backup.answer_kind(name) == kind


def test_the_archive_s_answers_are_counted_by_kind(db) -> None:
    _answers(config.CACHE_DIR)
    m = backup.backup(out_root=db / "local", keep=3)
    (entry,) = [f for f in m["files"] if f["file"] == backup.ANSWERS_ARCHIVE]
    assert entry["answers"] == {"jev": 2, "decisions": 1, "answers/openai": 1}
    assert m["answers_now"] == entry["answers"] and m["answers_lost"] == {}


def test_a_kind_gone_is_told_and_its_newest_holder_kept_until_it_is_back(db, caplog) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=root, keep=1)["dir"]).name
    _drop_jev(config.CACHE_DIR)  # the JEV part empties; the folder's other answers stay
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        second = backup.backup(out_root=root, keep=1)
    assert second["ok"] and second["answers_lost"] == {"jev": first}
    assert any("kind jev are gone" in r.getMessage() and first in r.getMessage() for r in caplog.records)
    assert first in _names(root)  # kept from pruning although keep is 1
    third = backup.backup(out_root=root, keep=1)  # still gone: still told, still kept
    assert third["answers_lost"] == {"jev": first} and first in _names(root)
    assert Path(second["dir"]).name not in _names(root)  # a backup that does not hold them is pruned as before
    _answers(config.CACHE_DIR)  # unpacked again
    fourth = backup.backup(out_root=root, keep=1)
    assert fourth["answers_lost"] == {} and _names(root) == [Path(fourth["dir"]).name]


def test_a_folder_emptied_whole_loses_every_kind(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=root, keep=1)["dir"]).name
    shutil.rmtree(config.CACHE_DIR)
    config.CACHE_DIR.mkdir()
    m = backup.backup(out_root=root, keep=1)
    assert m["answers_now"] == {} and m["answers_lost"] == {"jev": first, "decisions": first, "answers/openai": first}
    assert backup.ANSWERS_ARCHIVE not in [f["file"] for f in m["files"]]


def test_a_backup_made_before_292_counts_by_its_archive(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR, decisions=False, gpt=False)
    old = Path(backup.backup(out_root=root, keep=1)["dir"])
    manifest = json.loads((old / "manifest.json").read_text(encoding="utf-8"))
    for f in manifest["files"]:
        f.pop("answers", None)  # a manifest written before 292 has no count by kind
    manifest.pop("answers_now")
    manifest.pop("answers_lost")
    (old / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _drop_jev(config.CACHE_DIR)
    assert backup.backup(out_root=root, keep=1)["answers_lost"] == {"jev": old.name}


def test_an_archive_that_cannot_be_read_is_passed_over_for_an_older_holder(db, caplog) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    older = Path(backup.backup(out_root=root, keep=5)["dir"]).name
    newer = Path(backup.backup(out_root=root, keep=5)["dir"])
    (newer / backup.ANSWERS_ARCHIVE).write_bytes(b"not a zip archive")  # damaged after its own check
    _drop_jev(config.CACHE_DIR)
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        m = backup.backup(out_root=root, keep=5)
    assert m["answers_lost"] == {"jev": older}
    assert any("is damaged" in r.getMessage() and newer.name in r.getMessage() for r in caplog.records)


def test_the_second_place_keeps_its_own_newest_holder(db, caplog) -> None:
    second = db / "nas"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=db / "local", keep=1, copy_to=second)["dir"]).name
    _drop_jev(config.CACHE_DIR)
    (db / "fresh-local" / first).mkdir(parents=True)  # a new backup of the same second takes another name there
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        m = backup.backup(out_root=db / "fresh-local", keep=1, copy_to=second)  # no earlier backup here: only there
    assert m["answers_lost"] == {} and m["copy"]["ok"] and m["copy"]["answers_lost"] == {"jev": first}
    assert first in _names(second)
    assert any("kind jev are gone" in r.getMessage() and "at the second place" in r.getMessage()
               and first in r.getMessage() for r in caplog.records)
    with zipfile.ZipFile(second / first / backup.ANSWERS_ARCHIVE) as z:
        assert "j1.json" in z.namelist()


def test_an_archive_that_failed_claims_no_loss(db, monkeypatch) -> None:
    root, second = db / "local", db / "nas"
    _answers(config.CACHE_DIR)
    backup.backup(out_root=root, keep=5, copy_to=second)
    monkeypatch.setattr(backup, "_archive_answers", lambda folder, target: {
        "file": target.name, "source": str(folder), "bytes": 0, "entries": 0, "integrity": "OSError: invented"})
    m = backup.backup(out_root=root, keep=5, copy_to=second)
    assert not m["ok"] and m["answers_now"] is None and m["answers_lost"] == {}
    # 293: the store copy still goes to the second place, and claims no loss there either
    assert m["copy"]["ok"] and m["copy"]["answers_lost"] == {} and m["copy"]["answers_unsure"] == []


def test_the_command_says_a_kind_gone_and_ends_with_a_warning(db, capsys) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 0
    first = _names(root)[0]
    _drop_jev(config.CACHE_DIR)
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 3
    out = capsys.readouterr().out
    assert (f"warning: the saved answers of kind jev are gone; the backup {first} here still holds them "
            f"({backup.ANSWERS_ARCHIVE}) and is kept from pruning: unpack it into {config.CACHE_DIR}") in out


def test_the_newest_good_holder_is_named_not_an_older_or_a_failed_one(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    backup.backup(out_root=root, keep=5)
    newest_good = Path(backup.backup(out_root=root, keep=5)["dir"]).name
    failed = Path(backup.backup(out_root=root, keep=5)["dir"])
    manifest = json.loads((failed / "manifest.json").read_text(encoding="utf-8"))
    (failed / "manifest.json").write_text(json.dumps({**manifest, "ok": False}), encoding="utf-8")  # failed its check
    _drop_jev(config.CACHE_DIR)
    assert backup.backup(out_root=root, keep=5)["answers_lost"] == {"jev": newest_good}


def test_a_folder_emptied_whole_keeps_the_holder_at_the_second_place_too(db) -> None:
    second = db / "nas"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=db / "local", keep=1, copy_to=second)["dir"]).name
    shutil.rmtree(config.CACHE_DIR)
    config.CACHE_DIR.mkdir()
    m = backup.backup(out_root=db / "local", keep=1, copy_to=second)
    assert m["copy"]["answers_lost"] == {"jev": first, "decisions": first, "answers/openai": first}
    assert first in _names(second) and first in _names(db / "local")


def test_the_command_says_a_kind_gone_at_the_second_place_alone(db, capsys) -> None:
    second = db / "nas"
    _answers(config.CACHE_DIR)
    assert main(["backup", "--out", str(db / "local"), "--keep", "1", "--copy-to", str(second)]) == 0
    first = _names(second)[0]
    _drop_jev(config.CACHE_DIR)
    (db / "fresh-local" / first).mkdir(parents=True)  # a new backup of the same second takes another name there
    assert main(["backup", "--out", str(db / "fresh-local"), "--keep", "1", "--copy-to", str(second)]) == 3
    out = capsys.readouterr().out
    assert (f"warning: the saved answers of kind jev are gone; the backup {first} at the second place still holds "
            f"them ({backup.ANSWERS_ARCHIVE}) and is kept from pruning: unpack it into {config.CACHE_DIR}") in out
    assert " here still holds" not in out  # the fresh local place has no earlier backup


def test_an_archive_that_cannot_be_read_now_is_kept_from_that_run_s_pruning(db, monkeypatch, caplog, capsys) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    only = Path(backup.backup(out_root=root, keep=1)["dir"]).name
    _drop_jev(config.CACHE_DIR)
    read = backup._answer_kinds

    def refused(archive: Path):
        if archive.parent.name == only:
            raise PermissionError("invented: the share refused the read")
        return read(archive)

    monkeypatch.setattr(backup, "_answer_kinds", refused)
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        m = backup.backup(out_root=root, keep=1)
    assert m["answers_lost"] == {} and m["answers_unsure"] == [only] and only in _names(root)  # the only holder stays
    assert any("cannot be read now" in r.getMessage() and only in r.getMessage() for r in caplog.records)
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 3  # 293: a warning
    assert f"warning: the saved answers of the backup {only} here could not be read now" in capsys.readouterr().out
    monkeypatch.setattr(backup, "_answer_kinds", read)
    assert backup.backup(out_root=root, keep=1)["answers_lost"] == {"jev": only}  # read again: the loss is told


def test_the_second_place_keeps_a_backup_it_cannot_read_now(db, monkeypatch) -> None:
    second = db / "nas"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=db / "local", keep=1, copy_to=second)["dir"]).name
    _drop_jev(config.CACHE_DIR)
    read = backup._answer_kinds

    def refused_there(archive: Path):
        if second in archive.parents:
            raise PermissionError("invented: the share refused the read")
        return read(archive)

    monkeypatch.setattr(backup, "_answer_kinds", refused_there)
    (db / "fresh-local" / first).mkdir(parents=True)  # a new backup of the same second takes another name there
    m = backup.backup(out_root=db / "fresh-local", keep=1, copy_to=second)
    assert m["copy"]["ok"] and m["copy"]["answers_lost"] == {} and m["copy"]["answers_unsure"] == [first]
    assert first in _names(second)  # it may be the only holder: kept from that run's pruning


def test_a_daily_backup_names_and_keeps_a_manual_holder(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    manual = Path(backup.backup(out_root=root, keep=1, kind="manual")["dir"]).name
    _drop_jev(config.CACHE_DIR)
    m = backup.backup(out_root=root, keep=1, kind="scheduled")
    assert m["answers_lost"] == {"jev": manual}  # a holder of any kind
    backup.backup(out_root=root, keep=1, kind="manual")  # the manual kind's own pruning keeps it too
    assert manual in _names(root)


def test_a_holder_whose_manifest_cannot_be_read_is_named(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    only = Path(backup.backup(out_root=root, keep=1)["dir"])
    (only / "manifest.json").write_text("{damaged", encoding="utf-8")
    _drop_jev(config.CACHE_DIR)
    m = backup.backup(out_root=root, keep=1)
    assert m["answers_lost"] == {} and m["answers_unsure"] == [only.name] and only.name in _names(root)


def test_the_command_says_a_backup_unreadable_now_at_the_second_place(db, monkeypatch, capsys) -> None:
    second = db / "nas"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=db / "local", keep=1, copy_to=second)["dir"]).name
    _drop_jev(config.CACHE_DIR)
    read = backup._answer_kinds

    def refused_there(archive: Path):
        if second in archive.parents:
            raise PermissionError("invented: the share refused the read")
        return read(archive)

    monkeypatch.setattr(backup, "_answer_kinds", refused_there)
    (db / "fresh-local" / first).mkdir(parents=True)  # a new backup of the same second takes another name there
    assert main(["backup", "--out", str(db / "fresh-local"), "--keep", "1", "--copy-to", str(second)]) == 3
    assert (f"warning: the saved answers of the backup {first} at the second place could not be read now; it is kept "
            "from pruning while it cannot be read") in capsys.readouterr().out


@pytest.mark.parametrize("where", ["here", "at the second place"])
def test_a_refused_look_at_an_older_archive_never_fails_the_backup(where, db, monkeypatch, caplog) -> None:
    second = db / "nas"
    _answers(config.CACHE_DIR)
    first = Path(backup.backup(out_root=db / "local", keep=1, copy_to=second)["dir"]).name
    refused_in = (db / "local") if where == "here" else second
    is_file = Path.is_file

    def refused(self):
        if self.name == backup.ANSWERS_ARCHIVE and self.parent.name == first and refused_in in self.parents:
            raise PermissionError("invented: the stat was refused")
        return is_file(self)

    monkeypatch.setattr(Path, "is_file", refused)
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        m = backup.backup(out_root=db / "local", keep=1, copy_to=second)
    place = m if where == "here" else m["copy"]
    assert m["ok"] and m["copy"]["ok"] and place["answers_unsure"] == [first]
    assert first in _names(refused_in)  # kept from that run's pruning
    assert any("cannot be told now" in r.getMessage() and first in r.getMessage() for r in caplog.records)
