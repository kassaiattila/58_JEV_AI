"""287 (T-backup-uto2-286): what a stopped removal or copy leaves beside the backups.

An old backup is renamed to `<stamp>.removing` before it is removed. Windows refuses to rename a folder with a file
open in it, so such a backup stays whole (the 286 tests cover that). A removal that stops half way leaves a remnant
that is no backup's name: before 287 it kept its stamp name and, with its manifest gone, counted as a good backup that
could push a real one out. A later backup sweeps it, as it sweeps a stale `.part` copy; a leftover that cannot be
removed yet is named, never counted as removed.
"""

from __future__ import annotations

import errno
import json
import os
import time
from pathlib import Path

import pytest

from jav.app import work
from jav.cli import main
from jav.core import store
from jav.runtime import backup


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _good_backup(root: Path, name: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    for part in ("burr_state.sqlite", "jav.sqlite"):
        (folder / part).write_text("invented", encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({"ok": True, "kind": "manual"}), encoding="utf-8")
    return folder


def _half_removing(monkeypatch, names: set[str]) -> None:
    """The removal of a renamed backup stops after its first files (rmtree goes in name order): its manifest is gone."""
    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        path = Path(path)
        if path.name.endswith(backup.REMOVING) and path.name[:-len(backup.REMOVING)] in names:
            for f in sorted(path.iterdir())[:3]:  # burr_state, jav.sqlite, manifest.json
                f.unlink()
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(path / "native-artifacts.zip"))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)


def test_a_removal_that_stops_half_way_leaves_no_backup_and_is_swept_later(db, monkeypatch, caplog) -> None:
    local = db / "local"
    _good_backup(local, "20200101-000000")
    (local / "20200101-000000" / "native-artifacts.zip").write_text("invented", encoding="utf-8")
    with monkeypatch.context() as scoped:  # 288 (review): never `undo()`, it takes the shared patches away (conftest)
        _half_removing(scoped, {"20200101-000000"})
        m = backup.backup(out_root=local, keep=1)
    assert m["ok"] and m["removed"] == ["20200101-000000"] and m["not_removed"] == ["20200101-000000.removing"]
    assert not (local / "20200101-000000").exists()  # no stamp-named remnant without its manifest
    remnant = local / "20200101-000000.removing"
    assert remnant.is_dir() and not (remnant / "manifest.json").exists()
    assert f"the leftover {remnant} could not be removed yet, a later backup tries again: PermissionError" in caplog.text
    assert [p.name for p in local.iterdir() if backup._STAMP.match(p.name)] == [Path(m["dir"]).name]  # one backup
    again = backup.backup(out_root=local, keep=1)
    assert again["ok"] and "20200101-000000.removing" in again["removed"] and not remnant.exists()
    assert "not_removed" not in again


def test_a_remnant_never_counts_among_the_good_backups(db) -> None:
    local = db / "local"
    _good_backup(local, "20200101-000000")
    (local / "20200101-000001.removing").mkdir()  # a remnant that has lost its manifest
    newer = _good_backup(local, "20200101-000002")
    assert backup._prune(local, keep=2) == ["20200101-000001.removing"]  # swept, and both good backups stay
    assert (local / "20200101-000000").is_dir() and newer.is_dir()


def test_after_a_failed_backup_the_leftovers_are_swept_too(db, monkeypatch) -> None:
    local = db / "local"
    local.mkdir()
    (local / "20200101-000000.removing").mkdir()
    part = local / "20200101-000001.part"
    part.mkdir()
    hour_ago = time.time() - 2 * 3600
    os.utime(part, (hour_ago, hour_ago))
    broken = {"file": backup.NATIVE_ARCHIVE, "source": "invented", "bytes": 0, "integrity": "broken"}
    monkeypatch.setattr(backup, "_archive_native", lambda saved, source_root, target: broken)
    m = backup.backup(out_root=local, keep=1)
    assert not m["ok"] and sorted(m["removed"]) == ["20200101-000000.removing", "20200101-000001.part"]


def test_a_stale_copy_that_cannot_be_removed_is_named_not_counted(db, monkeypatch, caplog) -> None:
    root = db / "nas"
    part = root / "20200101-000000.part"
    part.mkdir(parents=True)
    hour_ago = time.time() - 2 * 3600
    os.utime(part, (hour_ago, hour_ago))
    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path).name.endswith(".part"):
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)
    stuck: list[str] = []
    assert backup._prune(root, keep=14, stuck=stuck) == [] and stuck == ["20200101-000000.part"]
    assert part.is_dir() and f"the leftover {part} could not be removed yet" in caplog.text


def test_a_copy_gone_while_it_is_looked_at_is_skipped(db, monkeypatch) -> None:
    root = db / "nas"
    part = root / "20200101-000000.part"
    part.mkdir(parents=True)
    real_is_dir, real_stat = Path.is_dir, Path.stat

    def is_dir(self):
        return True if self.name == part.name else real_is_dir(self)

    def stat(self, *args, **kwargs):
        if self.name == part.name:
            raise FileNotFoundError(errno.ENOENT, "gone", str(self))  # another run removed it meanwhile
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(Path, "stat", stat)
    stuck: list[str] = []
    assert backup._leftovers(root, stuck) == [] and stuck == []  # nothing raises, nothing is said removed or stuck


