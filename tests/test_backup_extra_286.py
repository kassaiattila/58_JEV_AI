"""286 (the owner's decisions of 2026-12-01): a wrong further backup folder can no longer pile up backups.

A wrongly typed `JAV_BACKUP_EXTRA_DOCS` folder used to fail every daily backup, and after a failed backup nothing was
pruned, the failed backup included: about half a gigabyte a day, at the second location too. Now such a folder is a
warning of the backup, which is done: older backups are pruned as usual, but the newest one holding a good copy of that
folder is always kept, here and at the second location. A failed backup is kept to look into, but only the newest
three of a kind. The further folders can be checked before any backup (`backup --check`, the start-up check, the
service's backup status), reading the local settings file as it is now. Invented folders; no AI call.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jav.app import work
from jav.cli import main
from jav.core import config, doc_scope, store
from jav.runtime import backup

KEY = backup.EXTRA_DOCS_ENV


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _plugin(db: Path) -> Path:
    folder = db / "plugin"
    folder.mkdir(exist_ok=True)
    (folder / "plan.md").write_text("invented plan", encoding="utf-8")
    return folder


def _gone(folder: Path) -> None:
    for f in folder.iterdir():
        f.unlink()
    folder.rmdir()


def _back_up(db: Path, folder: Path, **kw) -> dict:
    return backup.backup(out_root=db / "local", keep=1, with_docs=True, docs_root=db / "project", extra_docs=[folder], **kw)


def _names(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_dir() and backup._STAMP.match(p.name))


def _settings(tmp_path: Path, monkeypatch, text: str) -> Path:
    path = tmp_path / "local-settings.env"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(backup, "local_settings_file", lambda: path)
    return path


def test_a_left_out_folder_keeps_its_last_good_copy_while_the_rest_is_pruned(db) -> None:
    folder = _plugin(db)
    nas = db / "nas"
    good = _back_up(db, folder, copy_to=nas)
    assert good["ok"] and good["warnings"] == []
    _gone(folder)  # a wrong path in the local settings, say
    second = _back_up(db, folder, copy_to=nas)
    kept = Path(good["dir"]).name
    assert second["ok"] and second["warnings"][0]["code"] == "missing" and second["warnings"][0]["last_good"] == kept
    assert second["removed"] == [] and second["copy"]["removed"] == []  # the only good copy of the folder stays
    third = _back_up(db, folder, copy_to=nas)
    pruned = Path(second["dir"]).name
    assert third["removed"] == [pruned] and third["copy"]["removed"] == [pruned]  # it held no copy of the folder
    assert _names(db / "local") == _names(nas) == sorted([kept, Path(third["dir"]).name])
    _plugin(db)  # the folder is back: the newest good copy is the new backup itself
    fourth = _back_up(db, folder, copy_to=nas)
    assert fourth["warnings"] == [] and sorted(fourth["removed"]) == sorted([kept, Path(third["dir"]).name])
    assert _names(db / "local") == _names(nas) == [Path(fourth["dir"]).name]


def test_a_backup_in_the_same_second_never_takes_a_freed_number(db, monkeypatch) -> None:
    """A number freed by pruning, taken again, would sort the new backup before an older one, and the pruning could then
    remove the new backup as the oldest."""
    from datetime import datetime

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 1, 2, 3)

    monkeypatch.setattr(backup, "datetime", Fixed)
    local = db / "local"
    for name in ("20261202-010203", "20261202-010203-3"):  # the second's -2 was pruned
        (local / name).mkdir(parents=True)
    m = backup.backup(out_root=local, keep=14)
    assert Path(m["dir"]).name == "20261202-010203-4"
    names = ["20261202-010203-10", "20261202-010203-9", "20261202-010203", "20261202-010202"]
    assert sorted(names, key=lambda n: backup._order(Path(n))) == [
        "20261202-010202", "20261202-010203", "20261202-010203-9", "20261202-010203-10"]


def test_the_daily_backup_keeps_its_own_kinds_newest_good_copy(db) -> None:
    folder = _plugin(db)
    nas = db / "nas"
    daily = _back_up(db, folder, copy_to=nas, kind="scheduled")
    manual = _back_up(db, folder, copy_to=nas)  # newer, but another kind's: the manual pruning decides about it
    _gone(folder)
    later = _back_up(db, folder, copy_to=nas, kind="scheduled")
    kept = Path(daily["dir"]).name
    assert later["warnings"][0]["last_good"] == kept
    assert later["removed"] == [] and later["copy"]["removed"] == []  # keep=1, but the daily good copy stays
    names = sorted([kept, Path(manual["dir"]).name, Path(later["dir"]).name])
    assert _names(db / "local") == _names(nas) == names


def _failed_backup(root: Path, name: str, kind: str = "manual") -> None:
    (root / name).mkdir(parents=True)
    (root / name / "manifest.json").write_text(json.dumps({"ok": False, "kind": kind}), encoding="utf-8")


def test_only_the_newest_three_failed_backups_of_a_kind_stay(db) -> None:
    local = db / "local"
    for i in range(5):
        _failed_backup(local, f"20200101-00000{i}")
    _failed_backup(local, "20200102-000000", kind="scheduled")  # another kind's count
    m = backup.backup(out_root=local, keep=2)
    assert m["ok"] and m["removed"] == ["20200101-000000", "20200101-000001"]
    assert _names(local) == ["20200101-000002", "20200101-000003", "20200101-000004", "20200102-000000",
                             Path(m["dir"]).name]


def test_after_a_failed_backup_the_good_ones_stay_and_the_failed_ones_are_capped(db, monkeypatch) -> None:
    local = db / "local"
    good = backup.backup(out_root=local, keep=1)
    for i in range(3):
        _failed_backup(local, f"20200101-00000{i}")
    monkeypatch.setattr(backup, "_integrity", lambda conn: "*** in database main ***")
    m = backup.backup(out_root=local, keep=1, with_docs=True, docs_root=db / "project", extra_docs=[db / "gone"])
    assert not m["ok"] and m["removed"] == ["20200101-000000"]  # the new failed one is the newest of four
    assert Path(good["dir"]).is_dir() and Path(m["dir"]).is_dir()
    assert "s.sqlite: *** in database main ***" in m["error"] and "extra-docs" not in m["error"]  # a warning stays one
    assert m["warnings"][0]["code"] == "missing"


def test_the_second_location_caps_its_failed_copies_too(db, monkeypatch) -> None:
    nas = db / "nas"
    for i in range(3):
        _failed_backup(nas, f"20200101-00000{i}")
    broken = {"file": backup.NATIVE_ARCHIVE, "source": "invented", "bytes": 0, "integrity": "broken"}
    monkeypatch.setattr(backup, "_archive_native", lambda saved, source_root, target: broken)
    m = backup.backup(out_root=db / "local", keep=1, copy_to=nas)
    assert not m["ok"] and m["store_ok"] and m["copy"]["ok"] and m["copy"]["removed"] == ["20200101-000000"]


def _manifests(root: Path, made: dict) -> None:
    for name, manifest in made.items():
        (root / name).mkdir(parents=True)
        (root / name / "manifest.json").write_text("{cut" if manifest is None else json.dumps(manifest), encoding="utf-8")


def test_the_newest_good_copy_is_a_good_backup_of_the_same_kind(db) -> None:
    root = db / "local"
    folder = str(db / "plugin")
    good = {"folder": folder, "integrity": "ok"}
    _manifests(root, {
        "20200101-000000": {"ok": True, "kind": "manual", "files": [good]},
        "20200101-000001": {"ok": True, "kind": "manual", "files": [{"folder": folder, "integrity": "the folder is missing"}]},
        "20200101-000002": None,
        "20200101-000003": {"ok": True, "kind": "manual", "files": [{"folder": str(db / "other"), "integrity": "ok"}]},
        "20200101-000004": {"ok": True, "kind": "manual", "files": [good]},
        "20200101-000005": {"ok": False, "kind": "manual", "files": [good]},  # failed: the cap may remove it
        "20200101-000006": {"ok": True, "kind": "scheduled", "files": [good]},  # another kind's pruning would remove it
    })
    assert backup._last_good(root, folder, exclude="20200101-000004", kind="manual") == "20200101-000000"
    assert backup._last_good(root, folder, exclude="none", kind="manual") == "20200101-000004"
    assert backup._last_good(root, folder, exclude="none", kind="scheduled") == "20200101-000006"
    assert backup._last_good(root, str(db / "never"), exclude="none", kind="manual") is None


def test_a_285_manifest_names_the_folder_in_its_source(db) -> None:
    root = db / "local"
    folder = str(db / "plugin")
    _manifests(root, {"20200101-000000": {"ok": True, "kind": "manual", "files": [
        {"file": "extra-docs-1.zip", "source": f"{folder} (further internal documents)", "integrity": "ok"}]}})
    assert backup._last_good(root, folder, exclude="none", kind="manual") == "20200101-000000"


def test_backups_of_one_second_are_pruned_and_chosen_by_their_number(db) -> None:
    root = db / "local"
    folder = str(db / "plugin")
    entry = {"folder": folder, "integrity": "ok"}
    _manifests(root, {f"20200101-000000-{n}": {"ok": True, "kind": "manual", "files": [entry]} for n in (9, 10, 11)})
    assert backup._last_good(root, folder, exclude="none", kind="manual") == "20200101-000000-11"
    assert backup._last_good(root, folder, exclude="20200101-000000-11", kind="manual") == "20200101-000000-10"
    assert backup._prune(root, 2, "manual") == ["20200101-000000-9"]  # by name, -10 and -11 would go first
    _manifests(root, {f"20200102-000000-{n}": {"ok": False, "kind": "manual"} for n in (9, 10, 11, 12)})
    assert backup._prune_failed(root, "manual") == ["20200102-000000-9"]


def test_the_cap_never_removes_a_backup_whose_manifest_cannot_be_read(db) -> None:
    root = db / "local"
    _manifests(root, {"20200101-000000": None, **{f"20200101-00000{i}": {"ok": False, "kind": "manual"} for i in (1, 2, 3, 4)}})
    assert backup._prune_failed(root, "manual") == ["20200101-000001"]
    assert (root / "20200101-000000").is_dir()  # perhaps a good backup read at a bad moment: kept
    _manifests(root, {"20200101-000009": {"ok": True, "kind": "manual"}})
    assert backup._prune(root, 1, "manual") == []  # nor is it pruned as a good one: it is not known to be good
    assert (root / "20200101-000000").is_dir()


def test_the_check_names_each_folders_problem_before_any_backup(db, monkeypatch) -> None:
    good = _plugin(db)
    a_file = db / "a-file.md"
    a_file.write_text("invented", encoding="utf-8")
    holder = db / "holder"
    (holder / "backups").mkdir(parents=True)
    linker = db / "linker"
    (linker / "linked").mkdir(parents=True)
    (linker / "linked" / "inside.md").write_text("invented", encoding="utf-8")
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == linker / "linked" or real(self))
    checks = backup.check_extra_docs([good, db / "gone", a_file, holder, linker], held=[holder / "backups"])
    assert [(c["folder"], c["ok"], c["code"], c["files"]) for c in checks] == [
        (str(good), True, None, 1), (str(db / "gone"), False, "missing", None),
        (str(a_file), False, "not_a_folder", None), (str(holder), False, "holds_backups", None),
        (str(linker), False, "linked", None)]
    assert [c["detail"] for c in checks[:3]] == [None, "the folder is missing", "it is a file, not a folder"]


def _refused(monkeypatch, folder: Path) -> None:
    """The folder's own status cannot be read (a path into another user's profile, a refused share)."""
    real = Path.exists

    def exists(self, *args, **kwargs):
        if self == folder:
            raise PermissionError(errno.EACCES, "Access is denied", str(folder))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)


def test_a_folder_whose_status_cannot_be_read_is_only_left_out(db, monkeypatch) -> None:
    refused = db / "refused"
    _refused(monkeypatch, refused)
    m = _back_up(db, refused, copy_to=db / "nas")
    assert m["ok"] and m["copy"]["ok"] and Path(m["dir"]).is_dir()  # the backup and its copy stay
    assert m["warnings"][0]["code"] == "unreadable" and m["warnings"][0]["detail"].startswith("PermissionError")
    [c] = backup.check_extra_docs([refused], held=[])
    assert (c["ok"], c["code"]) == (False, "unreadable")


def test_the_service_and_the_start_up_check_survive_a_refused_folder(db, monkeypatch, tmp_path) -> None:
    from jav.devtools import preflight
    from jav.service import api

    refused = db / "refused"
    _settings(tmp_path, monkeypatch, f"{KEY}={refused}\n")
    _refused(monkeypatch, refused)
    c = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url="http://127.0.0.1:8930")
    r = c.get("/api/system/backup")
    assert r.status_code == 200 and r.json()["extra_docs"][0]["code"] == "unreadable"
    ok, said = preflight.backup_folders_status()
    assert ok and said.startswith("1 of 1 further folder(s) would be left out")


def test_a_full_disk_while_archiving_fails_the_backup_not_only_the_folder(db, monkeypatch) -> None:
    folder = _plugin(db)
    real = backup._zip

    def full(members, target, source):
        if target.name.startswith("extra-docs-"):
            raise OSError(f"{folder / 'plan.md'}: no space") from OSError(errno.ENOSPC, "No space left on device")
        return real(members, target, source)

    monkeypatch.setattr(backup, "_zip", full)
    m = _back_up(db, folder)
    assert not m["ok"] and m["warnings"] == [] and "extra-docs-1.zip: OSError" in m["error"]


def test_an_error_on_the_backups_own_place_fails_the_backup(db, monkeypatch) -> None:
    folder = _plugin(db)
    real = backup._zip

    def refused(members, target, source):
        if target.name.startswith("extra-docs-"):
            raise PermissionError(errno.EACCES, "Access is denied", str(target))
        return real(members, target, source)

    monkeypatch.setattr(backup, "_zip", refused)
    m = _back_up(db, folder)
    assert not m["ok"] and m["warnings"] == [] and "extra-docs-1.zip: PermissionError" in m["error"]


def test_a_further_archive_that_fails_its_own_check_fails_the_backup(db, monkeypatch) -> None:
    folder = _plugin(db)
    real = backup._zip_integrity
    monkeypatch.setattr(backup, "_zip_integrity", lambda path: "bad member: plan.md" if path.name == "extra-docs-1.zip" else real(path))
    m = _back_up(db, folder)
    assert not m["ok"] and m["warnings"] == [] and "extra-docs-1.zip: bad member: plan.md" in m["error"]
    entry = next(f for f in m["files"] if f["file"] == "extra-docs-1.zip")
    assert entry["folder"] == str(folder) and "part" not in entry  # a fault of the backup's place, not of the folder


def _unresolvable(monkeypatch, place: Path) -> None:
    real = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == place:
            raise OSError(121, "The semaphore timeout period has expired", str(place))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)


def test_a_backup_place_that_does_not_answer_is_not_blamed_on_the_folder(db, monkeypatch) -> None:
    folder = _plugin(db)
    nas = db / "nas"
    _unresolvable(monkeypatch, nas)
    [c] = backup.check_extra_docs([folder], held=[nas])
    assert c["ok"] and c["files"] == 1
    [c] = backup.check_extra_docs([db], held=[nas])  # compared as written: still under the folder
    assert c["code"] == "holds_backups"


def test_a_read_error_whose_path_cannot_be_resolved_only_leaves_the_folder_out(db, monkeypatch) -> None:
    folder = _plugin(db)
    lost = folder / "plan.md"
    real = backup._zip

    def dropped(members, target, source):
        if target.name.startswith("extra-docs-"):
            raise OSError(64, "The specified network name is no longer available", str(lost))
        return real(members, target, source)

    monkeypatch.setattr(backup, "_zip", dropped)
    _unresolvable(monkeypatch, lost)
    m = _back_up(db, folder)
    assert m["ok"] and Path(m["dir"]).is_dir() and m["warnings"][0]["code"] == "unreadable"


def test_back_up_now_takes_the_settings_as_they_are_now(db, monkeypatch, tmp_path) -> None:
    from jav.service import api

    folder = _plugin(db)
    monkeypatch.setenv(KEY, str(db / "gone"))  # what the service read at its start
    monkeypatch.setenv(backup.COPY_TO_ENV, str(db / "old-nas"))
    _settings(tmp_path, monkeypatch, f"{KEY}={folder}\n{backup.COPY_TO_ENV}={db / 'nas'}\n")
    seen = {}
    monkeypatch.setattr(backup, "backup", lambda **kw: seen.update(kw) or {"ok": True, "copy": None, "files": [], "dir": "x"})
    c = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url="http://127.0.0.1:8930")
    assert c.post("/api/system/backup", headers={"X-Actor": "invented.person"}, json={}).status_code == 200
    assert (seen["extra_docs"], seen["copy_to"], seen["kind"]) == ([folder], db / "nas", "manual")


def test_a_settings_file_that_cannot_be_read_now_leaves_the_processs_own_value(db, monkeypatch, tmp_path, caplog) -> None:
    """T-backup-uto-286: a settings file edited into one that cannot be read (a byte that is not UTF-8) breaks neither
    the backup card's status nor "back up now": this process's own value is used, with a warning in the log."""
    from jav.service import api

    folder = _plugin(db)
    monkeypatch.setenv(KEY, str(folder))  # what the service read at its start
    broken = tmp_path / "local-settings.env"
    broken.write_bytes(KEY.encode("ascii") + b"=\xff\xfe not text\n")
    monkeypatch.setattr(backup, "local_settings_file", lambda: broken)
    assert backup.configured_extra_docs(fresh=True) == [folder]
    assert f"the local settings file {broken} could not be read (UnicodeDecodeError" in caplog.text
    c = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url="http://127.0.0.1:8930")
    r = c.get("/api/system/backup")
    assert r.status_code == 200 and r.json()["extra_docs"][0]["folder"] == str(folder)
    assert r.json()["settings_error"].startswith(f"{broken}: UnicodeDecodeError")  # the next daily backup could not start
    seen = {}
    monkeypatch.setattr(backup, "backup", lambda **kw: seen.update(kw) or {"ok": True, "copy": None, "files": [], "dir": "x"})
    assert c.post("/api/system/backup", headers={"X-Actor": "invented.person"}, json={}).status_code == 200
    assert seen["extra_docs"] == [folder]


def test_a_settings_file_refused_by_its_permissions_leaves_the_processs_own_value(db, monkeypatch, tmp_path, caplog) -> None:
    import dotenv

    from jav.service import api

    folder = _plugin(db)
    monkeypatch.setenv(KEY, str(folder))
    settings = _settings(tmp_path, monkeypatch, f"{KEY}={db / 'gone'}\n")

    def refused(path, *args, **kwargs):
        raise PermissionError(errno.EACCES, "Access is denied", str(path))

    monkeypatch.setattr(dotenv, "dotenv_values", refused)
    assert backup.configured_extra_docs(fresh=True) == [folder]
    assert f"the local settings file {settings} could not be read (PermissionError" in caplog.text
    c = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url="http://127.0.0.1:8930")
    body = c.get("/api/system/backup").json()
    assert body["extra_docs"][0]["folder"] == str(folder) and body["settings_error"].startswith(f"{settings}: PermissionError")


def _refuse_renaming(monkeypatch, which) -> None:
    """287: an old backup is renamed before it is removed; Windows refuses that while a file in it is open."""
    real = Path.rename

    def rename(self, target):
        if str(target).endswith(backup.REMOVING) and which(self.name):
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def test_an_old_backup_that_cannot_be_removed_stays_and_fails_nothing(db, monkeypatch, caplog, capsys) -> None:
    """T-backup-uto-286: a file open in an old backup keeps it; the new backup and its copy are still done, and the
    manifest, the copy's result and the command say what stayed."""
    nas = db / "nas"
    first = backup.backup(out_root=db / "local", keep=1, copy_to=nas)
    stuck = Path(first["dir"]).name
    _refuse_renaming(monkeypatch, lambda name: name == stuck)  # 287: Windows refuses it while a file in it is open
    m = backup.backup(out_root=db / "local", keep=1, copy_to=nas)
    assert m["ok"] and m["copy"]["ok"] and m["removed"] == [] and m["copy"]["removed"] == []
    assert m["not_removed"] == [stuck] and m["copy"]["not_removed"] == [stuck]
    assert stuck in _names(db / "local") and stuck in _names(nas)
    assert f"the old backup {db / 'local' / stuck} could not be removed, it stays: PermissionError" in caplog.text
    assert main(["backup", "--out", str(db / "local"), "--keep", "1", "--copy-to", str(nas)]) == 0
    said = capsys.readouterr().out.splitlines()
    for place in (db / "local", nas):
        assert f"warning: the old backup {stuck} in {place} could not be removed (a file open in it?); it stays" in said
    assert "not_removed" not in backup.backup(out_root=db / "other", keep=1)  # nothing stuck: nothing said
    _failed_backup(db / "local", "20200101-000000")
    for i in range(1, 4):
        _failed_backup(db / "local", f"20200101-00000{i}")
    _refuse_renaming(monkeypatch, lambda name: True)
    assert backup._prune_failed(db / "local", "manual") == []  # the oldest failed one stays, nothing raises
    assert "20200101-000000" in _names(db / "local")


