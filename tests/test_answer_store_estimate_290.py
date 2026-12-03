"""290: the free estimate (`measure --estimate`) reuses a GPT answer kept in the answer folder of the `--cache-dir` it
reads, as the paid round would, and keeps none of its own stand-in answers there (they are no answers).

Invented golden sets and stand-ins only (the estimate's own tests: tests/test_measure_estimate_288.py); offline.
"""

from __future__ import annotations

from jav.core import answer_store, config
from jav.evals.measure_estimate import estimate_round
from tests.test_measure_estimate_288 import _set, work  # noqa: F401 - the fixture


def test_a_round_reuses_a_kept_answer_and_keeps_no_stand_in_answer(work, monkeypatch) -> None:  # noqa: F811
    source, cache, out = work
    offered: list[tuple] = []
    real_save = answer_store.save

    def spy(provider, request_hash, answer, *, model):
        offered.append((provider, request_hash, answer, model))
        return real_save(provider, request_hash, answer, model=model)

    monkeypatch.setattr(answer_store, "save", spy)
    first = estimate_round([_set("rules:invented", jev_states=[], gpt_prompts=["note one", "note two"])],
                           store_path=source, cache_dir=cache, out=out)["sets"][0]["gpt"]
    assert (first["live"], first["reused"]) == (2, 0) and len(offered) == 2
    assert not (cache / "answers").exists() and not (config.CACHE_DIR / "answers").exists()  # nothing kept
    provider, key, answer, model = offered[0]  # the first note's question, as a paid round asked it
    with answer_store.use_root(cache):
        assert real_save(provider, key, answer, model=model)
    again = estimate_round([_set("rules:invented", jev_states=[], gpt_prompts=["note one", "note two"])],
                           store_path=source, cache_dir=cache, out=out.with_name("out-2"))["sets"][0]["gpt"]
    assert (again["live"], again["reused"]) == (1, 1)  # the kept answer of the named folder is reused
