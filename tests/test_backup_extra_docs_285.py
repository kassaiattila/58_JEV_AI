"""285 (the owner's decision of 2026-12-01): the backup carries further internal document folders.

Another project's internal documents (a development method plugin's, kept beside this one) were in no backup. With
the internal documents, the backup now puts each folder named in the `JAV_BACKUP_EXTRA_DOCS` environment variable into
an archive of its own (`extra-docs-<n>.zip`, names relative to the folder), verified, and copied to the second location
with the rest. A named folder that is missing fails that part visibly, while the store's copy still goes to the second
location; so does one that holds the backups or cannot be read whole. 286 (the owner's decision of 2026-12-01): such a
part is a warning of the backup, never its failure (tests/test_backup_extra_286.py). Invented folders and files; no AI
call.
"""

from __future__ import annotations

import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

from jav.app import work
from jav.core import store
from jav.runtime import backup


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _folder(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _entry(manifest: dict, n: int) -> dict:
    return next(f for f in manifest["files"] if f["file"] == f"extra-docs-{n}.zip")


def test_each_further_folder_is_archived_on_its_own_and_copied(db) -> None:
    plugin = _folder(db / "plugin" / "docs" / "internal", {"plan.md": "invented plan", "notes/a.md": "invented note"})
    other = _folder(db / "other", {"log.md": "invented log"})
    m = backup.backup(out_root=db / "local", keep=2, copy_to=db / "nas", with_docs=True, docs_root=db / "project",
                      extra_docs=[plugin, other])
    assert m["ok"] and m["copy"]["ok"] and m["copy"]["verified"]
    first, second = _entry(m, 1), _entry(m, 2)
    assert (first["entries"], first["integrity"]) == (2, "ok") and str(plugin) in first["source"]
    assert (second["entries"], second["integrity"]) == (1, "ok") and str(other) in second["source"]
    with zipfile.ZipFile(Path(m["dir"]) / "extra-docs-1.zip") as z:
        assert sorted(z.namelist()) == ["notes/a.md", "plan.md"]
        assert z.read("plan.md").decode("utf-8") == "invented plan"
    copied = Path(m["copy"]["dir"]) / "extra-docs-1.zip"
    assert copied.read_bytes() == (Path(m["dir"]) / "extra-docs-1.zip").read_bytes()


def test_a_missing_folder_fails_its_part_but_the_store_still_goes_to_the_second_place(db) -> None:
    local = db / "local"
    first = backup.backup(out_root=local, keep=1, with_docs=True, docs_root=db / "project", extra_docs=[])
    m = backup.backup(out_root=local, keep=1, copy_to=db / "nas", with_docs=True, docs_root=db / "project",
                      extra_docs=[db / "gone"])
    assert m["ok"] and m["store_ok"] and "error" not in m  # 286: a warning, and the backup is done
    assert _entry(m, 1) == {"file": "extra-docs-1.zip", "source": str(db / "gone"), "folder": str(db / "gone"),
                            "part": "further", "bytes": 0, "entries": 0, "integrity": "the folder is missing",
                            "code": "missing"}
    assert m["warnings"] == [{"file": "extra-docs-1.zip", "folder": str(db / "gone"), "code": "missing",
                              "detail": "the folder is missing", "last_good": None}]
    assert m["removed"] == [Path(first["dir"]).name]  # pruned as usual: it held no copy of the folder
    assert (Path(m["copy"]["dir"]) / "s.sqlite").is_file()


def test_the_backup_command_reports_a_missing_folder_and_exits_3(db, monkeypatch, capsys) -> None:
    from jav.cli import main
    from jav.core import doc_scope

    monkeypatch.setattr(doc_scope, "internal_doc_files", lambda root: [])  # this checkout's own documents stay out
    monkeypatch.setenv(backup.EXTRA_DOCS_ENV, str(db / "gone"))
    assert main(["backup", "--out", str(db / "local"), "--with-docs", "--keep", "2"]) == 3  # 286: done, with a warning
    out = capsys.readouterr().out
    assert "extra-docs-1.zip (0 file(s)): 0.0 MB, check: the folder is missing" in out and "Backup: " in out
    assert f"warning: {db / 'gone'} was left out: the folder is missing" in out and backup.EXTRA_DOCS_FIX in out


def test_an_unreadable_file_fails_its_part_and_leaves_no_archive_but_the_store_goes_on(db, monkeypatch) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented"})

    def denied(self, filename, arcname=None, *args, **kwargs):
        raise PermissionError(13, "denied", str(filename))

    monkeypatch.setattr(zipfile.ZipFile, "write", denied)
    m = backup.backup(out_root=db / "local", keep=2, copy_to=db / "nas", with_docs=True, docs_root=db / "project",
                      extra_docs=[plugin])
    entry = _entry(m, 1)
    assert m["ok"] and m["warnings"] and m["store_ok"] and entry["integrity"].startswith("PermissionError")
    assert str(plugin / "plan.md") in entry["integrity"]  # the file that could not be written is named
    assert (entry["bytes"], entry["entries"]) == (0, 0) and not (Path(m["dir"]) / "extra-docs-1.zip").exists()
    assert (Path(m["copy"]["dir"]) / "s.sqlite").is_file()


def test_a_sub_folder_that_cannot_be_listed_fails_the_part_instead_of_leaving_it_out(db, monkeypatch) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented", "locked/secret.md": "invented"})

    def walk(top, onerror=None, **kwargs):
        onerror(PermissionError(13, "denied", str(Path(top) / "locked")))
        yield str(top), [], ["plan.md"]

    monkeypatch.setattr(backup.os, "walk", walk)
    m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project", extra_docs=[plugin])
    assert m["ok"] and m["warnings"] and m["store_ok"] and _entry(m, 1)["integrity"].startswith("PermissionError")


@pytest.mark.parametrize("holder", ["root", "copy"])
def test_a_folder_that_holds_the_backups_is_refused_as_its_part(db, holder) -> None:
    local, nas = db / "box" / "local", db / "box" / "nas"
    nas.mkdir(parents=True)  # a second location exists before the backup
    m = backup.backup(out_root=local if holder == "root" else db / "local", keep=2, copy_to=nas, with_docs=True,
                      docs_root=db / "project", extra_docs=[db / "box"])
    entry = _entry(m, 1)
    held = local if holder == "root" else nas
    assert m["ok"] and m["warnings"][0]["code"] == "holds_backups" and entry["integrity"].startswith("the folder holds the backups")
    assert str(held) in entry["integrity"] and not (Path(m["dir"]) / "extra-docs-1.zip").exists()


def test_a_scheduled_backup_with_a_given_config_takes_no_folder_from_the_local_settings(db, monkeypatch) -> None:
    """295 (a breakage it missed): since 286 the folders come from the local settings file as it is now, so the file
    names one here, and this process's own value too; with a config given, neither is taken."""
    from jav.core import doc_scope

    monkeypatch.setattr(doc_scope, "internal_doc_files", lambda root: [])
    plugin = _folder(db / "plugin", {"plan.md": "invented"})
    settings = db / "local-settings.env"
    settings.write_text(f"{backup.EXTRA_DOCS_ENV}={plugin}\n", encoding="utf-8")
    monkeypatch.setattr(backup, "local_settings_file", lambda: settings)
    monkeypatch.setenv(backup.EXTRA_DOCS_ENV, str(plugin))
    assert backup.configured_extra_docs(fresh=True) == [plugin]  # without the config it would be taken
    m = backup.scheduled(config={"keep": 2, "with_docs": True}, kind="manual")
    assert m["ok"] and not any(f["file"].startswith("extra-docs-") for f in m["files"])


def test_the_daily_backup_takes_the_folders_from_the_local_settings(db, monkeypatch) -> None:
    """The daily backup and a person's "back up now" (no config given) carry the folders the local settings name."""
    from jav.core import doc_scope

    monkeypatch.setattr(doc_scope, "internal_doc_files", lambda root: [])
    monkeypatch.delenv(backup.COPY_TO_ENV, raising=False)  # never the machine's second location
    monkeypatch.setattr(backup.cfg, "load", lambda name: {"backup": {"keep": 2, "with_docs": True}})
    settings = db / "local-settings.env"  # 286: read as the file is now
    settings.write_text(f"{backup.EXTRA_DOCS_ENV}={_folder(db / 'plugin', {'plan.md': 'invented'})}\n", encoding="utf-8")
    monkeypatch.setattr(backup, "local_settings_file", lambda: settings)
    for kind in ("scheduled", "manual"):
        m = backup.scheduled(kind=kind)
        assert m["ok"] and _entry(m, 1)["integrity"] == "ok" and _entry(m, 1)["entries"] == 1


def test_a_file_dated_outside_zips_range_is_kept_not_refused(db) -> None:
    plugin = _folder(db / "plugin", {"old.md": "invented", "new.md": "invented"})
    old = time.mktime((1975, 6, 1, 12, 0, 0, 0, 0, -1))
    os.utime(plugin / "old.md", (old, old))
    m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project", extra_docs=[plugin])
    assert m["ok"] and _entry(m, 1)["integrity"] == "ok" and _entry(m, 1)["entries"] == 2
    with zipfile.ZipFile(Path(m["dir"]) / "extra-docs-1.zip") as z:
        assert z.getinfo("old.md").date_time[0] == 1980  # the nearest date ZIP can hold


def _linked_backup(db: Path, make, monkeypatch) -> tuple[dict, Path, Path, list[Path]]:
    """A further folder with a linked sub-folder (made by `make(link, target)`), backed up while every folder the walk
    enters is noted; the link removed after."""
    elsewhere = _folder(db / "elsewhere", {"far.md": "invented"})
    plugin = _folder(db / "plugin", {"plan.md": "invented"})
    link = plugin / "linked"
    remove = make(link, elsewhere)
    entered: list[Path] = []
    real_walk = os.walk

    def noted(top, *args, **kwargs):
        for base, dirs, names in real_walk(top, *args, **kwargs):
            entered.append(Path(base))
            yield base, dirs, names

    monkeypatch.setattr(backup.os, "walk", noted)
    try:
        m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project", extra_docs=[plugin])
    finally:
        remove(link)  # the link itself, never what it points to
    return m, link, elsewhere, entered


def _assert_named(m: dict, link: Path, elsewhere: Path, entered: list[Path]) -> None:
    entry = _entry(m, 1)
    assert m["ok"] and m["warnings"][0]["code"] == "linked" and m["store_ok"]
    assert entry["integrity"] == f"LinkedFolderError: a linked sub-folder is not followed: {link}"
    assert entered == [link.parent]  # the linked folder is never walked into
    assert (elsewhere / "far.md").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="a junction is a Windows folder link")
