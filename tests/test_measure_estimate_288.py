"""288 (S2): the free estimate of a paid measurement round (`jav/evals/measure_estimate.py`, `measure --estimate`).

Invented golden sets ask GPT through the shared answer function and JEV through the scoped adapter, as a set's own
measurement does; the estimate counts what a paid round would send, sends nothing, and leaves the store and the
answer cache as they were. Offline: the stand-ins answer every live call.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel, Field
from typesafe_sdk import Noul, SystemOneResponse

from jav.ai import gpt_answer, jev
from jav.ai.jev import JevAdapter
from jav.cli import main
from jav.core import calls, config, store
from jav.evals import goldens, measure_estimate
from jav.evals.measure_estimate import EstimateRefused, estimate_round, family, plain

ROOT = Path(__file__).resolve().parents[1]
MODEL = "jev-1.14.0"


class Answer(BaseModel):
    number: str | None
    amount: float | None
    kind: str
    lines: list[str]


class _SeedClient:
    def system_one(self, *, state, questions, model):
        return SystemOneResponse.model_validate({"model": MODEL, "usage": {"input_tokens": 100, "output_tokens": 1},
                                                 "answers": {k: {"type": "noul", "noul": 0.9} for k in questions}})


NOUL = {"there": Noul(instructions="Is the invented number there?")}
SEEN: dict[str, object] = {}


def _set(key: str, *, jev_states: list[dict], gpt_prompts: list[str], engines=("jev",), fail: bool = False) -> goldens.Golden:
    def measure(options: goldens.Options) -> goldens.Outcome:
        from jav.evals import evals_quotes

        SEEN["keys"] = [k for k in measure_estimate.KEY_VARS if k in os.environ]
        SEEN["raw_runs"] = evals_quotes.RUNS_DIR
        if fail:
            raise ValueError("the invented set broke")
        limits = {"openai": options.budget_usd, "jev": options.jev_budget_usd}
        with calls.measurement(f"measure-test-{key}", limits, reuse=True) as scope:
            for prompt in gpt_prompts:
                gpt_answer.ask("est_site", prompt, Answer, instructions="Read the invented note.", max_output_tokens=300,
                               run_id=scope)
            for state in jev_states:
                jev.get_adapter().ask("est-q", state, NOUL, run_id=scope)
        return goldens.Outcome(cases=len(jev_states) + len(gpt_prompts), answered=1)

    return goldens.Golden(key=key, layer="rules", owner="rule_proposal", what="an invented set", engines=engines,
                          count=lambda: 1, measure=measure, module=__name__)


@pytest.fixture()
def work(tmp_path, monkeypatch):
    source = tmp_path / "work.sqlite"
    with store.use_store(source), store.connect():
        pass  # the store's tables, empty
    cache = tmp_path / "cache"
    JevAdapter(client=_SeedClient(), cache_dir=cache, model=MODEL).ask("est-q", {"text": "seeded"}, NOUL)
    (cache / "_model_versions.json").write_text(json.dumps({config.JEV_MODEL: {"model": MODEL}}), encoding="utf-8")
    monkeypatch.setenv(config.OPENAI_KEY_ENV_VAR, "sk-invented")
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    return source, cache, tmp_path / "out"


def _invocations(path: Path) -> int:
    with sqlite3.connect(str(path)) as c:
        return c.execute("SELECT count(*) FROM invocations").fetchone()[0]


def test_a_round_counts_what_a_paid_round_would_send_and_sends_nothing(work) -> None:
    source, cache, out = work
    cached_files = sorted(p.name for p in cache.iterdir())
    s = _set("rules:invented", jev_states=[{"text": "seeded"}, {"text": "new"}], gpt_prompts=["note one", "note one", "two"])
    result = estimate_round([s], store_path=source, cache_dir=cache, out=out)
    (row,) = result["sets"]
    assert row["key"] == "rules:invented" and row["cases"] == 5 and row["error"] is None
    assert (row["jev"]["requests"], row["jev"]["cached"], row["jev"]["live"]) == (2, 1, 1)
    g = row["gpt"]
    assert (g["live"], g["reused"]) == (2, 1)  # the repeated note is an earlier answer, as the paid round reuses it
    assert g["live_chars"] >= 2 * len("Read the invented note.") and Decimal(0) < g["expected_usd"] <= g["upper_usd"]
    assert g["max_reserve_usd"] > 0 and g["without_history"] == ["openai:est_site"]
    assert row["suggested"]["openai_usd"] == (g["upper_usd"] + g["max_reserve_usd"]).quantize(Decimal("0.01"), "ROUND_CEILING")
    assert SEEN["keys"] == []  # withheld while the round ran
    assert SEEN["raw_runs"] == out  # a set's raw files go into the estimate's folder
    assert os.environ[config.OPENAI_KEY_ENV_VAR] == "sk-invented"  # and back after it
    assert sorted(p.name for p in cache.iterdir()) == cached_files  # the cache is only read
    assert _invocations(source) == 0  # the store estimated from is untouched
    assert not (out / measure_estimate.STORE_COPY).exists()  # its copy is removed
    assert sorted(p.name for p in out.iterdir() if p.suffix != ".jsonl") == ["estimate.json", "estimate.log", "estimate.md"]
    saved = json.loads((out / "estimate.json").read_text(encoding="utf-8"))
    assert saved["head"]["measurement"] is False and saved["head"]["jev_model"] == MODEL
    assert "| rules:invented | 5 | 1 / 2 |" in (out / "estimate.md").read_text(encoding="utf-8")
    assert measure_estimate.WITHHELD_NOTE in (out / "estimate.log").read_text(encoding="utf-8")
    assert not list((config.RUNS_DIR).glob("*_measure.jsonl")) if config.RUNS_DIR.is_dir() else True  # no receipt


def test_the_history_of_a_kind_of_call_prices_its_output(work) -> None:
    source, cache, out = work
    with store.use_store(source), store.connect() as c:
        for n, (site, tokens) in enumerate((("est_site", 100), ("est_site", 300), ("other_site", 2000))):
            c.execute("INSERT INTO invocations (run_id, step_id, attempt, provider, status, max_cost_usd, output_tokens, "
                      "created_at) VALUES (?, ?, 1, 'openai', 'succeeded', '0.1', ?, '2026-12-02T00:00:00Z')",
                      ("r", f"openai:{site}:{'a' * 15}{n}", tokens))  # another kind's longer answers do not count
    s = _set("rules:invented", jev_states=[], gpt_prompts=["note"])
    g = estimate_round([s], store_path=source, cache_dir=cache, out=out)["sets"][0]["gpt"]
    price_in, price_out = (Decimal(str(p)) / Decimal(1_000_000) for p in config.openai_price(config.OPENAI_MODEL))
    chars = Decimal(g["live_chars"])
    assert g["without_history"] == []
    assert g["expected_usd"] == (chars * Decimal("0.4") * price_in + Decimal(200) * price_out).quantize(Decimal("0.000001"))
    assert g["upper_usd"] == (chars * Decimal("0.6") * price_in + Decimal(300) * price_out).quantize(Decimal("0.000001"))


def test_the_native_evidence_beside_the_store_goes_with_its_copy(work) -> None:
    source, cache, out = work
    (source.parent / "native" / "readings" / "r1").mkdir(parents=True)
    (source.parent / "native" / "readings" / "r1" / "bundle.json").write_text("{}", encoding="utf-8")

    def measure(options):
        SEEN["native"] = (store.current_path().parent / "native" / "readings" / "r1" / "bundle.json").is_file()
        return goldens.Outcome(cases=1)

    reads = goldens.Golden(key="rules:native", layer="rules", owner="rule_proposal", what="reads native evidence",
                           engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    estimate_round([reads], store_path=source, cache_dir=cache, out=out)
    assert SEEN["native"] is True
    assert not (out / "native").exists()  # removed with the copy
    assert (source.parent / "native" / "readings" / "r1" / "bundle.json").is_file()  # the source's stays


def test_a_set_that_breaks_is_named_and_the_others_go_on(work) -> None:
    source, cache, out = work
    broken = _set("rules:broken", jev_states=[], gpt_prompts=[], fail=True)
    fine = _set("rules:fine", jev_states=[{"text": "seeded"}], gpt_prompts=[])
    free = goldens.Golden(key="rules:code", layer="rules", owner="rule_proposal", what="code only", engines=(),
                          count=lambda: 1, measure=lambda o: goldens.Outcome(cases=1), module=__name__)
    sets = estimate_round([broken, free, fine], store_path=source, cache_dir=cache, out=out)["sets"]
    assert [s["key"] for s in sets] == ["rules:broken", "rules:fine"]  # a set that asks no AI is free: not run
    assert sets[0]["error"] == "ValueError: the invented set broke"
    assert sets[1]["jev"]["cached"] == 1 and sets[1]["suggested"] == {"jev_usd": 0, "openai_usd": 0}
    assert "ValueError: the invented set broke" in (out / "estimate.log").read_text(encoding="utf-8")


class Strict(BaseModel):
    code: str = Field(pattern=r"^[0-9]+$")


def test_a_stand_in_answer_the_call_refuses_is_counted(work) -> None:
    source, cache, out = work

    def measure(options):
        with calls.measurement("measure-test-strict", {"openai": options.budget_usd}) as scope:
            gpt_answer.ask("est_strict", "a number", Strict, instructions="Give the number.", max_output_tokens=50,
                           run_id=scope)
        return goldens.Outcome(cases=1)

    strict = goldens.Golden(key="rules:strict", layer="rules", owner="rule_proposal", what="refuses the stand-in",
                            engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    (row,) = estimate_round([strict], store_path=source, cache_dir=cache, out=out)["sets"]
    assert row["gpt"]["live"] == 1 and row["gpt"]["refused_stand_ins"] >= 1 and row["error"]
    assert "stand-in answers refused" in measure_estimate.report({"sets": [row]})


def test_a_raw_file_still_written_into_runs_is_named(work) -> None:
    source, cache, out = work

    def measure(options):
        config.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        (config.RUNS_DIR / "20261202_000000_stray.jsonl").write_text("{}\n", encoding="utf-8")
        return goldens.Outcome(cases=1)

    stray = goldens.Golden(key="rules:stray", layer="rules", owner="rule_proposal", what="writes into runs",
                           engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    result = estimate_round([stray], store_path=source, cache_dir=cache, out=out)
    assert result["written_into_runs"] == ["20261202_000000_stray.jsonl"]
    assert "Raw files written into runs/ meanwhile: 20261202_000000_stray.jsonl" in measure_estimate.report(result)


def test_a_gpt_request_outside_the_call_log_is_counted(work) -> None:
    source, cache, out = work

    def measure(options):
        from pydantic_ai import Agent, NativeOutput

        Agent(config.openai_chat_model(), output_type=NativeOutput(Answer)).run_sync("around the call log")
        return goldens.Outcome(cases=1)

    around = goldens.Golden(key="rules:around", layer="rules", owner="rule_proposal", what="skips calls.invoke",
                            engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    result = estimate_round([around], store_path=source, cache_dir=cache, out=out)
    assert result["outside_call_log"] == 1 and result["sets"][0]["gpt"]["live"] == 0
    assert "GPT requests outside the call log: 1" in measure_estimate.report(result)


def test_what_the_estimate_refuses(work, tmp_path, monkeypatch) -> None:
    source, cache, out = work
    with pytest.raises(EstimateRefused, match="covers the engines jev, gpt"):
        estimate_round([], engine="decisions", store_path=source, cache_dir=cache, out=out)
    with pytest.raises(EstimateRefused, match="no store at"):
        estimate_round([], store_path=tmp_path / "none.sqlite", cache_dir=cache, out=out)
    monkeypatch.setattr(config, "JEV_MODEL", "jev-latest")  # an alias: its concrete version is looked up
    with pytest.raises(EstimateRefused, match="JEV model version"):
        estimate_round([], store_path=source, cache_dir=tmp_path / "empty", out=out)
    assert estimate_round([], engine="gpt", store_path=source, cache_dir=tmp_path / "empty", out=out)["sets"] == []


def test_the_command_takes_no_budget(capsys) -> None:
    assert main(["measure", "--estimate", "--budget-usd", "0.1"]) == 2
    assert main(["measure", "--estimate", "--no-cache"]) == 2
    assert capsys.readouterr().out.count("the estimate sends nothing") == 2


def test_the_command_says_a_refusal(capsys, tmp_path) -> None:
    assert main(["measure", "--estimate", "reconcile:credit_kinds", "--store", str(tmp_path / "none.sqlite")]) == 2
    assert "no store at" in capsys.readouterr().out


def test_the_plainest_full_value_of_a_schema() -> None:
    schema = {"$defs": {"Kind": {"enum": ["first", "second"]}},
              "type": "object",
              "properties": {"maybe": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                             "either": {"type": ["null", "integer"], "minimum": 3},
                             "kind": {"$ref": "#/$defs/Kind"}, "fixed": {"const": "c"}, "given": {"type": "string", "default": "d"},
                             "day": {"type": "string", "format": "date"}, "long": {"type": "string", "minLength": 3},
                             "items": {"type": "array", "items": {"type": "boolean"}, "minItems": 2},
                             "one": {"type": "array", "items": {"type": "number"}},
                             "only_null": {"type": "null"}, "all": {"allOf": [{"type": "integer"}]}}}
    assert plain(schema) == {"maybe": "x", "either": 3, "kind": "first", "fixed": "c", "given": "d", "day": "2026-01-01",
                             "long": "xxx", "items": [False, False], "one": [0], "only_null": None, "all": 0}
    assert plain(Answer.model_json_schema()) == {"number": "x", "amount": 0, "kind": "x", "lines": ["x"]}


def test_the_kind_of_a_call_is_its_step_without_the_digest() -> None:
    assert family("openai:extract_llm:invoice_hu:0123456789abcdef") == "openai:extract_llm:invoice_hu"
    assert family("reader:gpt:0123456789abcdef0123") == "reader:gpt"
    assert family("openai:detect") == "openai:detect"


def test_every_module_writing_raw_runs_is_redirected() -> None:
    """A module that writes a measurement's raw files under the runs folder is redirected by the estimate, or named
    here as one that writes no measurement's files (its own cache, check or report)."""
    own = {"jav.ai.jev_version", "jav.core.config", "jav.core.observability", "jav.documents.ocr", "jav.evals.eval_report",
           "jav.evals.jev_estimate", "jav.runtime.deps_audit", "jav.evals.goldens", "jav.evals.measure_estimate"}
    found = set()
    for path in (ROOT / "jav").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"RUNS_DIR\s*/|or RUNS_DIR|= RUNS_DIR\b", text):
            found.add(".".join(path.relative_to(ROOT).with_suffix("").parts))
    assert found - own == set(measure_estimate.RAW_RUN_MODULES)
