"""291: the answer folder keeps the latest asked answer to a question, as the call log reuses its latest one (090).

v1.90.0 kept the first answer it was given, and `answers-save` reads the stores in name order, so an answer asked on
2026-11-01 stayed in the folder although a measurement asked the same question again on 2026-12-03, and the free
end-to-end check scored five sets otherwise than the measurement. Now a kept answer names when its original call asked
it; one asked later replaces it, whatever order the stores are read in, and the call log takes the later of its own
latest answer and the kept one. Also here: an answer that is no call-log response is never kept, a file kept by another
process meanwhile is compared rather than counted as a failure, and the smaller findings of the 290 review.

Stand-in calls and invented stores only; every test has its own temporary answer folder (tests/conftest.py).
"""

import json
import logging
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from jav.cli import main
from jav.core import answer_store, calls, jsonfile, store, store_copies

KEY = calls.answer_key("openai", "gpt-test", "instructions", "schema", "invented document text")
NOVEMBER, DECEMBER = "2026-11-01T17:19:00+00:00", "2026-12-03T05:02:00+00:00"


@pytest.fixture
def clock(monkeypatch):
    """Sets the time the call log stamps its rows with (`calls._now`)."""
    def at(stamp: str) -> None:
        monkeypatch.setattr(calls, "_now", lambda: stamp)
    return at


def _ask(run_id: str, value: str, asked: list[int] | None = None, *, key: str = KEY) -> calls.Result:
    def fn() -> calls.Outcome:
        if asked is not None:
            asked.append(1)
        return calls.Outcome(response={"value": value}, model="gpt-test-2026", cost_usd=Decimal("0.01"))
    return calls.invoke(run_id=run_id, step_id="openai:q:1", provider="openai", model="gpt-test",
                        max_cost_usd=Decimal("0.05"), request_hash=key, reusable=True, fn=fn)