def test_failed_backups_the_cap_cannot_remove_are_said_too(db, monkeypatch) -> None:
    """After a good backup, after a failed one and at the second location, the cap on failed backups names the ones it
    could not remove."""
    local, nas = db / "local", db / "nas"
    for root in (local, nas):
        for i in range(4):
            _failed_backup(root, f"20200101-00000{i}")
    _refuse_renaming(monkeypatch, lambda name: name.startswith("20200101-"))
    good = backup.backup(out_root=local, keep=5, copy_to=nas)
    assert good["ok"] and good["not_removed"] == ["20200101-000000"] and good["copy"]["not_removed"] == ["20200101-000000"]
    broken = {"file": backup.NATIVE_ARCHIVE, "source": "invented", "bytes": 0, "integrity": "broken"}
    monkeypatch.setattr(backup, "_archive_native", lambda saved, source_root, target: broken)
    failed = backup.backup(out_root=local, keep=5, copy_to=nas)
    assert not failed["ok"] and failed["store_ok"] and failed["copy"]["ok"]  # the copy prunes no good backup
    assert failed["not_removed"] == failed["copy"]["not_removed"] == ["20200101-000000", "20200101-000001"]


def test_a_manifest_whose_status_is_refused_or_is_not_an_object_is_not_known(db, monkeypatch) -> None:
    root = db / "local"
    _manifests(root, {"20200101-000000": {"ok": False, "kind": "manual"}, "20200101-000001": {"ok": True, "kind": "manual"}})
    (root / "20200101-000002").mkdir()
    (root / "20200101-000002" / "manifest.json").write_text("[1, 2]", encoding="utf-8")
    real = Path.is_file

    def is_file(self, *args, **kwargs):
        if self == root / "20200101-000000" / "manifest.json":
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    for name in ("20200101-000000", "20200101-000002"):
        assert backup._manifest(root / name) is None
        assert not backup._known_failed(root / name) and backup._failed(root / name)
    assert backup._manifest(db / "never") == {}  # no manifest at all: an old backup, nothing said
    for i in range(3, 7):
        _manifests(root, {f"20200101-00000{i}": {"ok": False, "kind": "manual"}})
    assert backup._prune_failed(root, "manual") == ["20200101-000003"]  # neither the refused nor the list one
    assert backup._prune(root, 1, "manual") == []  # nor are they pruned as good backups


