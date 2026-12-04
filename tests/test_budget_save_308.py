"""308 (T-keret-uto-299): a saved change of the overall budget is no failure when its status cannot be read after it,
and the backup names a leftover it could not remove once, end to end.

Plain-language summary: setting the overall budget or correcting what is spent is saved first, then the whole status
is read for the reply. When that read fails (a locked or damaged store), the change used to look failed: the service
answered with an error, the command line ended in a stack trace, and a correction repeated after it counted twice.
Now the reply says what was saved and why what is left is not known now. The backup test runs a whole backup in which
an old backup's removal stops and the look at its remnant is refused: the remnant is named once, without a second
warning. Invented amounts, stores and folders only.
"""

from __future__ import annotations

import errno
import json
import logging
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jav.app import work
from jav.cli import main
from jav.core import overall_budget, store
from jav.runtime import backup
from jav.service import api
from tests.test_api import HUMAN

URL = "/api/settings/overall-budget"


def _status_cannot_be_read(monkeypatch) -> None:
    def status(budget_id=None):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(overall_budget, "status", status)


def _corrections() -> int:
    with closing(sqlite3.connect(store.STORE_PATH)) as c:
        return c.execute("SELECT COUNT(*) FROM overall_budget_corrections").fetchone()[0]


def test_a_saved_total_is_said_when_the_status_cannot_be_read(monkeypatch, caplog) -> None:
    with monkeypatch.context() as scoped:
        _status_cannot_be_read(scoped)
        with caplog.at_level(logging.WARNING, logger="jav.core.overall_budget"):
            row = overall_budget.set_total("openai", "20", note="an invented amount", actor="Owner")
    assert row == {"budget": "openai", "label": "OpenAI", "total_usd": Decimal("20"), "version": 1, "left_usd": None,
                   "status_error": "OperationalError: database is locked"}
    assert ("overall budget openai: the change is saved, but its status cannot be read now: OperationalError: "
            "database is locked") in caplog.text
    assert overall_budget.status("openai")[0]["total_usd"] == Decimal("20")  # it was saved


def test_a_saved_correction_is_said_once_when_the_status_cannot_be_read(monkeypatch) -> None:
    overall_budget.set_total("jev", "10", note="an invented amount", actor="Owner")
    with monkeypatch.context() as scoped:
        _status_cannot_be_read(scoped)
        row = overall_budget.correct("jev", "0.5", note="a deleted copy", actor="Owner")
    assert row == {"budget": "jev", "label": "JEV", "left_usd": None,  # no total: None would read as "not set"
                   "status_error": "OperationalError: database is locked"}
    assert _corrections() == 1
    assert overall_budget.status("jev")[0]["left_usd"] == Decimal("9.5")


def test_a_damaged_store_still_answers_a_saved_correction_as_saved(caplog) -> None:
    """A row damaged by hand (an amount that is no number) breaks the status read with no locked store at all."""
    overall_budget.set_total("openai", "10", note="an invented amount", actor="Owner")
    with closing(sqlite3.connect(store.STORE_PATH)) as c, c:
        c.execute("INSERT INTO overall_budget_corrections(budget_id, usd, note, made_by, made_by_id, made_at)"
                  " VALUES ('openai', 'x', 'damaged by hand', 'Owner', NULL, '2026-12-04T00:00:00Z')")
    with caplog.at_level(logging.WARNING, logger="jav.core.overall_budget"):
        row = overall_budget.correct("openai", "0.5", note="a deleted copy", actor="Owner")
    assert row["status_error"].startswith("InvalidOperation: ") and row["left_usd"] is None and _corrections() == 2
    trace = caplog.records[-1].exc_info  # the whole trace, for a fault in the reading itself (False without it)
    assert trace and trace[0].__name__ == "InvalidOperation"


@pytest.mark.parametrize("error", [OSError(5, "invented: the disk did not answer"), KeyError("invented"),
                                   TypeError("invented"), ValueError("invented")],
                         ids=["os", "lookup", "type", "value"])
