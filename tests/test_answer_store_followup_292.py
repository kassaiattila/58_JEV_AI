"""292: the 291 review's smaller findings on the answer folder (`jav/core/answer_store.py`, `calls._reuse_earlier`).

A live answer is asked when its call is reserved; a note naming no earlier call never holds the reuse up; a file kept
by v1.90.0 (without a time) gives way to the store's own timed answer and is replaced; the replay's digest changes
when an answer is replaced; stamps with and without an offset compare as moments; and a kept file that cannot be read
for a moment is never replaced unseen.

Stand-in calls and invented stores only; every test has its own temporary answer folder (tests/conftest.py).
"""

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from jav.core import answer_store, calls, clock, store
from jav.evals import before_after_replay

KEY = calls.answer_key("openai", "gpt-test", "instructions", "schema", "invented document text")
RESERVED, ANSWERED = "2026-12-03T05:00:00+00:00", "2026-12-03T05:00:40+00:00"


@pytest.fixture
def at(monkeypatch):
    def set_clock(stamp: str) -> None:
        monkeypatch.setattr(calls, "_now", lambda: stamp)
    return set_clock


def _ask(run_id: str, value: str, *, then=None) -> calls.Result:
    def fn() -> calls.Outcome:
        if then is not None:
            then()
        return calls.Outcome(response={"value": value}, model="gpt-test-2026", cost_usd=Decimal("0.01"))
    return calls.invoke(run_id=run_id, step_id="openai:q:1", provider="openai", model="gpt-test",
                        max_cost_usd=Decimal("0.05"), request_hash=KEY, reusable=True, fn=fn)


def _kept_file() -> Path:
    return answer_store.folder() / "openai" / f"{KEY}.json"


def test_a_live_answer_is_asked_when_its_call_was_reserved(tmp_path, at) -> None:
    at(RESERVED)
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", "slow", then=lambda: at(ANSWERED))  # the answer comes 40 seconds later
        row = calls.journal("run-a")[0]
    assert row["created_at"] == RESERVED and answer_store.load("openai", KEY)["asked_at"] == RESERVED


@pytest.mark.parametrize("names", ["itself", "a-later-row"])
def test_a_note_naming_no_earlier_call_never_holds_the_reuse_up(names, tmp_path) -> None:
    path = tmp_path / "a.sqlite"
    other = calls.answer_key("openai", "gpt-test", "another invented document")
    with store.use_store(path), answer_store.not_saved(), calls.use_run(budget_scope=None):
        _ask("run-a", "first")
        calls.invoke(run_id="run-x", step_id="openai:q:x", provider="openai", model="gpt-test",
                     max_cost_usd=Decimal("0.05"), request_hash=other, reusable=True,
                     fn=lambda: calls.Outcome(response={"value": "another question"}, cost_usd=Decimal("0.01")))
    with closing(sqlite3.connect(str(path))) as c, c:  # an edited store: the row's note names itself, or a later row
        (row,) = c.execute("SELECT id FROM invocations WHERE run_id='run-a'").fetchone()
        (later,) = c.execute("SELECT id FROM invocations WHERE run_id='run-x'").fetchone()  # it exists
        c.execute("UPDATE invocations SET note=? WHERE id=?",
                  (f"{calls.REUSED_NOTE}:{row if names == 'itself' else later}", row))
    with store.use_store(path), calls.use_run(budget_scope=None, reuse=True):
        again = _ask("run-b", "never asked")
    assert again.response == {"value": "first"} and again.reused_from == row
    assert answer_store.load("openai", KEY)["asked_at"] is None  # its time is unknown: it only filled an empty place


def test_a_file_kept_by_v1_90_0_gives_way_to_the_store_s_timed_answer(tmp_path, at) -> None:
    path = tmp_path / "a.sqlite"
    at(RESERVED)
    with store.use_store(path), answer_store.not_saved(), calls.use_run(budget_scope=None):
        _ask("run-a", "from the log")
    _kept_file().parent.mkdir(parents=True, exist_ok=True)
    _kept_file().write_text(json.dumps({"provider": "openai", "request_hash": KEY, "model": "gpt-test-2026",
                                        "saved_at": ANSWERED, "answer": {"response": {"value": "kept by v1.90.0"}}}),
                            encoding="utf-8")
    with store.use_store(path), calls.use_run(budget_scope=None, reuse=True):
        again = _ask("run-b", "never asked")
        original = calls.journal("run-a")[0]["id"]
    assert again.response == {"value": "from the log"} and again.reused_from == original
    kept = answer_store.load("openai", KEY)
    assert kept["answer"]["response"] == {"value": "from the log"} and kept["asked_at"] == RESERVED