def test_a_junction_is_named_not_followed(db, monkeypatch) -> None:
    """`os.walk` would enter a junction (it is no symbolic link to `os.path.islink`) and archive what lies outside."""
    import _winapi

    def junction(link: Path, target: Path):
        _winapi.CreateJunction(str(target), str(link))
        return os.rmdir

    _assert_named(*_linked_backup(db, junction, monkeypatch))


def test_a_symbolic_link_is_named_not_left_out(db, monkeypatch) -> None:
    """`os.walk` lists a symbolically linked folder but never enters it: its files would be left out silently."""
    def symlink(link: Path, target: Path):
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError as exc:  # this account may not make symbolic links (Windows without the right)
            pytest.skip(f"no symbolic link here: {exc}")
        return os.rmdir if sys.platform == "win32" else os.unlink

    _assert_named(*_linked_backup(db, symlink, monkeypatch))


def test_a_folder_seen_as_a_symbolic_link_is_named_on_every_machine(db, monkeypatch) -> None:
    """The symbolic-link side of the check, wherever links cannot be made: a real folder answered as one."""
    plugin = _folder(db / "plugin", {"plan.md": "invented", "linked/inside.md": "invented"})
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == plugin / "linked" or real(self))
    m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project", extra_docs=[plugin])
    entry = _entry(m, 1)
    assert m["ok"] and m["warnings"][0]["code"] == "linked" and entry["integrity"].startswith("LinkedFolderError") and str(plugin / "linked") in entry["integrity"]


