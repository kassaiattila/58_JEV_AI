"""285 (the owner's decision of 2026-12-01): the backup carries further internal document folders.

Another project's internal documents (a development method plugin's, kept beside this one) were in no backup. With
the internal documents, the backup now puts each folder named in the `JAV_BACKUP_EXTRA_DOCS` environment variable into
an archive of its own (`extra-docs-<n>.zip`, names relative to the folder), verified, and copied to the second location
with the rest. A named folder that is missing fails that part visibly (no pruning), while the store's copy still goes
to the second location. Invented folders and files; no AI call.
"""

from __future__ import annotations

import os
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
    assert not m["ok"] and m["store_ok"] and m["removed"] == []  # nothing pruned after a failed backup
    assert _entry(m, 1)["integrity"] == "the folder is missing" and "extra-docs-1.zip: the folder is missing" in m["error"]
    assert Path(first["dir"]).is_dir()
    assert (Path(m["copy"]["dir"]) / "s.sqlite").is_file()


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
