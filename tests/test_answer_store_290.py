"""290 (the owner's decision of 2026-12-03): an earlier answer to a reusable question (090: GPT's) is kept in the answer
folder beside JEV's saved answers (`runs/cache/answers/`, which the backup archives), not only in the call log of the
store it was asked on. A run on another store - a measurement's copy, a fresh copy of the work store for the free
end-to-end check - reuses it from there, at no cost, as it would from its own call log.

Stand-in calls only; every test has its own temporary answer folder (tests/conftest.py); no paid call.
"""

import json
import logging
from decimal import Decimal
from pathlib import Path

import pytest

from jav.core import answer_store, calls, config, store

KEY = calls.answer_key("openai", "gpt-test", "instructions", "schema", "invented document text")


def _answer(asked: list[int], value: str = "first"):
    def fn():
        asked.append(1)
        return calls.Outcome(response={"value": value}, model="gpt-test-2026", cost_usd=Decimal("0.01"),
                             input_tokens=10, output_tokens=5)
    return fn


def _ask(run_id: str, asked: list[int], *, key: str = KEY, reusable: bool = True, value: str = "first",
         step: str = "openai:q:1") -> calls.Result:
    return calls.invoke(run_id=run_id, step_id=step, provider="openai", model="gpt-test", max_cost_usd=Decimal("0.05"),
                        request_hash=key, reusable=reusable, fn=_answer(asked, value))


def _saved(key: str = KEY) -> Path:
    return config.CACHE_DIR / "answers" / "openai" / f"{key}.json"


