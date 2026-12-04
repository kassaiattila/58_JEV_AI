"""287 stage B, first commit: what the stage A review left (T-release-guard-uto-287), and the free check's unchecked
sets (the owner's report of 2026-12-02: the credit kinds' 29 cases had no earlier answer, so "the same as before" in
every release's free check meant nothing then and nothing now).
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from jav.app import work
from jav.cli import main
from jav.core import store, version
from jav.devtools import lang_guard
from jav.evals import goldens
from jav.runtime import backup


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def _golden(key: str) -> goldens.Golden:
    return goldens.Golden(key=key, layer="process_pack", owner="reconciliation", what="w", engines=("jev",),
                          count=lambda: 1, measure=lambda o: goldens.Outcome(), module=__name__)


def _result(key: str, **outcome) -> goldens.Result:
    return goldens.Result(_golden(key), goldens.Outcome(**outcome), (), 0.0)


def test_the_sets_a_round_could_not_check_are_named() -> None:
    results = [_result("reconcile:none", cases=29, answered=0), _result("reconcile:part", cases=10, answered=7),
               _result("reconcile:all", cases=5, answered=5), _result("reconcile:refused", refused="no budget"),
               _result("reconcile:broken", cases=3, error="boom"), _result("reconcile:empty")]
    assert goldens.unchecked(results) == {"none": ["reconcile:none (29 cases)", "reconcile:empty (0 cases)"],
                                          "partly": ["reconcile:part (3 of 10)"]}


def test_a_round_says_and_records_what_it_could_not_check(monkeypatch, tmp_path, capsys) -> None:
    sets = [goldens.Golden(key="reconcile:never", layer="process_pack", owner="reconciliation", what="w", engines=("jev",),
                           count=lambda: 29, measure=lambda o: goldens.Outcome(cases=29, answered=0), module=__name__),
            goldens.Golden(key="reconcile:half", layer="process_pack", owner="reconciliation", what="w", engines=("jev",),
                           count=lambda: 4, measure=lambda o: goldens.Outcome(cases=4, answered=2, right=2, scored=2),
                           module=__name__)]
    r = goldens.measure_round(sets, goldens.Options(), runs_dir=tmp_path)
    out = capsys.readouterr().out
    assert ("Not checked at all (no case has a result; a free round needs earlier answers, a paid round with a "
            "sub-budget measures it): reconcile:never (29 cases)") in out
    assert "Partly checked (cases without a result): reconcile:half (2 of 4)" in out
    head = json.loads(r.receipt.read_text(encoding="utf-8").splitlines()[0])
    assert head["unchecked"] == {"none": ["reconcile:never (29 cases)"], "partly": ["reconcile:half (2 of 4)"]}


def test_a_round_that_checked_everything_says_nothing_of_it(tmp_path, capsys) -> None:
    sets = [goldens.Golden(key="reconcile:all", layer="process_pack", owner="reconciliation", what="w", engines=("jev",),
                           count=lambda: 2, measure=lambda o: goldens.Outcome(cases=2, answered=2, right=2, scored=2),
                           module=__name__)]
    r = goldens.measure_round(sets, goldens.Options(), runs_dir=tmp_path)
    out = capsys.readouterr().out
    assert "Not checked at all" not in out and "Partly checked" not in out
    assert json.loads(r.receipt.read_text(encoding="utf-8").splitlines()[0])["unchecked"] == {"none": [], "partly": []}


def test_the_release_step_says_an_unchecked_set_is_not_the_same() -> None:
    root = Path(__file__).resolve().parents[1]
    skill = (root / ".claude" / "skills" / "jav-release" / "SKILL.md").read_text(encoding="utf-8")
    assert 'A set the free round names as not checked at all\n  is not "the same as before"' in skill
    assert 'Neither is a set it\n  names under "Found no case": the release notes name it too' in skill  # 306


def test_a_half_finished_backup_that_cannot_be_renamed_is_marked_failed(db, monkeypatch, caplog) -> None:
    local = db / "local"

    def broken(saved, source_root, target):
        raise OSError(errno.ENOSPC, "No space left on device", str(target))

    real = Path.rename

    def rename(self, target):
        if str(target).endswith(backup.REMOVING):
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(self))
        return real(self, target)

    monkeypatch.setattr(backup, "_archive_native", broken)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(OSError, match="No space left"):
        backup.backup(out_root=local, keep=1)
    (dest,) = [p for p in local.iterdir() if backup._STAMP.match(p.name)]
    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["ok"] is False and manifest["kind"] == "manual"
    assert manifest["error"].startswith("half-finished: OSError: [Errno 28] No space left on device: ")
    assert manifest["error"].endswith(f"{backup.NATIVE_ARCHIVE}'")
    assert backup._known_failed(dest)  # the failed backups' cap removes it later; it never counts as a good one
    assert f"the half-finished backup {dest} could not be removed; it is marked as failed: OSError" in caplog.text


def test_a_half_finished_backup_that_cannot_even_be_marked_keeps_its_own_error(db, monkeypatch, caplog) -> None:
    """Release review round 1: the marker cannot be written either (the same full disk): the backup's own error is
    the one raised, and the warning says the folder could not be marked."""
    local = db / "local"

    def broken(saved, source_root, target):
        raise OSError(errno.ENOSPC, "No space left on device", str(target))

    real_rename, real_write = Path.rename, Path.write_text

    def rename(self, target):
        if str(target).endswith(backup.REMOVING):
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(self))
        return real_rename(self, target)

    def write_text(self, *args, **kwargs):
        if self.name == "manifest.json" and backup._STAMP.match(self.parent.name):
            raise OSError(errno.ENOSPC, "marker refused", str(self))
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(backup, "_archive_native", broken)
    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(Path, "write_text", write_text)
    with pytest.raises(OSError, match="No space left"):
        backup.backup(out_root=local, keep=1)
    (dest,) = [p for p in local.iterdir() if backup._STAMP.match(p.name)]
    assert f"the half-finished backup {dest} could not be marked either: OSError: [Errno 28] marker refused" in caplog.text


def test_the_start_up_check_fails_on_a_file_the_guard_could_not_read(monkeypatch) -> None:
    """Release review round 1: the guard's refusal is a failed check, not "cannot check" (which still passes)."""
    from jav.devtools import preflight

    def unreadable(root, guard):
        raise lang_guard.UnreadableFile("docs/new.md could not be read: [Errno 13] Access is denied")

    monkeypatch.setattr(lang_guard, "scan", unreadable)
    assert preflight.lang_guard_status() == (False, "docs/new.md could not be read: [Errno 13] Access is denied "
                                                    "(the guard cannot pass a file it did not read)")

    def no_git(root, guard):
        raise lang_guard.LangGuardError("git ls-files: not found")

    monkeypatch.setattr(lang_guard, "scan", no_git)
    assert preflight.lang_guard_status() == (True, "cannot check (git ls-files: not found)")  # unchanged