def test_a_leftover_another_run_removed_meanwhile_counts_as_removed(db, monkeypatch) -> None:
    root = db / "nas"
    remnant = root / "20200101-000000.removing"
    remnant.mkdir(parents=True)
    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        real(path)  # the other run's removal
        raise FileNotFoundError(errno.ENOENT, "gone", str(path))

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)
    stuck: list[str] = []
    assert backup._leftovers(root, stuck) == ["20200101-000000.removing"] and stuck == []


def test_other_names_are_never_swept(db) -> None:
    root = db / "nas"
    for name in ("notes.removing", "20200101-000000.removing.txt", "my.part"):
        (root / name).mkdir(parents=True)
    (root / "20200101-000002.part").write_text("a file, not a copy", encoding="utf-8")  # review round 1
    hour_ago = time.time() - 2 * 3600
    os.utime(root / "20200101-000002.part", (hour_ago, hour_ago))
    (root / "20200101-000001.removing").parent.mkdir(parents=True, exist_ok=True)
    (root / "20200101-000001.removing").write_text("a file, not a remnant", encoding="utf-8")
    stuck: list[str] = []
    assert backup._leftovers(root, stuck) == [] and stuck == []  # not even tried
    assert sorted(p.name for p in root.iterdir()) == ["20200101-000000.removing.txt", "20200101-000001.removing",
                                                     "20200101-000002.part", "my.part", "notes.removing"]


def test_a_stale_copy_whose_time_cannot_be_read_is_named(db, monkeypatch, caplog) -> None:
    """Review round 1: only a copy gone meanwhile is skipped quietly."""
    root = db / "nas"
    part = root / "20200101-000000.part"
    part.mkdir(parents=True)
    real_is_dir, real_stat = Path.is_dir, Path.stat

    def is_dir(self):
        return True if self.name == part.name else real_is_dir(self)

    def stat(self, *args, **kwargs):
        if self.name == part.name:
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(Path, "stat", stat)
    stuck: list[str] = []
    assert backup._leftovers(root, stuck) == [] and stuck == ["20200101-000000.part"]
    assert f"the leftover {part} could not be looked at, a later backup tries again: PermissionError" in caplog.text


def test_a_second_location_out_of_reach_is_no_removal(db, monkeypatch) -> None:
    """Review round 1: a leftover that vanished with the folder holding it (a network location lost) is not removed."""
    root = db / "nas"
    remnant = root / "20200101-000000.removing"
    remnant.mkdir(parents=True)
    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        real(root)  # the location is gone, not the leftover
        raise OSError(errno.ENOENT, "The network path was not found", str(path))

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)
    stuck: list[str] = []
    assert backup._sweep(remnant, stuck) is False and stuck == ["20200101-000000.removing"]


def test_a_backup_that_stops_half_way_leaves_no_stamp_named_folder(db, monkeypatch) -> None:
    """Review round 1: the half-finished new backup is removed as an old one is, renamed first."""
    local = db / "local"

    def broken(saved, source_root, target):
        raise OSError(errno.ENOSPC, "No space left on device", str(target))

    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path).name.endswith(backup.REMOVING):
            next(iter(sorted(Path(path).iterdir()))).unlink()  # stops after its first file
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))
        return real(path, *args, **kwargs)

    with monkeypatch.context() as scoped:  # 288 (review): never `undo()`, it takes the shared patches away (conftest)
        scoped.setattr(backup, "_archive_native", broken)
        scoped.setattr(backup.shutil, "rmtree", rmtree)
        with pytest.raises(OSError, match="No space left"):
            backup.backup(out_root=local, keep=1)
    assert [p.name for p in local.iterdir() if backup._STAMP.match(p.name)] == []
    assert [p.name.endswith(backup.REMOVING) for p in local.iterdir() if p.is_dir()] == [True]
    assert backup.backup(out_root=local, keep=1)["ok"]  # the next one sweeps the remnant
    assert not any(p.name.endswith(backup.REMOVING) for p in local.iterdir())


def test_the_command_words_a_leftover_as_one(db, monkeypatch, capsys) -> None:
    local = db / "local"
    remnant = local / "20200101-000000.removing"
    remnant.mkdir(parents=True)
    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path) == remnant:
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)
    assert main(["backup", "--out", str(local), "--keep", "1"]) == 0
    said = capsys.readouterr().out.splitlines()
    assert (f"warning: the leftover 20200101-000000.removing in {local} could not be removed yet; a later backup tries "
            "again") in said
    assert not any("the old backup 20200101-000000.removing" in line for line in said)


def test_one_read_of_the_settings_file_answers_both_questions(tmp_path, monkeypatch) -> None:
    settings = tmp_path / "local.env"
    settings.write_bytes(b"=\xff\xfe not text\n")
    monkeypatch.setattr(backup, "local_settings_file", lambda: settings)
    path, values, exc = backup._read_settings()
    assert path == settings and values == {} and isinstance(exc, UnicodeDecodeError)
    assert backup.settings_problem() == f"{settings}: UnicodeDecodeError: {exc}"
    settings.write_text(f"{backup.EXTRA_DOCS_ENV}=C:/invented\n", encoding="utf-8")
    assert backup._read_settings() == (settings, {backup.EXTRA_DOCS_ENV: "C:/invented"}, None)
    assert backup.settings_problem() is None
    settings.unlink()
    assert backup._read_settings() == (settings, {}, None)