def test_a_value_error_while_archiving_fails_only_its_part_and_names_the_file(db, monkeypatch) -> None:
    """A file ZIP refuses for another reason than the disk (a `ValueError`): its part fails, the store goes on."""
    plugin = _folder(db / "plugin", {"plan.md": "invented"})

    def refused(self, filename, arcname=None, *args, **kwargs):
        raise ValueError("ZIP refuses this member")

    monkeypatch.setattr(zipfile.ZipFile, "write", refused)
    m = backup.backup(out_root=db / "local", keep=2, copy_to=db / "nas", with_docs=True, docs_root=db / "project",
                      extra_docs=[plugin])
    entry = _entry(m, 1)
    assert m["ok"] and m["warnings"][0]["code"] == "unreadable" and entry["integrity"].startswith("ValueError: ")
    assert str(plugin / "plan.md") in entry["integrity"] and "ZIP refuses this member" in entry["integrity"]
    assert (Path(m["copy"]["dir"]) / "s.sqlite").is_file()


def test_a_partial_archive_that_cannot_be_removed_still_fails_only_its_part(db, monkeypatch) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented"})
    real = Path.unlink

    def denied(self, filename, arcname=None, *args, **kwargs):
        raise PermissionError(13, "denied", str(filename))

    def in_use(self, missing_ok=False):
        if self.name.startswith("extra-docs-"):
            raise PermissionError(13, "in use", str(self))
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(zipfile.ZipFile, "write", denied)
    monkeypatch.setattr(Path, "unlink", in_use)
    m = backup.backup(out_root=db / "local", keep=2, copy_to=db / "nas", with_docs=True, docs_root=db / "project",
                      extra_docs=[plugin])
    assert m["ok"] and m["warnings"] and m["store_ok"] and _entry(m, 1)["integrity"].startswith("PermissionError")
    assert (Path(m["copy"]["dir"]) / "s.sqlite").is_file()


