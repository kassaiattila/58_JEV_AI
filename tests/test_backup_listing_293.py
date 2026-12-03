"""293: one listing of the backups, newest first, for the lost answers' search, the further folders' newest good copy
and the pruning; a backup folder whose own look is refused is left alone and named, and never ends the run. The
command ends with 3 when a backup that may hold saved answers could not be read. The 292 reviews' remaining cases:
the second place when the local answers archive failed, a kind cut down but not gone, the archive's read-back failing.

Invented answers only.
"""

from __future__ import annotations

import logging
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


def _answers(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for n in (1, 2):
        (folder / f"j{n}.json").write_text('{"answer": "invented"}', encoding="utf-8")
    (folder / "answers" / "openai").mkdir(parents=True, exist_ok=True)
    (folder / "answers" / "openai" / "g1.json").write_text('{"answer": "invented"}', encoding="utf-8")


def _listed(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if backup._STAMP.match(p.name))  # no look at each folder


def _made(root: Path, n: int) -> list[str]:
    names = []
    for _ in range(n):
        names.append(Path(backup.backup(out_root=root, keep=10)["dir"]).name)
    return names


def test_the_listing_is_newest_first_and_leaves_out_others(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    names = _made(root, 3)
    (root / "notes").mkdir()
    (root / f"{names[0]}.part").mkdir()
    assert [p.name for p in backup._stamped(root)] == list(reversed(names))
    assert [p.name for p in backup._stamped(root, exclude=names[2])] == [names[1], names[0]]


def test_the_pruning_keeps_the_newest(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    names = _made(root, 3)
    assert backup._prune(root, 2) == [names[0]]
    assert _listed(root) == names[1:]


def test_a_backup_folder_whose_look_is_refused_is_left_alone_and_named(db, monkeypatch, caplog) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    first = _made(root, 1)[0]
    is_dir = Path.is_dir

    def refused(self):
        if self.name == first and self.parent == root:
            raise PermissionError("invented: the look was refused")
        return is_dir(self)

    monkeypatch.setattr(Path, "is_dir", refused)
    unsure: list[str] = []  # 296 (review): left out of the listing itself, not only kept by the protected names
    assert first not in [p.name for p in backup._stamped(root, unsure=unsure)] and unsure == [first]
    with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
        m = backup.backup(out_root=root, keep=1)
    assert m["ok"] and m["answers_unsure"] == [first]
    assert first in _listed(root)  # keep=1, but not removed while it cannot be looked at
    assert any("cannot be looked at now" in r.getMessage() and first in r.getMessage() for r in caplog.records)


def test_the_command_ends_with_3_when_a_backup_could_not_be_read(db, monkeypatch, capsys) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    first = _made(root, 1)[0]
    read = backup._answer_kinds

    def refused(archive: Path):
        if archive.parent.name == first:
            raise PermissionError("invented: the read was refused")
        return read(archive)

    monkeypatch.setattr(backup, "_answer_kinds", refused)
    assert main(["backup", "--out", str(root), "--keep", "1"]) == 3
    assert (f"warning: the saved answers of the backup {first} here could not be read now; it is kept from pruning "
            "while it cannot be read") in capsys.readouterr().out


def test_a_kind_cut_down_but_not_gone_is_no_loss(db) -> None:
    root = db / "local"
    _answers(config.CACHE_DIR)
    first = _made(root, 1)[0]
    (config.CACHE_DIR / "j1.json").unlink()  # one of the two JEV answers left
    m = backup.backup(out_root=root, keep=1)
    assert m["answers_now"]["jev"] == 1 and m["answers_lost"] == {}
    assert first not in _listed(root)  # nothing to keep it for


def test_an_archive_whose_read_back_fails_fails_the_answers_part(db, monkeypatch) -> None:
    _answers(config.CACHE_DIR)

    def damaged(archive: Path):
        raise zipfile.BadZipFile("invented: the archive reads back damaged")

    monkeypatch.setattr(backup, "_answer_kinds", damaged)
    m = backup.backup(out_root=db / "local", keep=1)
    entry = next(e for e in m["files"] if e.get("file") == backup.ANSWERS_ARCHIVE)
    assert not m["ok"] and entry["integrity"].startswith("BadZipFile") and m["answers_now"] is None