def test_without_the_internal_documents_the_daily_backup_takes_no_further_folder(db, monkeypatch, capsys, tmp_path) -> None:
    from jav.devtools import preflight

    _settings(tmp_path, monkeypatch, f"{KEY}={db / 'gone'}\n")
    assert backup.further_folders_taken() and backup.check_extra_docs()[0]["code"] == "missing"
    real = backup.cfg.load
    monkeypatch.setattr(backup.cfg, "load", lambda name: {"backup": {"with_docs": False}} if name == "service" else real(name))
    assert not backup.further_folders_taken() and backup.check_extra_docs() == []
    assert backup.check_extra_docs([db / "gone"], held=[])[0]["code"] == "missing"  # named folders are still checked
    assert main(["backup", "--check"]) == 1  # a manual backup --with-docs would still leave it out
    said = capsys.readouterr().out.splitlines()
    assert said[0].startswith("the daily backup takes no further folder") and said[0].endswith("only a manual backup --with-docs takes them")
    assert said[1] == f"FAIL {db / 'gone'}: the folder is missing (missing)"
    _settings(tmp_path, monkeypatch, "OTHER=1\n")  # none set: the note, then that none is set
    assert main(["backup", "--check"]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [f"no further document folder is set ({KEY})"]
    assert preflight.backup_folders_status() == (True, "the daily backup takes no further folder (backup.with_docs is off)")


def test_a_folder_that_cannot_be_listed_is_unreadable(db, monkeypatch) -> None:
    folder = _plugin(db)

    def walk(top, onerror=None):
        onerror(PermissionError(13, "Access is denied", str(top)))
        return iter(())

    monkeypatch.setattr(backup.os, "walk", walk)
    [c] = backup.check_extra_docs([folder], held=[])
    assert (c["ok"], c["code"], c["files"]) == (False, "unreadable", None) and c["detail"].startswith("PermissionError")


def test_the_check_reads_the_local_settings_file_as_it_is_now(db, monkeypatch, tmp_path) -> None:
    started = db / "what-the-service-read-at-its-start"
    monkeypatch.setenv(KEY, str(started))  # loaded from the file at the service's start, so not the real environment's
    assert backup.configured_extra_docs(fresh=True) == []  # no settings file now: the next backup takes none
    settings = _settings(tmp_path, monkeypatch, f"{KEY}='{db / 'a'}{os.pathsep}{db / 'b'}'\nOTHER=1\n")
    assert backup.configured_extra_docs(fresh=True) == [db / "a", db / "b"]
    assert backup.configured_extra_docs() == [started]  # the backup itself reads its process's value, as before
    settings.write_text("OTHER=1\n", encoding="utf-8")
    assert backup.configured_extra_docs(fresh=True) == []  # the line removed: never the value read at the start
    monkeypatch.setattr(config, "REAL_ENV_KEYS", config.REAL_ENV_KEYS | {KEY})
    settings.write_text(f"{KEY}={db / 'a'}\n", encoding="utf-8")
    assert backup.configured_extra_docs(fresh=True) == [started]  # the real environment wins, as at a process's start
    monkeypatch.setenv(KEY, f'"{db / "a"}"{os.pathsep} "{db / "b"}" ')
    assert backup.configured_extra_docs() == [db / "a", db / "b"]  # each folder read without its quotes
    monkeypatch.setenv(KEY, f"'{db / 'a'}'{os.pathsep}'{db / 'b'}'")
    assert backup.configured_extra_docs() == [db / "a", db / "b"]  # single quotes too


PROBE = """import json, os
from jav.core import config
print(json.dumps({"loaded": os.environ.get("JAV_BACKUP_EXTRA_DOCS"),
                  "file_is_real": "JAV_BACKUP_EXTRA_DOCS" in config.REAL_ENV_KEYS,
                  "real_is_real": "JAV_REAL_NAME_286" in config.REAL_ENV_KEYS}))
"""


def test_a_name_the_settings_file_loads_is_not_counted_as_the_real_environments(tmp_path) -> None:
    """The snapshot of the real environment is taken before the settings file is loaded, in a process of its own."""
    settings = tmp_path / "invented.env"
    settings.write_text(f"{KEY}={tmp_path / 'invented'}\n", encoding="utf-8")
    start = tmp_path / "start.json"
    start.write_text(json.dumps({"env": str(settings)}), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in (KEY, config.START_ENV)}
    env.update({config.START_ENV: str(start), "JAV_REAL_NAME_286": "set", "PYTHONPATH": str(config.PROJECT_ROOT)})
    done = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, env=env,
                          cwd=str(config.PROJECT_ROOT), timeout=300)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen == {"loaded": str(tmp_path / "invented"), "file_is_real": False, "real_is_real": True}


