"""288 (S0): the backup carries the judgement service's saved answers (`runs/cache/`), so a free measurement can still
answer from them after the folder is lost (it once emptied with no cause found, and 21 golden sets had no earlier
answer left). Invented answers only."""

from __future__ import annotations

import errno
import json
import zipfile
from pathlib import Path

import pytest

from jav.app import work
from jav.core import config, store
from jav.runtime import backup


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _answers(folder: Path) -> None:
    (folder / "too_large").mkdir(parents=True, exist_ok=True)
    (folder / "a1.json").write_text('{"answers": "invented"}', encoding="utf-8")
    (folder / "_model_versions.json").write_text("{}", encoding="utf-8")
    (folder / "too_large" / "b2.json").write_text('{"reason": "invented"}', encoding="utf-8")
    (folder / "c3.1234.tmp").write_text("half written", encoding="utf-8")  # a write under way


def test_the_saved_answers_go_into_the_backup(db) -> None:
    _answers(config.CACHE_DIR)
    m = backup.backup(out_root=db / "local", keep=1)
    assert m["ok"]
    (entry,) = [f for f in m["files"] if f["file"] == backup.ANSWERS_ARCHIVE]
    assert entry["integrity"] == "ok" and entry["entries"] == 3
    assert entry["source"] == f"{config.CACHE_DIR} (the judgement service's saved answers)"
    with zipfile.ZipFile(Path(m["dir"]) / backup.ANSWERS_ARCHIVE) as z:
        assert sorted(z.namelist()) == ["_model_versions.json", "a1.json", "too_large/b2.json"]
        assert z.read("a1.json") == b'{"answers": "invented"}'


def test_no_answers_yet_no_archive(db) -> None:
    m = backup.backup(out_root=db / "local", keep=1)  # the test's own empty folder
    assert m["ok"] and backup.ANSWERS_ARCHIVE not in [f["file"] for f in m["files"]]
    assert not (Path(m["dir"]) / backup.ANSWERS_ARCHIVE).exists()
    (config.CACHE_DIR / "only.1.tmp").write_text("half written", encoding="utf-8")
    m = backup.backup(out_root=db / "local2", keep=1)
    assert backup.ANSWERS_ARCHIVE not in [f["file"] for f in m["files"]]


def test_a_missing_answer_folder_is_no_archive(db, monkeypatch) -> None:
    monkeypatch.setattr(config, "CACHE_DIR", db / "never")
    m = backup.backup(out_root=db / "local", keep=1)
    assert m["ok"] and backup.ANSWERS_ARCHIVE not in [f["file"] for f in m["files"]]


def test_an_answer_replaced_while_it_is_backed_up_is_left_out(db, monkeypatch, caplog) -> None:
    _answers(config.CACHE_DIR)
    real = zipfile.ZipFile.write

    def write(self, filename, arcname=None, *args, **kwargs):
        if str(filename).endswith("a1.json"):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(filename))
        return real(self, filename, arcname, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    caplog.set_level("INFO", logger="jav.runtime.backup")
    m = backup.backup(out_root=db / "local", keep=1)
    (entry,) = [f for f in m["files"] if f["file"] == backup.ANSWERS_ARCHIVE]
    assert m["ok"] and entry["entries"] == 2
    assert f"{config.CACHE_DIR / 'a1.json'} went while it was backed up (a write under way)" in caplog.text


def test_an_unreadable_answer_fails_the_backup(db, monkeypatch, caplog) -> None:
    _answers(config.CACHE_DIR)
    real = zipfile.ZipFile.write

    def write(self, filename, arcname=None, *args, **kwargs):
        if str(filename).endswith("b2.json"):
            raise PermissionError(errno.EACCES, "Access is denied", str(filename))
        return real(self, filename, arcname, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    m = backup.backup(out_root=db / "local", keep=1)
    (entry,) = [f for f in m["files"] if f["file"] == backup.ANSWERS_ARCHIVE]
    assert not m["ok"] and entry["integrity"].startswith("PermissionError: ")
    assert f"{backup.ANSWERS_ARCHIVE}: PermissionError: " in m["error"]
    assert "the saved answers in " in caplog.text
    status = json.loads((db / "local" / backup.STATUS_FILE).read_text(encoding="utf-8"))
    assert status["ok"] is False


def test_another_archive_still_names_a_file_gone_meanwhile(tmp_path: Path) -> None:
    gone = tmp_path / "gone.md"
    with pytest.raises(FileNotFoundError, match="gone.md: "):
        backup._zip([(gone, "gone.md")], tmp_path / "x.zip", "docs")
