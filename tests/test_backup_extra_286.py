"""286 (the owner's decisions of 2026-12-01): a wrong further backup folder can no longer pile up backups.

A wrongly typed `JAV_BACKUP_EXTRA_DOCS` folder used to fail every daily backup, and after a failed backup nothing was
pruned, the failed backup included: about half a gigabyte a day, at the second location too. Now such a folder is a
warning of the backup, which is done: older backups are pruned as usual, but the newest one holding a good copy of that
folder is always kept, here and at the second location. A failed backup is kept to look into, but only the newest
three of a kind. The further folders can be checked before any backup (`backup --check`, the start-up check, the
service's backup status), reading the local settings file as it is now. Invented folders; no AI call.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jav.app import work
from jav.cli import main
from jav.core import doc_scope, store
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


def test_the_newest_good_copy_is_found_past_unreadable_and_failed_entries(db) -> None:
    root = db / "local"
    folder = str(db / "plugin")
    for name, manifest in (("20200101-000000", {"files": [{"folder": folder, "integrity": "ok"}]}),
                           ("20200101-000001", {"files": [{"folder": folder, "integrity": "the folder is missing"}]}),
                           ("20200101-000002", None),
                           ("20200101-000003", {"files": [{"folder": str(db / "other"), "integrity": "ok"}]}),
                           ("20200101-000004", {"files": [{"folder": folder, "integrity": "ok"}]})):
        (root / name).mkdir(parents=True)
        (root / name / "manifest.json").write_text("{cut" if manifest is None else json.dumps(manifest), encoding="utf-8")
    assert backup._last_good(root, folder, exclude="20200101-000004") == "20200101-000000"
    assert backup._last_good(root, folder, exclude="none") == "20200101-000004"
    assert backup._last_good(root, str(db / "never"), exclude="none") is None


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
    monkeypatch.setenv(KEY, str(started))
    assert backup.configured_extra_docs(fresh=True) == [started]  # no settings file: the process's own value
    settings = _settings(tmp_path, monkeypatch, f"{KEY}='{db / 'a'}{os.pathsep}{db / 'b'}'\nOTHER=1\n")
    assert backup.configured_extra_docs(fresh=True) == [db / "a", db / "b"]
    assert backup.configured_extra_docs() == [started]  # the backup itself reads its process's value, as before
    settings.write_text("OTHER=1\n", encoding="utf-8")
    assert backup.configured_extra_docs(fresh=True) == [started]  # the file does not name it: the process's value
    monkeypatch.setenv(KEY, f'"{db / "a"}"{os.pathsep} "{db / "b"}" ')
    assert backup.configured_extra_docs() == [db / "a", db / "b"]  # each folder read without its quotes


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


def test_a_failed_copy_or_backup_outranks_a_warning_in_the_exit_code(db, monkeypatch, capsys) -> None:
    monkeypatch.setattr(doc_scope, "internal_doc_files", lambda root: [])  # this checkout's own documents stay out
    monkeypatch.setenv(KEY, str(db / "gone"))
    blocked = db / "not-a-folder"
    blocked.write_text("a file where the second location should be", encoding="utf-8")
    assert main(["backup", "--out", str(db / "local"), "--with-docs", "--copy-to", str(blocked)]) == 2
    assert "warning: " in capsys.readouterr().out
    monkeypatch.setattr(backup, "_integrity", lambda conn: "*** in database main ***")
    assert main(["backup", "--out", str(db / "local"), "--with-docs"]) == 1


def test_the_service_shows_the_check_beside_the_backup_status(db, monkeypatch, tmp_path) -> None:
    from jav.service import api

    _settings(tmp_path, monkeypatch, f"{KEY}={db / 'gone'}\n")
    c = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url="http://127.0.0.1:8930")
    assert c.get("/api/system/backup").json()["extra_docs"] == [
        {"folder": str(db / "gone"), "ok": False, "code": "missing", "detail": "the folder is missing", "files": None}]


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
