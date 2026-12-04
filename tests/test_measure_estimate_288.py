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
# every provider key's variable, written out: the estimate withholds them all (a narrower list would keep one)
KEY_NAMES = ("TypeSafeJAV_API_KEY", "TYPESAFE_API_KEY", "OPENAI_API_KEY", "AZURE_DI_ENDPOINT", "AZURE_DI_KEY")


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

        SEEN["keys"] = [k for k in KEY_NAMES if k in os.environ]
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
        return goldens.Outcome(cases=len(jev_states) + len(gpt_prompts), answered=len(jev_states) + len(gpt_prompts))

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
    for name in KEY_NAMES:
        monkeypatch.setenv(name, "invented")
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(goldens, "RUNS_DIR", tmp_path / "runs")  # where a measurement receipt would go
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
    # no answered GPT call to price an output from: each call's reservation is its upper bound
    assert g["max_reserve_usd"] < g["upper_usd"] <= 2 * g["max_reserve_usd"]
    assert row["suggested"]["openai_usd"] == (g["upper_usd"] + g["max_reserve_usd"]).quantize(Decimal("0.01"), "ROUND_CEILING")
    j = row["jev"]  # 302: JEV judged what a GPT stand-in answered, so its upper bound counts twice, and the report says so
    assert row["jev_after_stand_in"] is True
    assert row["suggested"]["jev_usd"] == (2 * j["upper_usd"] + j["max_reserve_usd"]).quantize(Decimal("0.01"), "ROUND_CEILING")
    assert "JEV sub-budget at 2x the upper bound" in (out / "estimate.md").read_text(encoding="utf-8")
    assert SEEN["keys"] == []  # withheld while the round ran
    assert SEEN["raw_runs"] == out  # a set's raw files go into the estimate's folder
    assert all(os.environ[k] == "invented" for k in KEY_NAMES)  # and back after it
    assert sorted(p.name for p in cache.iterdir()) == cached_files  # the cache is only read
    assert _invocations(source) == 0  # the store estimated from is untouched
    assert not (out / measure_estimate.STORE_COPY).exists()  # its copy is removed
    assert sorted(p.name for p in out.iterdir() if p.suffix != ".jsonl") == ["estimate.json", "estimate.log", "estimate.md"]
    saved = json.loads((out / "estimate.json").read_text(encoding="utf-8"))
    assert saved["head"]["measurement"] is False and saved["head"]["jev_model"] == MODEL
    assert "| rules:invented | 5 | 1 / 2 |" in (out / "estimate.md").read_text(encoding="utf-8")
    assert "no history: openai:est_site" in (out / "estimate.md").read_text(encoding="utf-8")
    assert measure_estimate.WITHHELD_NOTE in (out / "estimate.log").read_text(encoding="utf-8")
    assert not config.RUNS_DIR.exists() or not list(config.RUNS_DIR.glob("*_measure*"))  # no receipt, no round log