def test_an_error_that_cannot_take_the_files_name_is_named_through_its_base(db, monkeypatch) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented"})

    def unencodable(self, filename, arcname=None, *args, **kwargs):
        raise UnicodeEncodeError("ascii", "x", 0, 1, "not encodable")

    monkeypatch.setattr(zipfile.ZipFile, "write", unencodable)
    m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project", extra_docs=[plugin])
    entry = _entry(m, 1)
    assert m["store_ok"] and entry["integrity"].startswith(f"ValueError: UnicodeEncodeError: {plugin / 'plan.md'}: ")


def test_an_os_error_that_cannot_take_the_files_name_is_named_through_its_base(db, monkeypatch) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented"})

    class OddDeviceError(OSError):  # an invented error whose class takes two arguments, never one
        def __init__(self, device, detail):
            super().__init__(f"{device}: {detail}")

    def odd(self, filename, arcname=None, *args, **kwargs):
        raise OddDeviceError("disk", "not ready")

    monkeypatch.setattr(zipfile.ZipFile, "write", odd)
    m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project", extra_docs=[plugin])
    assert _entry(m, 1)["integrity"].startswith(f"OSError: OddDeviceError: {plugin / 'plan.md'}: ")


def test_the_tests_never_see_the_machines_further_folders() -> None:
    assert backup.EXTRA_DOCS_ENV not in os.environ and backup.configured_extra_docs() == []


def test_without_the_internal_documents_no_further_folder_is_archived(db) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented"})
    m = backup.backup(out_root=db / "local", keep=2, extra_docs=[plugin])
    assert m["ok"] and not any(f["file"].startswith("extra-docs-") for f in m["files"])


def test_the_folders_come_from_the_local_settings_by_default(db, monkeypatch) -> None:
    plugin = _folder(db / "plugin", {"plan.md": "invented"})
    other = _folder(db / "other", {"log.md": "invented"})
    monkeypatch.setenv(backup.EXTRA_DOCS_ENV, f" {plugin} {os.pathsep}{os.pathsep}{other}")
    assert backup.configured_extra_docs() == [plugin, other]  # spaces trimmed, an empty part dropped
    m = backup.backup(out_root=db / "local", keep=2, with_docs=True, docs_root=db / "project")
    assert [f["file"] for f in m["files"] if f["file"].startswith("extra-docs-")] == ["extra-docs-1.zip",
                                                                                       "extra-docs-2.zip"]
    monkeypatch.delenv(backup.EXTRA_DOCS_ENV)
    assert backup.configured_extra_docs() == []
