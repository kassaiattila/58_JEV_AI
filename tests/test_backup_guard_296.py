"""296 (T-mentes-uto-293): a refused look beside the backups is named and left alone, never a failed backup.

Plain-language summary: on Python 3.12 a look at a folder whose status cannot be read (no permission, a network share
that does not answer) raises instead of answering "no". The sweep of a removal stopped half way (`<stamp>.removing`)
looked unguarded, so one such leftover made a good backup, or its copy at the second place, count as failed; it is now
named and left for a later run, as a copy's leftover already was. A backup folder whose look is refused is left out of
every listing: the second place's pruning keeps it, and the newest good copy of a further folder is looked for among
the others. Invented folders only.
"""

from __future__ import annotations

import errno
import json
import logging
from pathlib import Path

import pytest

from jav.app import work
from jav.core import store
from jav.runtime import backup

LEFT = "20200101-000000" + backup.REMOVING


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _refuse_look(monkeypatch, names: set[str]) -> None:
    real = Path.is_dir

    def is_dir(self):
        if self.name in names:
            raise PermissionError(errno.EACCES, "invented: the look was refused", str(self))
        return real(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)


def test_a_removal_leftover_whose_look_is_refused_is_named_and_left(tmp_path, monkeypatch, caplog) -> None:
    root = tmp_path / "local"
    (root / LEFT).mkdir(parents=True)
    _refuse_look(monkeypatch, {LEFT})
    stuck: list[str] = []
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        assert backup._leftovers(root, stuck) == [] and stuck == [LEFT]
    assert f"the leftover {root / LEFT} could not be looked at, a later backup tries again: PermissionError" in caplog.text
    assert (root / LEFT).exists()


def test_a_leftover_this_run_already_tried_is_named_once_when_its_look_is_refused(tmp_path, monkeypatch) -> None:
    """300 (T-mentes-uto-296): a removal's leftover whose sweep already failed in this run (`_remove` -> `_sweep` named
    it) is not looked at again, so a refused look does not name it a second time (the command said it twice)."""
    root = tmp_path / "local"
    (root / LEFT).mkdir(parents=True)
    _refuse_look(monkeypatch, {LEFT})
    stuck = [LEFT]
    assert backup._leftovers(root, stuck) == [] and stuck == [LEFT]
    assert (root / LEFT).exists()


def test_a_refused_look_at_a_leftover_never_fails_a_good_backup(db, monkeypatch) -> None:
    root = db / "local"
    (root / LEFT).mkdir(parents=True)
    _refuse_look(monkeypatch, {LEFT})
    m = backup.backup(out_root=root, keep=2)
    assert m["ok"] and m["not_removed"] == [LEFT]
    assert json.loads((Path(m["dir"]) / "manifest.json").read_text(encoding="utf-8"))["ok"]


def test_a_refused_look_at_a_leftover_never_fails_the_copy_at_the_second_place(db, monkeypatch) -> None:
    nas = db / "nas"
    (nas / LEFT).mkdir(parents=True)
    _refuse_look(monkeypatch, {LEFT})
    m = backup.backup(out_root=db / "local", keep=2, copy_to=nas)
    assert m["ok"] and m["copy"]["ok"] and m["copy"]["not_removed"] == [LEFT]


def test_a_backup_at_the_second_place_whose_look_is_refused_is_kept_and_named(db, monkeypatch) -> None:
    nas = db / "nas"
    first = backup.backup(out_root=db / "local", keep=1, copy_to=nas)["copy"]["dir"]
    first_name = Path(first).name
    _refuse_look(monkeypatch, {first_name})
    unsure: list[str] = []
    assert first_name not in [p.name for p in backup._stamped(nas, unsure=unsure)] and unsure == [first_name]
    m = backup.backup(out_root=db / "local", keep=1, copy_to=nas)
    assert m["copy"]["ok"] and first_name in m["copy"]["answers_unsure"]
    assert (nas / first_name).exists()  # keep=1 there, but not removed while it cannot be looked at


def _holding(root: Path, name: str, folder: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "manifest.json").write_text(json.dumps({"ok": True, "kind": "manual", "files": [
        {"file": "extra-docs-1.zip", "folder": folder, "integrity": "ok"}]}), encoding="utf-8")


def test_the_newest_good_copy_of_a_further_folder_skips_a_backup_whose_look_is_refused(tmp_path, monkeypatch) -> None:
    root = tmp_path / "local"
    folder = str(tmp_path / "plugin")
    _holding(root, "20200101-000000", folder)
    _holding(root, "20200102-000000", folder)
    assert backup._last_good(root, folder, exclude="20200103-000000", kind="manual") == "20200102-000000"
    _refuse_look(monkeypatch, {"20200102-000000"})
    assert backup._last_good(root, folder, exclude="20200103-000000", kind="manual") == "20200101-000000"