def test_a_reusable_call_s_answer_is_kept_in_the_answer_folder(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", asked)
    kept = json.loads(_saved().read_text(encoding="utf-8"))
    assert kept["provider"] == "openai" and kept["request_hash"] == KEY and kept["model"] == "gpt-test-2026"
    assert kept["answer"]["response"] == {"value": "first"} and kept["answer"]["cost_usd"] == "0.01"


def test_a_call_that_is_not_reusable_or_failed_keeps_nothing(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", asked, reusable=False)

        class Refused(RuntimeError):
            known_outcome = calls.Outcome(response=None, cost_usd=Decimal(0))  # 202: a refusal of certain cost

        def broken():
            raise Refused("invented refusal")

        other = calls.answer_key("openai", "gpt-test", "another document")
        with pytest.raises(Refused):
            calls.invoke(run_id="run-b", step_id="openai:q:2", provider="openai", model="gpt-test",
                         max_cost_usd=Decimal("0.05"), request_hash=other, reusable=True, fn=broken)
    assert not (config.CACHE_DIR / "answers").exists() or not list((config.CACHE_DIR / "answers").rglob("*.json"))


def test_a_run_on_another_store_reuses_the_kept_answer_for_free(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "measurement-copy.sqlite"), calls.use_run(budget_scope=None):
        first = _ask("run-a", asked)
    with store.use_store(tmp_path / "fresh-copy.sqlite"), calls.use_run(budget_scope=None, reuse=True):
        again = _ask("run-b", asked, value="never asked")
        row = calls.journal("run-b")[0]
        ledger = [r for r in store.ledger_for_run("run-b") if r["provider"] == "openai"]
    assert len(asked) == 1 and again.response == first.response == {"value": "first"}
    assert again.replayed and again.reused_from is None
    assert row["status"] == "succeeded" and row["cost_usd"] == "0" and row["note"] == f"{calls.REUSED_NOTE}:saved"
    assert row["model_actual"] == "gpt-test-2026" and calls.is_reused(row["note"])
    assert len(ledger) == 1 and ledger[0]["cached"] == 1 and ledger[0]["cost_usd"] == 0


def test_the_step_replays_the_kept_answer_within_its_run(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", asked)
    with store.use_store(tmp_path / "b.sqlite"), calls.use_run(budget_scope=None, reuse=True):
        _ask("run-b", asked)
        again = _ask("run-b", asked, value="never asked")  # the same step again: its own saved response
    assert len(asked) == 1 and again.response == {"value": "first"} and again.replayed


def test_without_the_run_s_earlier_answers_the_folder_is_not_read(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", asked)
    with store.use_store(tmp_path / "b.sqlite"), calls.use_run(budget_scope=None):  # "always a live call"
        live = _ask("run-b", asked, value="asked again")
    assert len(asked) == 2 and live.response == {"value": "asked again"}


def test_at_the_same_time_the_store_s_own_answer_comes_first_and_the_kept_one_stays(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(calls, "_now", lambda: "2026-12-03T05:00:00+00:00")  # 291: both asked in the same second
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", asked, value="first")
        _ask("run-b", asked, value="second")  # a live run asks again at the same time: the kept answer stays
        with calls.use_run(budget_scope=None, reuse=True):
            own = _ask("run-c", asked, value="never asked")
    assert own.reused_from is not None  # from the store's call log (the latest answer there)
    assert own.response == {"value": "second"}
    assert json.loads(_saved().read_text(encoding="utf-8"))["answer"]["response"] == {"value": "first"}
    assert [f.name for f in _saved().parent.iterdir()] == [_saved().name]  # no temporary file stays behind


def test_an_answer_reused_from_the_call_log_is_kept_too(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"):
        with answer_store.not_saved(), calls.use_run(budget_scope=None):
            _ask("run-a", asked)
        assert not _saved().exists()
        with calls.use_run(budget_scope=None, reuse=True):
            _ask("run-b", asked, value="never asked")  # the store's answer, reused, goes into the folder as well
        first = calls.journal("run-a")[0]
    kept = json.loads(_saved().read_text(encoding="utf-8"))
    assert kept["answer"]["response"] == {"value": "first"} and kept["model"] == "gpt-test-2026"
    assert kept["asked_at"] == first["created_at"]  # 291: when its original call asked it, not when it was reused


def test_a_stand_in_round_keeps_nothing(tmp_path) -> None:
    asked: list[int] = []
    with store.use_store(tmp_path / "a.sqlite"), answer_store.not_saved(), calls.use_run(budget_scope=None):
        _ask("run-a", asked)
    assert not _saved().exists()


def test_a_folder_that_cannot_be_written_never_fails_the_call(tmp_path, caplog) -> None:
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the answer folder should be", encoding="utf-8")
    asked: list[int] = []
    with answer_store.use_root(blocked), store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        with caplog.at_level(logging.WARNING, logger="jav.core.answer_store"):
            done = _ask("run-a", asked)
    assert done.response == {"value": "first"} and len(asked) == 1
    assert any("could not be kept" in r.getMessage() for r in caplog.records)


def test_another_root_is_read_and_written_in_its_scope(tmp_path) -> None:
    root = tmp_path / "main-folder-cache"
    asked: list[int] = []
    with answer_store.use_root(root), store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        _ask("run-a", asked)
    assert (root / "answers" / "openai" / f"{KEY}.json").is_file() and not _saved().exists()
    assert answer_store.load("openai", KEY) is None  # outside the scope: the default folder
    with answer_store.use_root(root):
        assert answer_store.load("openai", KEY)["answer"]["response"] == {"value": "first"}


@pytest.mark.parametrize(("provider", "key"), [("openai", "../../escape"), ("open/ai", KEY), ("openai", "abc")])
def test_a_name_that_is_no_provider_or_answer_key_is_never_a_path(provider, key) -> None:
    assert answer_store.save(provider, key, {"response": 1}, model="m", asked_at=None) == answer_store.SKIPPED
    assert answer_store.load(provider, key) is None


def test_a_damaged_kept_answer_is_not_used_and_the_next_answer_replaces_it(caplog) -> None:
    _saved().parent.mkdir(parents=True, exist_ok=True)
    _saved().write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert answer_store.load("openai", KEY) is None
    assert any("is not used" in r.getMessage() for r in caplog.records)
    assert answer_store.save("openai", KEY, {"response": {"value": "new"}}, model="gpt-test-2026",
                             asked_at=None) == answer_store.REPLACED
    assert answer_store.load("openai", KEY)["answer"]["response"] == {"value": "new"}


@pytest.mark.parametrize("kept", [
    {"provider": "openai", "request_hash": "OTHER", "answer": {"response": 1}},  # another question's name
    {"provider": "jev", "request_hash": KEY, "answer": {"response": 1}},  # another provider's
    {"provider": "openai", "request_hash": KEY, "answer": [1]},  # no answer
    {"provider": "openai", "request_hash": KEY, "answer": {"output": 1}},  # no response in it
], ids=["question", "provider", "answer", "response"])
def test_a_kept_file_that_is_not_its_question_s_answer_is_not_used(kept, caplog) -> None:
    _saved().parent.mkdir(parents=True, exist_ok=True)
    _saved().write_text(json.dumps(kept), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="jav.core.answer_store"):
        assert answer_store.load("openai", KEY) is None
    assert any("is not used" in r.getMessage() for r in caplog.records)


def test_a_kept_value_json_cannot_carry_is_refused_not_a_failed_call(tmp_path) -> None:
    _saved().parent.mkdir(parents=True, exist_ok=True)
    _saved().write_text('{"provider": "openai", "request_hash": "%s", "answer": {"response": {"v": NaN}}}' % KEY,
                        encoding="utf-8")
    assert answer_store.load("openai", KEY) is None
    asked: list[int] = []
    with store.use_store(tmp_path / "b.sqlite"), calls.use_run(budget_scope=None, reuse=True):
        live = _ask("run-b", asked, value="asked")  # asked again instead of failing on the kept file
    assert len(asked) == 1 and live.response == {"value": "asked"}


def test_an_answer_settled_by_hand_meanwhile_is_not_kept(tmp_path) -> None:
    def answered_after_it_was_settled_by_hand() -> calls.Outcome:
        with store.connect() as c:  # settled by hand as failed while it waited (`calls-resolve`, 090 N03)
            c.execute("UPDATE invocations SET status='failed', cost_usd='0', cost_known=1 WHERE run_id='run-a'")
        return calls.Outcome(response={"value": "late"}, model="gpt-test-2026", cost_usd=Decimal("0.01"))

    with store.use_store(tmp_path / "a.sqlite"), calls.use_run(budget_scope=None):
        calls.invoke(run_id="run-a", step_id="openai:q:1", provider="openai", model="gpt-test",
                     max_cost_usd=Decimal("0.05"), request_hash=KEY, reusable=True,
                     fn=answered_after_it_was_settled_by_hand)
    assert not _saved().exists()


def test_a_question_whose_answer_is_kept_counts_as_answered(tmp_path) -> None:
    with store.use_store(tmp_path / "fresh.sqlite"):
        assert not calls.answered("openai", KEY)
        answer_store.save("openai", KEY, {"response": {"value": "first"}}, model="gpt-test-2026", asked_at=None)
        assert calls.answered("openai", KEY)  # a source in several parts is not refused for it (265 AI-01)