def test_the_guard_command_says_a_file_it_could_not_read(monkeypatch, capsys) -> None:
    def unreadable(root, guard):
        raise lang_guard.UnreadableFile("docs/new.md could not be read: [Errno 13] Access is denied")

    monkeypatch.setattr(lang_guard, "scan", unreadable)
    assert main(["lang-guard"]) == 1
    assert capsys.readouterr().out.splitlines() == ["language guard: docs/new.md could not be read: [Errno 13] Access is denied"]


def test_a_leftover_whose_presence_cannot_be_told_is_not_removed(db, monkeypatch, caplog) -> None:
    root = db / "nas"
    remnant = root / "20200101-000000.removing"
    remnant.mkdir(parents=True)
    real_exists = Path.exists

    def rmtree(path, *args, **kwargs):
        raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))

    def exists(self, *args, **kwargs):
        if self == remnant:
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)
    monkeypatch.setattr(Path, "exists", exists)
    stuck: list[str] = []
    assert backup._sweep(remnant, stuck) is False and stuck == ["20200101-000000.removing"]
    assert "(whether it is still there could not be told: PermissionError" in caplog.text


def test_the_command_words_a_stale_copy_as_a_leftover(db, monkeypatch, capsys) -> None:
    local = db / "local"
    part = local / "20200101-000000.part"
    part.mkdir(parents=True)
    os.utime(part, (1_700_000_000, 1_700_000_000))
    real = backup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path) == part:
            raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(backup.shutil, "rmtree", rmtree)
    assert main(["backup", "--out", str(local), "--keep", "1"]) == 0
    said = capsys.readouterr().out.splitlines()
    assert (f"warning: the leftover 20200101-000000.part in {local} could not be removed yet; a later backup tries "
            "again") in said


def test_a_missing_source_is_quiet_and_an_unlisted_folder_is_said(tmp_path, monkeypatch, caplog) -> None:
    ui = tmp_path / "ui"
    (ui / "src" / "views").mkdir(parents=True)
    (ui / "src" / "views" / "Page.tsx").write_text("x", encoding="utf-8")
    assert version.ui_sources_newest(ui)[1] == "src/views/Page.tsx"  # no public/, index.html, package files: quiet
    assert "could not be" not in caplog.text
    real_walk = os.walk

    def walk(top, *args, onerror=None, **kwargs):
        if onerror is not None:
            onerror(PermissionError(errno.EACCES, "Access is denied", str(Path(top) / "locked")))
        yield from real_walk(top, *args, onerror=onerror, **kwargs)

    monkeypatch.setattr(version.os, "walk", walk)
    assert version.ui_sources_newest(ui)[1] == "src/views/Page.tsx"
    assert "a UI source folder could not be listed (PermissionError" in caplog.text


def test_the_language_guard_never_passes_a_file_it_could_not_read(tmp_path, monkeypatch) -> None:
    (tmp_path / "locked.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(lang_guard, "files_to_scan", lambda root: ["gone.md", "locked.md"])
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "locked.md":
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    guard = lang_guard.Guard(version="1", allow=(), baseline={})
    with pytest.raises(lang_guard.UnreadableFile, match="locked.md could not be read"):
        lang_guard.scan(tmp_path, guard)
    monkeypatch.setattr(lang_guard, "files_to_scan", lambda root: ["gone.md"])
    assert lang_guard.scan(tmp_path, guard) == {}  # a file deleted in the working tree is skipped