def test_the_settings_file_read_is_the_one_the_processes_load(monkeypatch) -> None:
    monkeypatch.undo()  # the tests' stand-in for the file (tests/conftest.py) taken away; the file itself is not read
    assert backup.local_settings_file() == config.ENV_FILE


def test_the_check_takes_the_backups_places_as_they_are_set(db, monkeypatch, tmp_path) -> None:
    holder = db / "holder"
    away = db / "away"
    for folder in (holder, away):
        folder.mkdir()
    monkeypatch.setattr(backup, "default_root", lambda: holder / "backups")
    _settings(tmp_path, monkeypatch, f"{backup.COPY_TO_ENV}={away / 'nas'}\n")
    checks = backup.check_extra_docs([holder, away, _plugin(db)])
    assert [c["code"] for c in checks] == ["holds_backups", "holds_backups", None]
    assert str(away / "nas") in checks[1]["detail"]


def test_the_check_command_says_what_the_backup_would_leave_out(db, monkeypatch, capsys, tmp_path) -> None:
    assert main(["backup", "--check"]) == 0
    assert capsys.readouterr().out == f"no further document folder is set ({KEY})\n"
    good = _plugin(db)
    settings = _settings(tmp_path, monkeypatch, f"{KEY}={good}{os.pathsep}{db / 'gone'}\n")
    assert main(["backup", "--check"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"OK   {good}: 1 file(s)", f"FAIL {db / 'gone'}: the folder is missing (missing)", backup.EXTRA_DOCS_FIX]
    settings.write_text(f"{KEY}={good}\n", encoding="utf-8")
    assert main(["backup", "--check"]) == 0
    assert capsys.readouterr().out.splitlines() == [f"OK   {good}: 1 file(s)"]


def test_the_command_names_the_backup_that_keeps_the_folders_newest_good_copy(db, monkeypatch, capsys) -> None:
    monkeypatch.setattr(doc_scope, "internal_doc_files", lambda root: [])
    folder = _plugin(db)
    monkeypatch.setenv(KEY, str(folder))
    assert main(["backup", "--out", str(db / "local"), "--with-docs", "--keep", "1"]) == 0
    [first] = _names(db / "local")
    _gone(folder)
    assert main(["backup", "--out", str(db / "local"), "--with-docs", "--keep", "1"]) == 3
    assert f"warning: {folder} was left out: the folder is missing; its newest good copy stays in {first}" in capsys.readouterr().out


def test_a_failed_copy_or_backup_outranks_a_warning_in_the_exit_code(db, monkeypatch, capsys) -> None:
    monkeypatch.setattr(doc_scope, "internal_doc_files", lambda root: [])  # this checkout's own documents stay out
    monkeypatch.setenv(KEY, str(db / "gone"))
    blocked = db / "not-a-folder"
    blocked.write_text("a file where the second location should be", encoding="utf-8")
    assert main(["backup", "--out", str(db / "local"), "--with-docs", "--copy-to", str(blocked)]) == 2
    lines = capsys.readouterr().out.splitlines()
    assert (f"warning: {db / 'gone'} was left out: the folder is missing; no earlier good manual backup that"
            " could be read holds a copy of it" in lines)  # 312: looked for among the manual backups, none found, and the line says so
    monkeypatch.setattr(backup, "_integrity", lambda conn: "*** in database main ***")
    assert main(["backup", "--out", str(db / "local"), "--with-docs"]) == 1


def test_the_service_shows_the_check_beside_the_backup_status(db, monkeypatch, tmp_path) -> None:
    from jav.service import api

    _settings(tmp_path, monkeypatch, f"{KEY}={db / 'gone'}\n")
    c = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url="http://127.0.0.1:8930")
    body = c.get("/api/system/backup").json()
    assert body["extra_docs"] == [
        {"folder": str(db / "gone"), "ok": False, "code": "missing", "detail": "the folder is missing", "files": None}]
    assert body["settings_error"] is None


def test_the_start_up_check_names_a_folder_the_backup_would_leave_out(db, monkeypatch, tmp_path) -> None:
    from jav.devtools import preflight

    assert preflight.backup_folders_status() == (True, "no further folder is set")
    good = _plugin(db)
    settings = _settings(tmp_path, monkeypatch, f"{KEY}={good}{os.pathsep}{db / 'gone'}\n")
    ok, said = preflight.backup_folders_status()
    assert ok and said == (f"1 of 2 further folder(s) would be left out ({db / 'gone'}: the folder is missing); "
                           f"{backup.EXTRA_DOCS_FIX}")
    settings.write_text(f"{KEY}={good}\n", encoding="utf-8")
    assert preflight.backup_folders_status() == (True, "1 further folder(s), each can be backed up")