def _store_asked(path: Path, value: str, *, key: str = KEY) -> Path:
    """A store whose call log holds one answer, asked with the answer folder off (a measurement before 290)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with store.use_store(path), answer_store.not_saved(), calls.use_run(budget_scope=None):
        _ask(f"run-{value}", value, key=key)
    return path


def _kept(key: str = KEY):
    found = answer_store.load("openai", key)
    return None if found is None else found["answer"]["response"]


def _write_kept(record: dict) -> None:
    path = answer_store.folder() / "openai" / f"{KEY}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_an_answer_asked_later_replaces_the_kept_one_and_wins_over_an_older_one_of_the_log(tmp_path, clock) -> None:
    asked: list[int] = []
    clock(NOVEMBER)
    with store.use_store(tmp_path / "work.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", "november", asked)
    clock(DECEMBER)
    with store.use_store(tmp_path / "measure-copy.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-b", "december", asked)  # a paid round asks the question again
    kept = answer_store.load("openai", KEY)
    assert kept["answer"]["response"] == {"value": "december"} and kept["asked_at"] == DECEMBER
    clock("2026-12-03T08:00:00+00:00")
    with store.use_store(tmp_path / "work.sqlite"), calls.use_run(budget_scope=None, reuse=True):
        again = _ask("run-c", "never asked", asked)
        row = calls.journal("run-c")[0]
    assert len(asked) == 2 and again.response == {"value": "december"} and again.reused_from is None
    assert row["note"] == f"{calls.REUSED_NOTE}:{calls.SAVED_ORIGIN}" and row["model_actual"] == "gpt-test-2026"
    assert _kept() == {"value": "december"}  # the log's older answer, kept on the way, did not replace it


def test_an_answer_asked_at_the_same_time_or_earlier_never_replaces_the_kept_one() -> None:
    def save(value: str, asked_at: str | None) -> str:
        return answer_store.save("openai", KEY, {"response": {"value": value}}, model="gpt-test-2026", asked_at=asked_at)

    assert save("december", DECEMBER) == answer_store.KEPT
    assert save("same moment", DECEMBER) == answer_store.NEWER
    assert save("november", NOVEMBER) == answer_store.NEWER
    assert save("unknown time", None) == answer_store.NEWER
    assert _kept() == {"value": "december"}
    assert save("later", "2026-12-03T05:02:01+00:00") == answer_store.REPLACED and _kept() == {"value": "later"}
    assert save("the same moment in another zone", "2026-12-03T06:02:01+01:00") == answer_store.NEWER


def test_the_import_keeps_the_latest_answer_whatever_order_the_stores_are_read_in(tmp_path, clock) -> None:
    clock(NOVEMBER)  # the case of 2026-12-03: the older store comes first in name order
    older = _store_asked(tmp_path / "runs" / "decisions_m4_274" / "measure.sqlite", "november")
    clock(DECEMBER)
    newer = _store_asked(tmp_path / "runs" / "measure-289" / "jav-copy.sqlite", "december")
    out = answer_store.import_stores([tmp_path / "runs"])
    assert (out["stores_read"], out["kept"], out["replaced"]) == (2, 1, 1) and _kept() == {"value": "december"}
    for order in ([older, newer], [newer, older]):
        shutil.rmtree(answer_store.folder())
        answer_store.import_stores(order)
        assert _kept() == {"value": "december"} and answer_store.load("openai", KEY)["asked_at"] == DECEMBER


def test_a_file_kept_before_291_counts_as_the_oldest() -> None:
    _write_kept({"provider": "openai", "request_hash": KEY, "model": "gpt-test-2026", "saved_at": DECEMBER,
                 "answer": {"response": {"value": "kept by v1.90.0"}}})
    assert _kept() == {"value": "kept by v1.90.0"} and answer_store.asked(answer_store.load("openai", KEY)) is None
    unknown = answer_store.save("openai", KEY, {"response": {"value": "also unknown"}}, model=None, asked_at=None)
    assert unknown == answer_store.NEWER and _kept() == {"value": "kept by v1.90.0"}
    timed = answer_store.save("openai", KEY, {"response": {"value": "timed"}}, model=None, asked_at=NOVEMBER)
    assert timed == answer_store.REPLACED and _kept() == {"value": "timed"}


def test_an_answer_the_log_copied_counts_as_asked_when_its_original_call_asked_it(tmp_path, clock) -> None:
    with store.use_store(tmp_path / "a.sqlite"):
        clock("2026-12-01T10:00:00+00:00")
        with answer_store.not_saved(), calls.use_run(budget_scope=None):
            _ask("run-a", "first")
        clock("2026-12-03T10:00:00+00:00")
        with answer_store.not_saved(), calls.use_run(budget_scope=None, reuse=True):
            _ask("run-b", "never asked")  # copies run-a's answer
            _ask("run-c", "never asked")  # copies run-b's copy: two steps back to the original
        answer_store.save("openai", KEY, {"response": {"value": "asked between"}}, model="gpt-test-2026",
                          asked_at="2026-12-02T10:00:00+00:00")  # asked on another store after run-a, before the copies
        clock("2026-12-04T10:00:00+00:00")
        with calls.use_run(budget_scope=None, reuse=True):
            again = _ask("run-d", "never asked")
    assert again.response == {"value": "asked between"} and again.reused_from is None
    assert _kept() == {"value": "asked between"}


def test_a_row_the_log_took_from_the_folder_gives_way_to_the_folder_s_later_answer(tmp_path, clock) -> None:
    answer_store.save("openai", KEY, {"response": {"value": "first"}}, model="gpt-test-2026", asked_at=NOVEMBER)
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None, reuse=True):
        clock("2026-12-04T10:00:00+00:00")
        assert _ask("run-a", "never asked").response == {"value": "first"}  # its row: `reused_answer:saved`
        # asked on another store before that row was written, brought into the folder only afterwards
        answer_store.save("openai", KEY, {"response": {"value": "newer"}}, model="gpt-test-2026", asked_at=DECEMBER)
        clock("2026-12-05T10:00:00+00:00")
        assert _ask("run-b", "never asked").response == {"value": "newer"}  # the row's time is no asking time


def test_a_row_from_the_folder_gives_way_to_a_kept_answer_of_unknown_time_too(tmp_path) -> None:
    def kept_before_291(value: str) -> None:
        _write_kept({"provider": "openai", "request_hash": KEY, "model": "gpt-test-2026",
                     "answer": {"response": {"value": value}}})

    kept_before_291("first")
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None, reuse=True):
        assert _ask("run-a", "never asked").response == {"value": "first"}
        kept_before_291("brought in later")  # the folder only ever moves to a later answer
        assert _ask("run-b", "never asked").response == {"value": "brought in later"}


def test_the_command_says_how_many_older_answers_it_replaced(tmp_path, clock, capsys) -> None:
    clock(DECEMBER)
    copy = _store_asked(tmp_path / "copy.sqlite", "december")
    answer_store.save("openai", KEY, {"response": {"value": "november"}}, model="gpt-test-2026", asked_at=NOVEMBER)
    assert main(["answers-save", str(copy)]) == 0
    assert "answers kept: 0 (an older one replaced: 1; already kept, as new or newer: 0;" in capsys.readouterr().out


@pytest.mark.parametrize("answer", [None, [1], {}, {"output": 1}, {"response": float("nan")}],
                         ids=["null", "list", "empty", "no-response", "nan"])
def test_an_answer_that_is_no_call_log_response_is_never_kept(answer, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="jav.core.answer_store"):
        assert answer_store.save("openai", KEY, answer, model="m", asked_at=DECEMBER) == answer_store.UNSOUND
    assert not (answer_store.folder() / "openai" / f"{KEY}.json").exists()
    assert any("is not kept: no call-log response" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(("model", "asked_at"), [(["m"], DECEMBER), ("m", "yesterday"), ("m", "")],
                         ids=["model", "time", "empty-time"])
def test_a_model_or_time_that_is_no_text_is_never_kept(model, asked_at) -> None:
    assert answer_store.save("openai", KEY, {"response": 1}, model=model, asked_at=asked_at) == answer_store.UNSOUND


@pytest.mark.parametrize("fields", [{"model": ["m"]}, {"asked_at": "yesterday"}, {"asked_at": 5}],
                         ids=["model", "time", "number"])
def test_a_kept_file_whose_model_or_time_is_no_text_is_not_used(fields, caplog) -> None:
    _write_kept({"provider": "openai", "request_hash": KEY, "answer": {"response": 1}, **fields})
    with caplog.at_level(logging.WARNING, logger="jav.core.answer_store"):
        assert answer_store.load("openai", KEY) is None
    assert any("is not used" in r.getMessage() for r in caplog.records)


def test_an_unsound_saved_answer_of_a_store_is_named_not_counted_as_kept(tmp_path) -> None:
    other = calls.answer_key("openai", "gpt-test", "another invented document")
    path = _store_asked(tmp_path / "copy.sqlite", "first")
    _store_asked(path, "second", key=other)
    with closing(sqlite3.connect(str(path))) as c, c:  # a damaged source store: JSON, but no call-log response
        (inv,) = c.execute("SELECT id FROM invocations WHERE request_hash=?", (other,)).fetchone()
        c.execute("UPDATE artifacts SET payload='{\"response\": NaN}' WHERE artifact_id=?", (str(inv),))
    out = answer_store.import_stores([path])
    assert (out["kept"], out["not_kept"]) == (1, 0) and _kept(other) is None
    assert any(f"call {inv}: its saved answer is no call-log response" in s for s in out["skipped"])


@pytest.mark.parametrize(("other", "outcome", "value"), [(DECEMBER, answer_store.NEWER, "the other process's"),
                                                          (NOVEMBER, answer_store.REPLACED, "this one")],
                         ids=["later", "earlier"])
def test_a_file_kept_by_another_process_meanwhile_is_compared_not_a_failure(other, outcome, value, monkeypatch) -> None:
    write = jsonfile.write_atomic

    def another_process_first(path, data, *, keep_existing=False):
        if keep_existing and not path.exists():  # another process keeps its answer between the look and the write
            write(path, {**data, "asked_at": other, "answer": {"response": {"value": "the other process's"}}})
        return write(path, data, keep_existing=keep_existing)

    monkeypatch.setattr(jsonfile, "write_atomic", another_process_first)
    saved = answer_store.save("openai", KEY, {"response": {"value": "this one"}}, model="m",
                              asked_at="2026-12-02T10:00:00+00:00")
    assert saved == outcome and _kept() == {"value": value}


def test_a_row_whose_question_is_no_answer_key_is_left_alone(tmp_path, capsys) -> None:
    path = _store_asked(tmp_path / "copy.sqlite", "first")
    with store.use_store(path), answer_store.not_saved(), calls.use_run(budget_scope=None):
        _ask("run-odd", "an older caller's", key="not-an-answer-key")
    assert main(["answers-save", str(path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["kept"], out["not_kept"], out["skipped"]) == (1, 0, [])


def test_the_work_store_s_own_answers_are_brought_in() -> None:
    _store_asked(store.STORE_PATH, "asked on the work store")
    assert main(["answers-save", str(store.STORE_PATH.parent)]) == 0
    assert _kept() == {"value": "asked on the work store"}


def test_a_write_that_fails_leaves_no_temporary_file(tmp_path, monkeypatch) -> None:
    def refused(*_paths):
        raise PermissionError("invented: the file is in use")

    monkeypatch.setattr(os, "replace", refused)
    with pytest.raises(PermissionError):
        jsonfile.write_atomic(tmp_path / "kept.json", {"v": 1})
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("kind", ["measure", "jev"])
def test_an_estimate_s_output_folder_is_named_in_one_place_and_left_out(kind, tmp_path) -> None:
    name = store_copies.estimate_folder(kind, datetime(2026, 12, 3, 5, 16, 54))
    assert name == f"20261203_051654_{kind}_estimate"
    assert store_copies.stand_in(tmp_path / "runs" / name / "any-name.sqlite")


def test_a_row_a_store_took_from_the_folder_is_imported_as_asked_at_an_unknown_time(tmp_path, clock) -> None:
    answer_store.save("openai", KEY, {"response": {"value": "november"}}, model="gpt-test-2026", asked_at=NOVEMBER)
    copy = tmp_path / "copy.sqlite"
    clock("2026-12-05T10:00:00+00:00")
    with store.use_store(copy), answer_store.not_saved(), calls.use_run(budget_scope=None, reuse=True):
        _ask("run-a", "never asked")  # its row, `reused_answer:saved`, is stamped with the time of the copy
    answer_store.save("openai", KEY, {"response": {"value": "december"}}, model="gpt-test-2026", asked_at=DECEMBER)
    out = answer_store.import_stores([copy])
    assert (out["kept"], out["replaced"], out["already_kept"]) == (0, 0, 1) and _kept() == {"value": "december"}
    shutil.rmtree(answer_store.folder())
    assert answer_store.import_stores([copy])["kept"] == 1  # an unknown time still fills an empty place
    assert _kept() == {"value": "november"} and answer_store.load("openai", KEY)["asked_at"] is None


def test_a_copied_answer_whose_original_call_is_gone_counts_as_asked_at_an_unknown_time(tmp_path, clock) -> None:
    path = tmp_path / "copy.sqlite"
    with store.use_store(path):
        clock(NOVEMBER)
        with answer_store.not_saved(), calls.use_run(budget_scope=None):
            _ask("run-a", "first")
        clock("2026-12-05T10:00:00+00:00")
        with answer_store.not_saved(), calls.use_run(budget_scope=None, reuse=True):
            _ask("run-b", "never asked")  # copies run-a's answer
    with closing(sqlite3.connect(str(path))) as c, c:  # the original call is no longer in the log (an edited store)
        (original,) = c.execute("SELECT id FROM invocations WHERE run_id='run-a'").fetchone()
        c.execute("DELETE FROM invocations WHERE id=?", (original,))
        c.execute("DELETE FROM artifacts WHERE artifact_id=?", (str(original),))
    answer_store.save("openai", KEY, {"response": {"value": "december"}}, model="gpt-test-2026", asked_at=DECEMBER)
    assert answer_store.import_stores([path])["already_kept"] == 1 and _kept() == {"value": "december"}
    with store.use_store(path), calls.use_run(budget_scope=None, reuse=True):
        assert _ask("run-c", "never asked").response == {"value": "december"}  # the copy's time is unknown


def test_a_folder_that_cannot_be_looked_at_never_stops_the_log_s_own_answer(tmp_path, monkeypatch, caplog) -> None:
    path = _store_asked(tmp_path / "a.sqlite", "from the log")
    is_file = Path.is_file

    def refused(self):
        if answer_store.FOLDER in self.parts:
            raise PermissionError("invented: access denied")
        return is_file(self)

    monkeypatch.setattr(Path, "is_file", refused)
    with caplog.at_level(logging.WARNING, logger="jav.core.answer_store"):
        with store.use_store(path), calls.use_run(budget_scope=None, reuse=True):
            again = _ask("run-b", "never asked")
    assert again.response == {"value": "from the log"} and again.reused_from is not None
    assert any("cannot be looked at" in r.getMessage() for r in caplog.records)