def test_every_error_family_of_the_status_read_answers_a_saved_change_as_saved(monkeypatch, error) -> None:
    """309 (T-keret-uto-308): the families a store's damage raises while the status is read, beside the locked store
    and the damaged amount above."""
    def status(budget_id=None):
        raise error

    monkeypatch.setattr(overall_budget, "status", status)
    row = overall_budget.correct("openai", "0.5", note="a deleted copy", actor="Owner")
    assert row["status_error"].startswith(type(error).__name__ + ": ") and _corrections() == 1


def test_the_service_answers_a_saved_change_as_saved(tmp_path, monkeypatch) -> None:
    client = TestClient(api.create_app(store_path=tmp_path / "w.sqlite"), base_url="http://127.0.0.1")
    _status_cannot_be_read(monkeypatch)
    saved = client.put(f"{URL}/openai", headers=HUMAN, json={"usd": "20", "note": "an invented amount",
                                                              "expected_version": 0})
    assert saved.status_code == 200, saved.text
    assert saved.json()["budget"] == {"budget": "openai", "label": "OpenAI", "total_usd": "20", "version": 1,
                                      "left_usd": None, "status_error": "OperationalError: database is locked"}
    fixed = client.post(f"{URL}/openai/corrections", headers=HUMAN, json={"usd": "0.25", "note": "a deleted copy"})
    assert fixed.status_code == 200 and fixed.json()["budget"]["status_error"] == "OperationalError: database is locked"


def test_the_command_line_says_a_saved_change_and_succeeds(monkeypatch, capsys) -> None:
    _status_cannot_be_read(monkeypatch)
    assert main(["budget-correct", "openai", "0.5", "--note", "a deleted copy", "--actor", "Owner"]) == 0
    assert capsys.readouterr().out == ("Saved: OpenAI (openai). What is left cannot be read now (OperationalError: "
                                       "database is locked); see `python -m jav.cli budget`.\n")
    assert _corrections() == 1


def test_a_status_that_reads_is_the_reply_as_before() -> None:
    row = overall_budget.set_total("openai", "20", note="an invented amount", actor="Owner")
    assert "status_error" not in row and row["left_usd"] == Decimal("20") and row["history"][0]["version"] == 1


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


OLD = "20200101-000000"
LEFT = OLD + backup.REMOVING


def test_a_backup_names_a_remnant_it_could_not_remove_once(db, monkeypatch, caplog) -> None:
    """The removal of an old backup stops (its sweep fails) and the look at the remnant is refused: the whole backup
    names the remnant once, and says nothing of a refused look (it was not looked at again)."""
    local = db / "local"
    (local / OLD).mkdir(parents=True)
    (local / OLD / "manifest.json").write_text(json.dumps({"ok": True, "kind": "manual"}), encoding="utf-8")
    real_rmtree, real_is_dir = backup.shutil.rmtree, Path.is_dir

    def rmtree(path, *args, **kwargs):
        if Path(path).name == LEFT:
            raise PermissionError(errno.EACCES, "invented: a file is open", str(path))
        return real_rmtree(path, *args, **kwargs)

    def is_dir(self):
        if self.name == LEFT:
            raise PermissionError(errno.EACCES, "invented: the look was refused", str(self))
        return real_is_dir(self)

    with monkeypatch.context() as scoped:
        scoped.setattr(backup.shutil, "rmtree", rmtree)
        scoped.setattr(Path, "is_dir", is_dir)
        with caplog.at_level(logging.WARNING, logger="jav.runtime.backup"):
            m = backup.backup(out_root=local, keep=1)
    assert m["ok"] and m["removed"] == [OLD] and m["not_removed"] == [LEFT]  # what the command and the service say
    assert f"the leftover {local / LEFT} could not be removed yet" in caplog.text
    assert "could not be looked at" not in caplog.text
