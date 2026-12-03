"""290: `answers-save` keeps the GPT answers in the call logs of the stores given in the answer folder (only reading
the stores), so that a measurement made on a store copy before this release is not lost to the free end-to-end check.

Invented stores and stand-in calls only; every test has its own temporary answer folder (tests/conftest.py).
"""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from jav.cli import main
from jav.core import answer_store, calls, store

GPT_KEY = calls.answer_key("openai", "gpt-test", "instructions", "invented document")
OTHER_KEY = calls.answer_key("openai", "gpt-test", "instructions", "another invented document")


def _store_with_answers(path: Path, *answers: tuple[str, str, str]) -> Path:
    """A store whose call log holds (provider, request hash, value) answers, asked with the answer folder off."""
    with store.use_store(path), answer_store.not_saved(), calls.use_run(budget_scope=None):
        for n, (provider, key, value) in enumerate(answers):
            calls.invoke(run_id=f"run-{n}", step_id=f"{provider}:q:{n}", provider=provider, model="gpt-test",
                         max_cost_usd=Decimal("0.05"), request_hash=key, reusable=True,
                         fn=lambda value=value: calls.Outcome(response={"value": value}, model="gpt-test-2026",
                                                              cost_usd=Decimal("0.01")))
    return path


def _kept(key: str) -> dict | None:
    found = answer_store.load("openai", key)
    return None if found is None else found["answer"]["response"]


def test_the_gpt_answers_of_a_store_are_kept_and_the_store_is_only_read(tmp_path) -> None:
    copy = _store_with_answers(tmp_path / "runs" / "measure" / "jav-copy.sqlite",
                               ("openai", GPT_KEY, "first"), ("openai", OTHER_KEY, "second"),
                               ("jev", calls.answer_key("jev", "m", "q"), "a judgement"))
    before = copy.read_bytes()
    out = answer_store.import_stores([tmp_path / "runs"])
    assert (out["stores_read"], out["kept"], out["already_kept"]) == (1, 2, 0)
    assert _kept(GPT_KEY) == {"value": "first"} and _kept(OTHER_KEY) == {"value": "second"}
    assert answer_store.load("jev", calls.answer_key("jev", "m", "q")) is None  # JEV keeps its own cache
    assert copy.read_bytes() == before  # only read
    again = answer_store.import_stores([copy])
    assert (again["kept"], again["already_kept"]) == (0, 2)


def test_backups_estimates_and_files_that_are_no_store_are_left_out_and_named(tmp_path) -> None:
    _store_with_answers(tmp_path / "store" / "backups" / "20261203-051157" / "jav.sqlite", ("openai", GPT_KEY, "backup"))
    _store_with_answers(tmp_path / "runs" / "20261203_051654_measure_estimate" / "estimate-store.sqlite",
                        ("openai", GPT_KEY, "a stand-in"))
    with closing(sqlite3.connect(str(tmp_path / "runs" / "other.sqlite"))) as c:
        c.execute("CREATE TABLE notes (text TEXT)")
    out = answer_store.import_stores([tmp_path / "store", tmp_path / "runs", tmp_path / "no-such-folder"])
    assert (out["stores_read"], out["kept"], out["backups_left_out"], out["estimates_left_out"]) == (0, 0, 1, 1)
    assert any(s.endswith("no-such-folder: no such file or folder") for s in out["skipped"])
    assert any("other.sqlite: no call log" in s for s in out["skipped"])
    assert _kept(GPT_KEY) is None


def test_an_answer_kept_already_is_not_overwritten(tmp_path) -> None:
    answer_store.save("openai", GPT_KEY, {"response": {"value": "kept first"}}, model="gpt-test-2026")
    out = answer_store.import_stores([_store_with_answers(tmp_path / "copy.sqlite", ("openai", GPT_KEY, "later"))])
    assert (out["kept"], out["already_kept"]) == (0, 1) and _kept(GPT_KEY) == {"value": "kept first"}


def test_a_failed_or_reused_free_call_brings_nothing_new(tmp_path) -> None:
    path = tmp_path / "copy.sqlite"
    with store.use_store(path), answer_store.not_saved(), calls.use_run(budget_scope=None):
        def broken():
            raise RuntimeError("invented failure that never reached the provider")
        with pytest.raises(RuntimeError):
            calls.invoke(run_id="run-f", step_id="openai:q:f", provider="openai", model="gpt-test",
                         max_cost_usd=Decimal("0.05"), request_hash=GPT_KEY, reusable=True, fn=broken)
    out = answer_store.import_stores([path])
    assert (out["stores_read"], out["kept"]) == (1, 0)


def test_the_command_says_what_it_kept_and_fails_when_it_read_nothing(tmp_path, capsys) -> None:
    copy = _store_with_answers(tmp_path / "copy.sqlite", ("openai", GPT_KEY, "first"))
    assert main(["answers-save", str(copy)]) == 0
    text = capsys.readouterr().out
    assert "Stores read: 1; answers kept: 1 (already kept: 0)" in text and "estimate stores left out" in text
    assert main(["answers-save", str(tmp_path / "no-such-store.sqlite")]) == 1
    assert "no such file or folder" in capsys.readouterr().out
    assert main(["answers-save", str(copy), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["already_kept"] == 1


def test_only_a_succeeded_call_s_answer_is_brought_in(tmp_path) -> None:
    path = _store_with_answers(tmp_path / "copy.sqlite", ("openai", GPT_KEY, "first"), ("openai", OTHER_KEY, "second"))
    with closing(sqlite3.connect(str(path))) as c, c:  # a call whose answer was saved but which never closed (066)
        c.execute("UPDATE invocations SET status='uncertain' WHERE request_hash=?", (OTHER_KEY,))
    out = answer_store.import_stores([path])
    assert out["kept"] == 1 and _kept(GPT_KEY) == {"value": "first"} and _kept(OTHER_KEY) is None

