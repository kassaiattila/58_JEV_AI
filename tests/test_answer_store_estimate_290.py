"""290: the free estimate (`measure --estimate`) reuses a GPT answer kept in the answer folder of the `--cache-dir` it
reads, as the paid round would, and keeps none of its own stand-in answers there (they are no answers).

Invented golden sets and stand-ins only (the estimate's own tests: tests/test_measure_estimate_288.py); offline.
"""

from __future__ import annotations

import json

from jav.core import answer_store, calls, config
from jav.evals.measure_estimate import estimate_round
from tests.test_measure_estimate_288 import Answer, _set, work  # noqa: F401 - the fixture


def _question(prompt: str) -> str:
    """The question's fingerprint as the shared GPT answer function makes it for the invented set (`gpt_answer.ask`)."""
    return calls.answer_key("openai", config.OPENAI_MODEL, "Read the invented note.",
                            json.dumps(Answer.model_json_schema()), json.dumps(config.OPENAI_SETTINGS, sort_keys=True),
                            "300", prompt)


def test_a_round_keeps_no_stand_in_answer(work) -> None:  # noqa: F811
    source, cache, out = work
    first = estimate_round([_set("rules:invented", jev_states=[], gpt_prompts=["note one", "note two"])],
                           store_path=source, cache_dir=cache, out=out)["sets"][0]["gpt"]
    assert (first["live"], first["reused"]) == (2, 0)
    assert not (cache / "answers").exists() and not (config.CACHE_DIR / "answers").exists()  # nothing kept anywhere


def test_a_round_reuses_an_answer_kept_in_the_named_folder(work) -> None:  # noqa: F811
    source, cache, out = work
    answer = {"output": {"number": "A-1", "amount": 1.0, "kind": "invented", "lines": ["one"]}}
    with answer_store.use_root(cache):
        assert answer_store.save("openai", _question("note one"), {"response": answer}, model="gpt-test-2026",
                                 asked_at=None) == answer_store.KEPT
    assert answer_store.load("openai", _question("note one")) is None  # the default folder holds nothing
    again = estimate_round([_set("rules:invented", jev_states=[], gpt_prompts=["note one", "note two"])],
                           store_path=source, cache_dir=cache, out=out)["sets"][0]["gpt"]
    assert (again["live"], again["reused"]) == (1, 1)  # the named folder's kept answer is reused