def test_the_replay_s_digest_changes_when_an_answer_is_replaced(tmp_path) -> None:
    folder = tmp_path / "answers" / "openai"
    folder.mkdir(parents=True)
    (folder / ("a" * 64 + ".json")).write_text('{"answer": 1}', encoding="utf-8")
    before = before_after_replay._kept_answer_facts(folder)
    (folder / ("a" * 64 + ".json")).write_text('{"answer": "a later one"}', encoding="utf-8")
    after = before_after_replay._kept_answer_facts(folder)
    assert before["answers"] == after["answers"] == 1 and before["digest"] != after["digest"]


def test_stamps_with_and_without_an_offset_compare_as_moments() -> None:
    assert clock.parse_stamp("2026-12-03T05:02:00") == datetime(2026, 12, 3, 5, 2, tzinfo=timezone.utc)
    assert clock.parse_stamp("2026-12-03T06:02:00+01:00") == clock.parse_stamp("2026-12-03T05:02:00")

    def save(value: str, asked_at: str) -> str:
        return answer_store.save("openai", KEY, {"response": {"value": value}}, model=None, asked_at=asked_at)

    assert save("no offset", "2026-12-03T05:02:00") == answer_store.KEPT
    assert save("the same moment", "2026-12-03T06:02:00+01:00") == answer_store.NEWER
    assert save("a second later", "2026-12-03T05:02:01+00:00") == answer_store.REPLACED


def test_a_kept_file_that_cannot_be_read_for_a_moment_is_never_replaced(monkeypatch, caplog) -> None:
    assert answer_store.save("openai", KEY, {"response": {"value": "kept"}}, model=None,
                             asked_at=RESERVED) == answer_store.KEPT
    before = _kept_file().read_bytes()
    held = _kept_file()

    def denied(original):
        def read(self, *args, **kwargs):
            if self == held:
                raise PermissionError("invented: held by another process")
            return original(self, *args, **kwargs)
        return read

    monkeypatch.setattr(Path, "read_text", denied(Path.read_text))
    monkeypatch.setattr(Path, "read_bytes", denied(Path.read_bytes))
    with caplog.at_level(logging.WARNING, logger="jav.core.answer_store"):
        saved = answer_store.save("openai", KEY, {"response": {"value": "later"}}, model=None, asked_at=ANSWERED)
    monkeypatch.undo()
    assert saved == answer_store.FAILED and held.read_bytes() == before
    assert any("cannot be read now" in r.getMessage() and "is not replaced" in r.getMessage() for r in caplog.records)


def test_a_kept_file_gone_between_the_look_and_the_read_is_written(monkeypatch) -> None:
    assert answer_store.save("openai", KEY, {"response": {"value": "kept"}}, model=None,
                             asked_at=RESERVED) == answer_store.KEPT
    read_text = Path.read_text

    def removed_meanwhile(self, *args, **kwargs):
        if self == _kept_file() and self.exists():
            self.unlink()  # another process removed it after the look
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", removed_meanwhile)
    saved = answer_store.save("openai", KEY, {"response": {"value": "later"}}, model=None, asked_at=ANSWERED)
    monkeypatch.undo()
    assert saved == answer_store.REPLACED
    assert answer_store.load("openai", KEY)["answer"]["response"] == {"value": "later"}


def test_a_kept_file_that_is_no_text_is_replaced_as_damaged() -> None:
    _kept_file().parent.mkdir(parents=True, exist_ok=True)
    _kept_file().write_bytes(b"\xff\xfe{")  # bytes that are no UTF-8 text
    saved = answer_store.save("openai", KEY, {"response": {"value": "new"}}, model=None, asked_at=RESERVED)
    assert saved == answer_store.REPLACED
    assert answer_store.load("openai", KEY)["answer"]["response"] == {"value": "new"}


@pytest.mark.parametrize("content", [
    {"provider": "openai", "request_hash": "0" * 64, "asked_at": "2099-01-01T00:00:00+00:00",
     "answer": {"response": {"value": "another question's"}}},  # a later time, but not this question's answer
    [1, 2],  # JSON, but no kept answer at all
], ids=["another-question", "a-list"])
def test_a_kept_file_that_is_no_sound_answer_is_replaced_when_an_answer_is_kept(content) -> None:
    _kept_file().parent.mkdir(parents=True, exist_ok=True)
    _kept_file().write_text(json.dumps(content), encoding="utf-8")
    saved = answer_store.save("openai", KEY, {"response": {"value": "new"}}, model=None, asked_at=RESERVED)
    assert saved == answer_store.REPLACED
    assert answer_store.load("openai", KEY)["answer"]["response"] == {"value": "new"}