def test_the_history_of_a_kind_of_call_prices_its_output(work) -> None:
    source, cache, out = work
    with store.use_store(source), store.connect() as c:
        for n, (site, tokens, provider, status) in enumerate((
                ("est_site", 100, "openai", "succeeded"), ("est_site", 300, "openai", "succeeded"),
                ("other_site", 2000, "openai", "succeeded"),  # another kind's longer answers do not count
                ("est_site", 9000, "openai", "failed"), ("est_site", 9000, "jev", "succeeded"))):  # nor these
            c.execute("INSERT INTO invocations (run_id, step_id, attempt, provider, status, max_cost_usd, output_tokens, "
                      "created_at) VALUES (?, ?, 1, ?, ?, '0.1', ?, '2026-12-02T00:00:00Z')",
                      ("r", f"openai:{site}:{'a' * 15}{n}", provider, status, tokens))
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
        return goldens.Outcome(cases=1, answered=1)

    reads = goldens.Golden(key="rules:native", layer="rules", owner="rule_proposal", what="reads native evidence",
                           engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    estimate_round([reads], store_path=source, cache_dir=cache, out=out)
    assert SEEN["native"] is True
    assert not (out / "native").exists()  # removed with the copy
    assert (source.parent / "native" / "readings" / "r1" / "bundle.json").is_file()  # the source's stays


def test_a_kind_without_history_is_priced_from_the_others(work) -> None:
    source, cache, out = work
    with store.use_store(source), store.connect() as c:
        for n, tokens in enumerate((1000, 3000)):
            c.execute("INSERT INTO invocations (run_id, step_id, attempt, provider, status, max_cost_usd, output_tokens, "
                      "created_at) VALUES (?, ?, 1, 'openai', 'succeeded', '0.1', ?, '2026-12-02T00:00:00Z')",
                      ("r", f"openai:other_site:{'a' * 15}{n}", tokens))
    g = estimate_round([_set("rules:invented", jev_states=[], gpt_prompts=["note"])], store_path=source, cache_dir=cache,
                       out=out)["sets"][0]["gpt"]
    price_in, price_out = (Decimal(str(p)) / Decimal(1_000_000) for p in config.openai_price(config.OPENAI_MODEL))
    chars = Decimal(g["live_chars"])
    assert g["without_history"] == ["openai:est_site"]
    assert g["expected_usd"] == (chars * Decimal("0.4") * price_in + Decimal(2000) * price_out).quantize(Decimal("0.000001"))
    assert g["upper_usd"] == (chars * Decimal("0.6") * price_in + Decimal(3000) * price_out).quantize(Decimal("0.000001"))


def test_a_request_counts_its_instructions_once(work) -> None:
    source, cache, out = work

    def asking(key: str, instructions: str) -> goldens.Golden:
        def measure(options):
            with calls.measurement(f"measure-test-{key}", {"openai": options.budget_usd}) as scope:
                gpt_answer.ask("est_once", "the same note", Answer, instructions=instructions, max_output_tokens=50,
                               run_id=scope)
            return goldens.Outcome(cases=1, answered=1)

        return goldens.Golden(key=key, layer="rules", owner="rule_proposal", what="asks once", engines=("jev",),
                              count=lambda: 1, measure=measure, module=__name__)

    short, long = estimate_round([asking("rules:short", "a" * 10), asking("rules:long", "a" * 110)], store_path=source,
                                 cache_dir=cache, out=out)["sets"]
    assert long["gpt"]["live_chars"] - short["gpt"]["live_chars"] == 100


class Small(BaseModel):
    code: str


class Large(BaseModel):
    code: str
    a_much_longer_field_name_for_the_schema: str | None
    another_field: list[int]


def _sent_schema(model: type[BaseModel]) -> dict:
    """The native answer schema Pydantic AI sends for `model`, as `gpt_answer` asks (strict)."""
    from pydantic_ai import Agent, NativeOutput
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    seen: dict = {}

    def respond(messages, info):
        seen["schema"] = info.model_request_parameters.output_object.json_schema
        return ModelResponse(parts=[TextPart(json.dumps(plain(seen["schema"])))])

    Agent(FunctionModel(respond), output_type=NativeOutput(model, strict=True)).run_sync("x")
    return seen["schema"]


def test_a_native_answer_s_schema_is_counted_in_the_request(work) -> None:
    source, cache, out = work

    def asking(key: str, model: type[BaseModel]) -> goldens.Golden:
        def measure(options):
            with calls.measurement(f"measure-test-{key}", {"openai": options.budget_usd}) as scope:
                gpt_answer.ask(f"est_{key[6:]}", "the same note", model, instructions="Read it.", max_output_tokens=50,
                               run_id=scope)
            return goldens.Outcome(cases=1, answered=1)

        return goldens.Golden(key=key, layer="rules", owner="rule_proposal", what="a schema", engines=("jev",),
                              count=lambda: 1, measure=measure, module=__name__)

    small, large = estimate_round([asking("rules:small", Small), asking("rules:large", Large)], store_path=source,
                                  cache_dir=cache, out=out)["sets"]
    sent = [len(json.dumps(_sent_schema(m), ensure_ascii=False)) for m in (Small, Large)]
    assert large["gpt"]["live_chars"] - small["gpt"]["live_chars"] == sent[1] - sent[0] > 0


def test_a_refused_set_or_one_with_cases_without_a_result_is_incomplete(work) -> None:
    source, cache, out = work
    refused = goldens.Golden(key="rules:refused", layer="rules", owner="rule_proposal", what="refused", engines=("jev",),
                             count=lambda: 1, measure=lambda o: goldens.Outcome(refused="it needs JEV"), module=__name__)
    asking = _set("rules:short", jev_states=[{"text": "short new"}], gpt_prompts=[])

    def failed_once(options):
        asking.measure(options)  # one JEV question, so its figures are not 0
        return goldens.Outcome(cases=3, answered=2)

    short = goldens.Golden(key="rules:short", layer="rules", owner="rule_proposal", what="a case failed",
                           engines=("jev",), count=lambda: 3, measure=failed_once, module=__name__)
    unfound = goldens.Golden(key="types:unfound", layer="type", owner="flow_detect", what="no case found",
                             engines=("jev",), count=lambda: 0, measure=lambda o: goldens.Outcome(), module=__name__)
    code_only = goldens.Golden(key="rules:code", layer="rules", owner="rule_proposal", what="code alone", engines=(),
                               count=lambda: 0, measure=lambda o: goldens.Outcome(), module=__name__)
    fine = _set("rules:fine", jev_states=[{"text": "new"}], gpt_prompts=[])
    result = estimate_round([refused, short, unfound, code_only, fine], store_path=source, cache_dir=cache, out=out)
    rows = {r["key"]: r for r in result["sets"]}
    assert "rules:code" not in rows  # code alone asks no AI: the estimate does not run it
    assert [rows[k]["complete"] for k in ("rules:refused", "rules:short", "types:unfound", "rules:fine")] \
        == [False, False, False, True]
    assert rows["rules:short"]["without_result"] == 1 and rows["rules:short"]["suggested"]["jev_usd"] > 0
    assert rows["types:unfound"]["no_case"] and not rows["rules:fine"]["no_case"]
    text = measure_estimate.report(result)
    assert "incomplete, not in the total; refused: it needs JEV" in text
    assert "1 cases without a result: the calls after their failure are not counted" in text
    assert "| types:unfound | 0 |" in text and "no case found: is the legacy project reachable (JAV_LEGACY_ROOT)?" in text
    assert text.splitlines()[-1].endswith(f"| {rows['rules:fine']['suggested']['jev_usd']} / 0 | |")
    assert measure_estimate.incomplete(result)


def test_without_a_store_named_the_estimate_copies_the_current_one(work) -> None:
    source, cache, out = work
    with store.use_store(source):
        result = estimate_round([_set("rules:fine", jev_states=[], gpt_prompts=[])], cache_dir=cache, out=out)
    assert result["head"]["store"] == str(source)


def test_a_tool_answer_is_stood_in_too(work) -> None:
    source, cache, out = work

    def measure(options):
        from pydantic_ai import Agent

        with calls.measurement("measure-test-tool", {"openai": options.budget_usd}) as scope:
            calls.invoke(run_id=scope, step_id=f"openai:tool_site:{'b' * 16}", provider="openai", model=config.OPENAI_MODEL,
                         max_cost_usd=Decimal("0.05"), budget_scope=scope,
                         fn=lambda: calls.Outcome(response=Agent(config.openai_chat_model(), output_type=Answer)
                                                  .run_sync("a note").output.model_dump()))
        return goldens.Outcome(cases=1, answered=1)

    tool = goldens.Golden(key="rules:tool", layer="rules", owner="rule_proposal", what="a tool answer", engines=("jev",),
                          count=lambda: 1, measure=measure, module=__name__)
    (row,) = estimate_round([tool], store_path=source, cache_dir=cache, out=out)["sets"]
    assert row["error"] is None and row["gpt"]["live"] == 1 and row["gpt"]["refused_stand_ins"] == 0
    assert row["gpt"]["live_chars"] > len(json.dumps(Answer.model_json_schema()["properties"]))


def test_a_copy_that_cannot_be_removed_is_named(work, monkeypatch, caplog) -> None:
    source, cache, out = work
    (source.parent / "native").mkdir()
    real_unlink, real_rmtree = Path.unlink, measure_estimate.shutil.rmtree

    def unlink(self, missing_ok=False):
        if self.name == measure_estimate.STORE_COPY:
            raise PermissionError(13, "The file is in use", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    def rmtree(path, *args, **kwargs):
        if Path(path).name == "native":
            raise PermissionError(13, "The folder is in use", str(path))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(measure_estimate.shutil, "rmtree", rmtree)
    result = estimate_round([_set("rules:fine", jev_states=[], gpt_prompts=[])], store_path=source, cache_dir=cache, out=out)
    assert [s["key"] for s in result["sets"]] == ["rules:fine"]
    assert f"the store copy {out / measure_estimate.STORE_COPY} could not be removed (PermissionError" in caplog.text
    assert f"the copied native evidence {out / 'native'} could not be removed (PermissionError" in caplog.text
    assert "it holds personal data" in caplog.text
    assert result["not_removed"] == [str(out / measure_estimate.STORE_COPY), str(out / "native")]
    assert measure_estimate.incomplete(result)
    assert f"Not removed, it holds personal data (remove it by hand): {out / measure_estimate.STORE_COPY}" in \
        measure_estimate.report(result)


def test_an_empty_holder_folder_that_cannot_be_removed_is_told(tmp_path, monkeypatch, caplog) -> None:
    copy = tmp_path / measure_estimate.STORE_COPY
    copy.write_bytes(b"")
    holders = tmp_path / calls.HOLDER_DIR
    holders.mkdir()
    real_rmdir = Path.rmdir

    def rmdir(self):
        if self.name == calls.HOLDER_DIR:
            raise PermissionError(13, "The folder is in use", str(self))
        return real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    assert measure_estimate._remove_copy(copy) == []  # an empty folder holds nothing personal
    assert not copy.exists() and holders.is_dir()
    assert f"the empty folder {holders} could not be removed (PermissionError" in caplog.text


def test_a_copy_that_stops_half_way_is_removed(work, monkeypatch) -> None:
    source, cache, out = work
    (source.parent / "native").mkdir()

    def broken(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(measure_estimate.shutil, "copytree", broken)
    with pytest.raises(OSError, match="No space left"):
        estimate_round([_set("rules:fine", jev_states=[], gpt_prompts=[])], store_path=source, cache_dir=cache, out=out)
    assert not (out / measure_estimate.STORE_COPY).exists()


def test_the_native_path_s_own_jev_adapter_is_stood_in_and_counted(work, tmp_path) -> None:
    """The native readings' path makes its own JEV adapter over the answers beside the store; during the estimate it
    is a stand-in, and its questions count with the set's (a real one would fail without a key, uncounted)."""
    from jav.ai import engine

    source, cache, out = work
    native = tmp_path / "native-answers"
    JevAdapter(client=_SeedClient(), cache_dir=native, model=MODEL).ask("est-q", {"text": "native seeded"}, NOUL)
    real = engine.judge_adapter

    def measure(options):
        made = engine.judge_adapter("jev")(cache_dir=native)
        made.ask("est-q", {"text": "native seeded"}, NOUL)
        made.ask("est-q", {"text": "native new"}, NOUL)
        return goldens.Outcome(cases=1, answered=1)

    reads = goldens.Golden(key="facts:invented", layer="datapoints", owner="native", what="the native path",
                           engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    (row,) = estimate_round([reads], store_path=source, cache_dir=cache, out=out)["sets"]
    assert (row["jev"]["requests"], row["jev"]["cached"], row["jev"]["live"]) == (2, 1, 1)
    assert engine.judge_adapter is real  # back after the round


def test_a_set_that_broke_off_is_incomplete_and_out_of_the_total() -> None:
    def row(key, error, so):
        return {"key": key, "cases": 1, "refused": None, "error": error, "complete": error is None,
                "jev": {"live": 0, "requests": 0, "expected_usd": Decimal(0), "upper_usd": Decimal(0),
                        "max_reserve_usd": Decimal(0)},
                "gpt": {"live": 1, "reused": 0, "expected_usd": Decimal("0.1"), "upper_usd": Decimal("0.2"),
                        "max_reserve_usd": Decimal("0.05"), "refused_stand_ins": 0, "without_history": []},
                "suggested": {"jev_usd": Decimal(0), "openai_usd": Decimal(so)}}

    result = {"sets": [row("rules:fine", None, "0.25"), row("rules:broken", "ValueError: broke", "0.25")]}
    text = measure_estimate.report(result)
    assert "| rules:broken | 1 |" in text and "incomplete, not in the total; error: ValueError: broke" in text
    assert text.splitlines()[-1].endswith("| 0 / 0.25 | |")
    assert measure_estimate.incomplete(result)
    assert not measure_estimate.incomplete({"sets": [row("rules:fine", None, "0.25")]})


def test_the_command_exits_1_on_an_incomplete_estimate(capsys, monkeypatch) -> None:
    monkeypatch.setattr(measure_estimate, "estimate_round",
                        lambda selected, **kw: {"sets": [], "outside_call_log": 0, "written_into_runs": [],
                                                "not_removed": ["C:/somewhere/estimate-store.sqlite"]})
    assert main(["measure", "--estimate", "reconcile:credit_kinds"]) == 1
    assert "Not removed, it holds personal data" in capsys.readouterr().out


def test_a_set_that_breaks_is_named_and_the_others_go_on(work) -> None:
    source, cache, out = work
    broken = _set("rules:broken", jev_states=[], gpt_prompts=[], fail=True)
    fine = _set("rules:fine", jev_states=[{"text": "seeded"}], gpt_prompts=[])

    def leave(options):
        raise SystemExit(3)  # a command's own exit, from inside a set

    leaving = goldens.Golden(key="rules:exit", layer="rules", owner="rule_proposal", what="exits", engines=("jev",),
                             count=lambda: 1, measure=leave, module=__name__)
    free = goldens.Golden(key="rules:code", layer="rules", owner="rule_proposal", what="code only", engines=(),
                          count=lambda: 1, measure=lambda o: goldens.Outcome(cases=1, answered=1), module=__name__)
    sets = estimate_round([broken, free, leaving, fine], store_path=source, cache_dir=cache, out=out)["sets"]
    assert [s["key"] for s in sets] == ["rules:broken", "rules:exit", "rules:fine"]  # one asking no AI is free: not run
    assert sets[0]["error"] == "ValueError: the invented set broke" and sets[1]["error"] == "SystemExit: 3"
    assert [x["complete"] for x in sets] == [False, False, True]
    assert not any(x["no_case"] for x in sets)  # a set that broke off is not one that found no case
    assert "no case found" not in measure_estimate.report({"sets": sets})
    assert sets[2]["jev"]["cached"] == 1 and sets[2]["suggested"] == {"jev_usd": 0, "openai_usd": 0}
    assert "ValueError: the invented set broke" in (out / "estimate.log").read_text(encoding="utf-8")


class Strict(BaseModel):
    code: str = Field(pattern=r"^[0-9]+$")


def test_a_stand_in_answer_the_call_refuses_is_counted(work) -> None:
    source, cache, out = work

    def measure(options):
        with calls.measurement("measure-test-strict", {"openai": options.budget_usd}) as scope:
            gpt_answer.ask("est_strict", "a number", Strict, instructions="Give the number.", max_output_tokens=50,
                           run_id=scope)
        return goldens.Outcome(cases=1, answered=1)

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
        return goldens.Outcome(cases=1, answered=1)

    stray = goldens.Golden(key="rules:stray", layer="rules", owner="rule_proposal", what="writes into runs",
                           engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    result = estimate_round([stray], store_path=source, cache_dir=cache, out=out)
    assert result["written_into_runs"] == ["20261202_000000_stray.jsonl"] and measure_estimate.incomplete(result)
    assert "Raw files written into runs/ meanwhile: 20261202_000000_stray.jsonl" in measure_estimate.report(result)


def test_a_gpt_request_outside_the_call_log_is_counted(work) -> None:
    source, cache, out = work

    def measure(options):
        from pydantic_ai import Agent, NativeOutput

        with calls.measurement("measure-test-before", {"openai": options.budget_usd}) as scope:  # a counted call first
            gpt_answer.ask("est_site", "a note", Answer, instructions="Read it.", max_output_tokens=50, run_id=scope)
        Agent(config.openai_chat_model(), output_type=NativeOutput(Answer)).run_sync("around the call log")
        return goldens.Outcome(cases=1, answered=1)

    around = goldens.Golden(key="rules:around", layer="rules", owner="rule_proposal", what="skips calls.invoke",
                            engines=("jev",), count=lambda: 1, measure=measure, module=__name__)
    result = estimate_round([around], store_path=source, cache_dir=cache, out=out)
    assert result["outside_call_log"] == 1 and result["sets"][0]["gpt"]["live"] == 1  # not added to the counted call
    assert measure_estimate.incomplete(result)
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
    for flags in (["--budget-usd", "0.1"], ["--jev-budget-usd", "0.1"], ["--no-cache"], ["--jev-again"]):
        assert main(["measure", "--estimate", *flags]) == 2, flags
    assert capsys.readouterr().out.count("the estimate sends nothing") == 4


def test_the_command_says_a_refusal(capsys, tmp_path) -> None:
    named = tmp_path / "none.sqlite"
    assert main(["measure", "--estimate", "reconcile:credit_kinds", "--store", str(named)]) == 2
    assert f"no store at {named}" in capsys.readouterr().out
    assert main(["measure", "--estimate", "nothing:like:this"]) == 2
    assert "no golden set named nothing:like:this" in capsys.readouterr().out
    assert main(["measure", "reconcile:credit_kinds", "--cache-dir", str(tmp_path)]) == 2  # only the estimate reads it
    assert "--cache-dir is read by the estimate alone" in capsys.readouterr().out


def test_the_command_runs_the_estimate_and_prints_its_report(capsys, monkeypatch, tmp_path) -> None:
    asked: dict[str, object] = {}

    def estimate(selected, **kwargs):
        asked.update(kwargs, keys=[g.key for g in selected])
        return {"sets": [], "outside_call_log": 0, "written_into_runs": []}

    monkeypatch.setattr(measure_estimate, "estimate_round", estimate)
    code = main(["measure", "--estimate", "reconcile:credit_kinds", "--store", str(tmp_path / "s.sqlite"), "--cache-dir",
                 str(tmp_path / "answers"), "--engine", "gpt"])
    assert code == 0
    assert asked == {"keys": ["reconcile:credit_kinds"], "engine": "gpt", "store_path": tmp_path / "s.sqlite",
                     "cache_dir": tmp_path / "answers"}
    printed = capsys.readouterr().out
    assert "| set | cases |" in printed and "An estimate, not a measurement: nothing was sent" in printed


def test_the_report_totals_every_set() -> None:
    def row(key, je, ju, ge, gu, sj, so):
        return {"key": key, "cases": 1, "refused": None, "error": None,
                "jev": {"live": 1, "requests": 1, "expected_usd": Decimal(je), "upper_usd": Decimal(ju),
                        "max_reserve_usd": Decimal(0)},
                "gpt": {"live": 1, "reused": 0, "expected_usd": Decimal(ge), "upper_usd": Decimal(gu),
                        "max_reserve_usd": Decimal(0), "refused_stand_ins": 0, "without_history": []},
                "suggested": {"jev_usd": Decimal(sj), "openai_usd": Decimal(so)}}

    text = measure_estimate.report({"sets": [row("a", "0.1", "0.2", "1", "2", "0.3", "2.5"),
                                             row("b", "0.01", "0.02", "0.5", "0.6", "0.03", "0.7")]})
    assert text.splitlines()[-1] == "| total | | | 0.11 | 0.22 | | 1.5 | 2.6 | | 0.33 / 3.2 | |"


def test_without_a_folder_the_estimate_makes_its_own_under_runs(work) -> None:
    source, cache, _out = work
    estimate_round([_set("rules:fine", jev_states=[], gpt_prompts=["note"])], store_path=source, cache_dir=cache)
    (made,) = [p for p in config.RUNS_DIR.iterdir()]
    assert re.fullmatch(r"\d{8}_\d{6}_measure_estimate", made.name) and (made / "estimate.json").is_file()
    assert not list(config.RUNS_DIR.glob("*.jsonl"))  # the raw files are in the estimate's folder


def test_the_measurements_read_the_runs_folder_when_called(tmp_path, monkeypatch) -> None:
    """The quote matches', the reconciliation's and the credit kinds' raw files follow the redirect (a default bound
    when the module loaded would keep the real runs folder)."""
    from jav.domains.finance import reconcile_ai
    from jav.domains.quotes import invented_golden, quote_match
    from jav.evals import jev_estimate

    monkeypatch.setattr(reconcile_ai, "ask_lines", lambda wp_id, **kw: {"lines": 0, "counts": {}})
    with store.use_store(tmp_path / "s.sqlite"), jev_estimate.runs_redirected(tmp_path / "raw", measure_estimate.RAW_RUN_MODULES):
        reconcile_ai.run("wp-invented", engines=["jev"], limits={})
        reconcile_ai.golden(engines=["jev"], limits={}, earlier_only=True)
        quote_match.golden(invented_golden.load(), engine="jev", limits={}, earlier_only=True)
    written = sorted(re.sub(r"^\d{8}_\d{6}_", "", p.name) for p in (tmp_path / "raw").glob("*.jsonl"))
    assert written == ["credit_kinds_golden.jsonl", "quote_matches.jsonl", "reconcile_ai.jsonl"]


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
    import importlib
    import inspect

    bound = []
    for name in measure_estimate.RAW_RUN_MODULES:
        module = importlib.import_module(name)
        # the runs folder as it was when the module loaded too (another test may have loaded it under a redirect)
        runs = {config.RUNS_DIR.resolve(), Path(getattr(module, "RUNS_DIR", config.RUNS_DIR)).resolve()}
        for fname, fn in inspect.getmembers(module, inspect.isfunction):
            for p in inspect.signature(fn).parameters.values():
                if isinstance(p.default, Path) and runs & {p.default.resolve(), *p.default.resolve().parents}:
                    bound.append(f"{name}.{fname}({p.name})")
    # a parameter's default bound when the module loaded would not follow the redirect; the synthetic cases' input
    # PDFs are no measurement's output: they are written where the free round writes them (`evals.SYNTHETIC_DIR`)
    assert bound == ["jav.evals.evals.load_synthetic_cases(out_dir)"]


def test_a_set_where_only_jev_goes_live_gets_its_upper_bound_once(work, monkeypatch) -> None:
    """302: no GPT stand-in answered, so nothing JEV judged is shorter than a real answer: no doubling, no note. 305: a
    large factor, so a run that applied it here too is not hidden by the rounding up to a cent."""
    source, cache, out = work
    monkeypatch.setattr(measure_estimate, "JEV_AFTER_STAND_IN", 1_000_000)
    result = estimate_round([_set("rules:jev-only", jev_states=[{"text": "new"}], gpt_prompts=[])], store_path=source,
                            cache_dir=cache, out=out)
    (row,) = result["sets"]
    j = row["jev"]
    assert j["upper_usd"] > 0  # 309 (T-estimate-uto-305): else a doubled bound would be the same as a single one
    assert j["live"] == 1 and row["gpt"]["live"] == 0 and row["jev_after_stand_in"] is False
    assert row["suggested"]["jev_usd"] == (j["upper_usd"] + j["max_reserve_usd"]).quantize(Decimal("0.01"), "ROUND_CEILING")
    assert "JEV sub-budget at" not in (out / "estimate.md").read_text(encoding="utf-8")


def test_the_estimate_run_puts_the_jev_factor_into_its_suggestion(work, monkeypatch) -> None:
    """302: the run's own suggestion takes the factor where JEV judges GPT stand-ins; a large factor, so rounding up to
    a cent cannot hide a run that leaves it out (an invented request's upper bound is a few millionths of a dollar)."""
    source, cache, out = work
    monkeypatch.setattr(measure_estimate, "JEV_AFTER_STAND_IN", 1_000_000)
    result = estimate_round([_set("rules:both", jev_states=[{"text": "new"}], gpt_prompts=["two"])], store_path=source,
                            cache_dir=cache, out=out)
    (row,) = result["sets"]
    j = row["jev"]
    once = (j["upper_usd"] + j["max_reserve_usd"]).quantize(Decimal("0.01"), "ROUND_CEILING")
    assert j["upper_usd"] > 0
    assert row["suggested"]["jev_usd"] == (1_000_000 * j["upper_usd"] + j["max_reserve_usd"]).quantize(Decimal("0.01"), "ROUND_CEILING")
    assert row["suggested"]["jev_usd"] > once
    saved = json.loads((out / "estimate.json").read_text(encoding="utf-8"))
    assert Decimal(str(saved["sets"][0]["suggested"]["jev_usd"])) == row["suggested"]["jev_usd"]
