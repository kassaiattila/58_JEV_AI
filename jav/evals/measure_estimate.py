"""288 (S2): the free estimate of a paid measurement round (`python -m jav.cli measure --estimate [<golden sets>]`).

The golden sets run on the paid round's own code, as `measure <set> --jev-budget-usd ... --budget-usd ...` would run
them, but nothing is sent:

- JEV is the stand-in of `jav/evals/jev_estimate.py`: an earlier answer comes from the request-hash cache (read, never
  written); a missing one is counted with its request's size and answered neutrally;
- GPT is a stand-in model (`config.use_chat_model`): an earlier answer in the call log, or kept in the answer folder of
  the `--cache-dir` (290, `jav/core/answer_store.py`; a stand-in answer is never kept there), is reused, as the paid
  round would reuse it; a missing one is counted with its request's size and answered with the plainest full value its
  answer schema admits (every field filled, a list with one item).

The provider keys are withheld from the process while the round runs, so a call that went around both stand-ins fails
instead of spending. The round's results, to-dos and call log go into a copy of the store, removed afterwards, and its
raw run files into the estimate's own folder; no measurement receipt is written, so nothing here counts as a
measurement. A raw file that still lands in `runs/` (a module this list does not reach) is named in the report.

Costs: a JEV request as `jev_estimate` prices it. A GPT request's input at about 2.5 characters per token (expected)
and at most 0.6 tokens per character (upper bound); its output at the mean (expected) and the largest (upper bound)
output of the same kind of call in the store's call log, and without one, at the mean and the largest of any kind.
The largest reservation a live call would make is reported per set: a hard sub-budget leaves room for it, so the
suggested sub-budget of a set and service is its upper bound plus that reservation, rounded up to a cent. 302: where a
GPT stand-in answered in a set, its JEV requests (judging that answer) look smaller than they will be, so the JEV upper
bound counts twice in that set's suggestion (`JEV_AFTER_STAND_IN`, the owner's decision of 2026-12-04).

A stand-in answer can still lead a set down another path than a real one would (the code may reject a one-letter value
before JEV is asked, and a real answer may hold more items than one), so the JEV count after a GPT stand-in is an
estimate, not a bound; the report says how many stand-in answers a call's own validation refused.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

from jav.core import answer_store, calls, config, devstate, overall_budget, providers, store, store_copies
from jav.evals import goldens, jev_estimate

log = logging.getLogger(__name__)

ENGINES = ("jev", "gpt")  # OpenAI Decisions has its own translation estimate: `jev_estimate --decisions`
NO_LIMIT = jev_estimate.NO_LIMIT
# every module that writes a measurement's raw run files under `RUNS_DIR` (a test keeps the list complete)
RAW_RUN_MODULES = (*jev_estimate.MODULES_WITH_RUNS_DIR, "jav.evals.evals_facts", "jav.evals.evals_quotes",
                   "jav.evals.property_documents", "jav.evals.rule_proposal_golden", "jav.domains.quotes.quote_letter",
                   "jav.domains.quotes.quote_match", "jav.domains.finance.reconcile_ai")
KEY_VARS = providers.key_variables()  # every provider's key, from the provider registry
CENT = Decimal("0.01")
# 302 (T-estimate-uto-288, the owner's decision of 2026-12-04): where JEV judges what a GPT stand-in answered (the G
# path), the stand-in is shorter than a real answer, so the JEV requests look smaller than they will be (measured: about
# 0.016 USD real against 0.008 estimated); such a set's suggested JEV sub-budget takes its upper bound twice
JEV_AFTER_STAND_IN = 2
MICRO = Decimal("0.000001")
_DIGEST = re.compile(r":[0-9a-f]{8,}.*$")
STORE_COPY = store_copies.ESTIMATE_STORE  # 290: one name, which the imports leave out
NATIVE_DIR = "native"  # the native readings' evidence beside a store (`jav/documents/native_results.py`)
WITHHELD_NOTE = ("An estimate: the provider keys are withheld on purpose and every live call is answered by a stand-in, so "
                 "a note below that a key is missing is this estimate's own doing.")


class EstimateRefused(ValueError):
    """The estimate cannot run as asked (an engine it does not cover, no store, no JEV model version)."""


def family(step_id: str) -> str:
    """The kind of a GPT call: its step without the request's digest (`openai:extract_llm:invoice_hu:<hex>` ->
    `openai:extract_llm:invoice_hu`)."""
    return _DIGEST.sub("", step_id)


@dataclass
class GptCall:
    golden: str
    family: str
    reserve_usd: Decimal
    chars: int = 0
    refused: int = 0  # stand-in answers the call's own validation refused


@dataclass
class _Gpt:
    calls: list[GptCall] = field(default_factory=list)
    reused: dict[str, int] = field(default_factory=dict)  # per golden set: GPT calls answered from earlier answers
    outside: int = 0  # GPT requests outside the call log (a caller that skips `calls.invoke`)
    current: GptCall | None = None
    golden: str = ""


# --- the GPT stand-in --------------------------------------------------------------------------------------------------

def plain(schema: dict[str, Any], defs: dict[str, Any] | None = None) -> Any:
    """The plainest full value a JSON schema admits: every field filled (a value that may be null is not, a list has
    one item), the first of a choice, the schema's own default, a one-letter string, the least number. Filled, so the
    steps after a GPT answer ask what they would ask of a real one (an empty answer would skip them)."""
    defs = schema.get("$defs", {}) if defs is None else defs
    if "$ref" in schema:
        return plain(defs[str(schema["$ref"]).rsplit("/", 1)[-1]], defs)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            filled = [o for o in schema[key] if o.get("type") != "null"]
            return plain(filled[0], defs) if filled else None
    if "allOf" in schema:
        return plain(schema["allOf"][0], defs)
    kind = schema.get("type")
    if isinstance(kind, list):
        filled = [k for k in kind if k != "null"]
        return plain({**schema, "type": filled[0]}, defs) if filled else None
    if kind == "object":
        return {k: plain(v, defs) for k, v in schema.get("properties", {}).items()}
    if kind == "array":
        return [plain(schema.get("items", {}), defs) for _ in range(max(int(schema.get("minItems", 0)), 1))]
    if kind == "string":
        dated = {"date": "2026-01-01", "date-time": "2026-01-01T00:00:00Z"}.get(schema.get("format", ""))
        return dated or "x" * max(int(schema.get("minLength", 0)), 1)
    if kind in ("integer", "number"):
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    return None


def _request_chars(messages: Sequence[Any], info: Any) -> int:
    """The request's size as sent: every message part's text, each request's instructions (once: the model's own
    `info.instructions` repeats the last request's) and the answer's schema."""
    chars = 0
    for message in messages:
        chars += len(getattr(message, "instructions", None) or "")
        for part in getattr(message, "parts", ()):
            content = getattr(part, "content", None)
            if content is not None:
                chars += len(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str))
    params = info.model_request_parameters
    if params.output_object is not None:
        chars += len(json.dumps(params.output_object.json_schema, ensure_ascii=False))
    for tool in params.output_tools:
        chars += len(json.dumps(tool.parameters_json_schema, ensure_ascii=False))
    return chars


def stand_in_model(gpt: _Gpt, expected_output: Callable[[str], int]) -> Any:
    """The GPT stand-in: notes the request's size on the call it belongs to and answers with `plain`."""
    from pydantic_ai.messages import ModelResponse, RetryPromptPart, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai.usage import RequestUsage

    def respond(messages: list[Any], info: Any) -> ModelResponse:
        call = gpt.current
        chars = _request_chars(messages, info)
        if call is None:
            gpt.outside += 1
        elif any(isinstance(p, RetryPromptPart) for m in messages for p in getattr(m, "parts", ())):
            call.refused += 1
        elif not call.chars:
            call.chars = chars
        params = info.model_request_parameters
        if params.output_object is not None:
            parts: list[Any] = [TextPart(json.dumps(plain(params.output_object.json_schema)))]
        elif params.output_tools:
            parts = [ToolCallPart(params.output_tools[0].name, plain(params.output_tools[0].parameters_json_schema))]
        else:
            parts = [TextPart("stand-in")]
        tokens_in = int(Decimal(chars) * jev_estimate.TOKENS_PER_CHAR)
        out = expected_output(call.family if call else "")
        return ModelResponse(parts=parts, usage=RequestUsage(input_tokens=tokens_in, output_tokens=out),
                             model_name=config.OPENAI_MODEL)

    return FunctionModel(respond, model_name=config.OPENAI_MODEL)


@contextlib.contextmanager
def counting_gpt(gpt: _Gpt) -> Iterator[None]:
    """Every GPT call through the call log is noted: a live one (its call reaches the stand-in) with its reservation,
    a reused one (an earlier answer, no call) by its kind."""
    real = calls.invoke

    def invoke(*, step_id: str, provider: str, max_cost_usd: Decimal, fn: Callable[[], Any],
               lean: tuple[Decimal, Callable[[], Any]] | None = None, **kwargs: Any) -> Any:
        if provider != "openai":
            return real(step_id=step_id, provider=provider, max_cost_usd=max_cost_usd, fn=fn, lean=lean, **kwargs)
        sent: list[bool] = []

        def counted(bound: Decimal, call_fn: Callable[[], Any]) -> Callable[[], Any]:
            def run() -> Any:
                sent.append(True)
                gpt.current = GptCall(gpt.golden, family(step_id), Decimal(str(bound)))
                gpt.calls.append(gpt.current)
                try:
                    return call_fn()
                finally:
                    gpt.current = None
            return run

        result = real(step_id=step_id, provider=provider, max_cost_usd=max_cost_usd, fn=counted(max_cost_usd, fn),
                      lean=(lean[0], counted(lean[0], lean[1])) if lean else None, **kwargs)
        if not sent:
            gpt.reused[gpt.golden] = gpt.reused.get(gpt.golden, 0) + 1
        return result

    calls.invoke = invoke
    try:
        yield
    finally:
        calls.invoke = real


# --- the round ---------------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def native_judge_stood_in(adapter: jev_estimate.EstimatingAdapter) -> Iterator[None]:
    """The native readings' path makes its own JEV adapter, over its own answers beside the store
    (`native_processing.interpret`): while the round runs, that adapter is a stand-in too, counted with the set."""
    from jav.ai import engine

    real = engine.judge_adapter

    def judge_adapter(judge: str) -> type:
        cls = real(judge)
        if judge != "jev":  # OpenAI Decisions is refused as the estimate's engine
            return cls

        class StandIn(jev_estimate.EstimatingAdapter):
            cache_subdir = getattr(cls, "cache_subdir", "")

            def __init__(self, cache_dir: Path | None = None, **_kwargs: Any) -> None:
                super().__init__(adapter.model, cache_dir if cache_dir is not None else adapter.cache_dir)
                self.step = adapter.step
                self.requests = adapter.requests  # one count with the set's own JEV questions

        return StandIn

    engine.judge_adapter = judge_adapter
    try:
        yield
    finally:
        engine.judge_adapter = real


@contextlib.contextmanager
def keys_withheld() -> Iterator[None]:
    """The provider keys leave the process's environment while the round runs (every key getter reads it at call
    time), so a call around the stand-ins fails instead of spending."""
    saved = {k: os.environ.pop(k) for k in KEY_VARS if k in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def output_history(conn: sqlite3.Connection) -> dict[str, tuple[Decimal, int]]:
    """Per kind of GPT call, the mean and the largest output in tokens of its answered calls in the call log."""
    seen: dict[str, list[int]] = {}
    for step_id, tokens in conn.execute("SELECT step_id, output_tokens FROM invocations WHERE provider='openai' AND "
                                        "status='succeeded' AND output_tokens IS NOT NULL"):
        seen.setdefault(family(step_id), []).append(int(tokens))
    return {k: (Decimal(sum(v)) / len(v), max(v)) for k, v in seen.items()}


def _copy_store(source: Path, target: Path) -> None:
    """The store and the native readings' evidence beside it (`native/`: a reading the store names is read from the
    store's own folder, so a copy without it breaks the sets that read documents natively)."""
    with closing(sqlite3.connect(str(source), timeout=30)) as s, closing(sqlite3.connect(str(target))) as d:
        s.backup(d)
    if (native := source.parent / NATIVE_DIR).is_dir():
        shutil.copytree(native, target.with_name(NATIVE_DIR), dirs_exist_ok=True)


def _remove_copy(copy: Path) -> list[str]:
    """Removes the store copy and its native evidence; returns what could not be removed (it holds personal data)."""
    left: list[str] = []
    for path in (copy, copy.with_name(copy.name + "-wal"), copy.with_name(copy.name + "-shm")):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("estimate: the store copy %s could not be removed (%s: %s); remove it by hand, it holds "
                        "personal data", path, type(exc).__name__, exc)
            left.append(str(path))
    if (native := copy.with_name(NATIVE_DIR)).is_dir():
        try:
            shutil.rmtree(native)
        except OSError as exc:
            log.warning("estimate: the copied native evidence %s could not be removed (%s: %s); remove it by hand, it "
                        "holds personal data", native, type(exc).__name__, exc)
            left.append(str(native))
    holders = copy.with_name(calls.HOLDER_DIR)
    if holders.is_dir() and not any(holders.iterdir()):
        try:
            holders.rmdir()
        except OSError as exc:
            log.warning("estimate: the empty folder %s could not be removed (%s: %s)", holders, type(exc).__name__, exc)
    return left


def _usd(value: Decimal) -> Decimal:
    return value.quantize(MICRO)


def _gpt_summary(own: list[GptCall], reused: int, history: dict[str, tuple[Decimal, int]]) -> dict[str, Any]:
    price_in, price_out = (Decimal(str(p)) / Decimal(1_000_000) for p in config.openai_price(config.OPENAI_MODEL))
    every = list(history.values())
    mean_all = sum((m for m, _ in every), Decimal(0)) / len(every) if every else Decimal(0)
    max_all = max((x for _, x in every), default=0)
    expected = upper = Decimal(0)
    for call in own:
        mean, largest = history.get(call.family, (mean_all, max_all))
        expected += Decimal(call.chars) * jev_estimate.TOKENS_PER_CHAR * price_in + mean * price_out
        if not history:  # no answered GPT call to price an output from: the call's own reservation bounds it
            upper += call.reserve_usd
            continue
        upper += Decimal(call.chars) * jev_estimate.TOKENS_PER_CHAR_MAX * price_in + Decimal(largest) * price_out
    return {"live": len(own), "reused": reused, "live_chars": sum(c.chars for c in own),
            "expected_usd": _usd(expected), "upper_usd": _usd(upper),
            "max_reserve_usd": max((c.reserve_usd for c in own), default=Decimal(0)),
            "refused_stand_ins": sum(c.refused for c in own),
            "without_history": sorted({c.family for c in own if c.family not in history})}


def _suggested(part: dict[str, Any], factor: int = 1) -> Decimal:
    if not part["live"]:
        return Decimal(0)
    return (part["upper_usd"] * factor + part["max_reserve_usd"]).quantize(CENT, rounding=ROUND_CEILING)


def jev_after_stand_in(jev: dict[str, Any], gpt: dict[str, Any]) -> bool:
    """302: whether JEV judged what a GPT stand-in answered in the set (both went live there)."""
    return bool(jev["live"] and gpt["live"])


def suggestions(jev: dict[str, Any], gpt: dict[str, Any]) -> dict[str, Decimal]:
    """A set's suggested sub-budgets: each service's upper bound plus its largest reservation; 302: the JEV upper bound
    twice (`JEV_AFTER_STAND_IN`) where a GPT stand-in answered in the set (`jev_after_stand_in`)."""
    factor = JEV_AFTER_STAND_IN if jev_after_stand_in(jev, gpt) else 1
    return {"jev_usd": _suggested(jev, factor), "openai_usd": _suggested(gpt)}


def estimate_round(selected: list[goldens.Golden], *, engine: str = "jev", store_path: Path | None = None,
                   cache_dir: Path | None = None, out: Path | None = None) -> dict[str, Any]:
    """Runs the selected golden sets with the stand-ins and returns (and writes into `out`) what a paid round would
    call and spend, per set: `estimate.json`, `estimate.md` and the round's log."""
    if engine not in ENGINES:
        raise EstimateRefused(f"the estimate covers the engines {', '.join(ENGINES)}; for OpenAI Decisions: "
                              "python -m jav.evals.jev_estimate --decisions")
    try:  # 313 review: a disputes list that does not fit is refused before any stand-in run, as a round refuses it
        goldens.disputes("")
    except goldens.DisputeInvalid as exc:
        raise EstimateRefused(str(exc)) from exc
    source = Path(store_path) if store_path else store.current_path()
    if not source.is_file():
        raise EstimateRefused(f"no store at {source}")
    cache_dir = Path(cache_dir) if cache_dir else config.CACHE_DIR
    try:
        model = jev_estimate.concrete_model(cache_dir)
    except (OSError, KeyError, ValueError) as exc:
        if engine == "jev":
            raise EstimateRefused(f"the JEV model version the answers are saved under is not known in {cache_dir} "
                                  f"({type(exc).__name__}: {exc})") from exc
        model = config.JEV_MODEL
    started = datetime.now()
    out = out or config.RUNS_DIR / store_copies.estimate_folder("measure", started)
    out.mkdir(parents=True, exist_ok=True)
    copy = out / STORE_COPY
    left: list[str] = []
    try:
        _copy_store(source, copy)  # inside: a copy that stops half way is removed too
        with closing(sqlite3.connect(str(copy))) as c:
            history = output_history(c)
        result = _run(selected, engine, model, cache_dir, copy, out, history)
    finally:
        left = _remove_copy(copy)
    result["not_removed"] = left
    result["head"] = {"started_at": started.isoformat(timespec="seconds"), "engine": engine, "store": str(source),
                      "cache_dir": str(cache_dir), "jev_model": model, "gpt_model": config.OPENAI_MODEL,
                      "commit": git.head if (git := devstate.git_state()) else None, "measurement": False}
    (out / "estimate.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str) + "\n",
                                       encoding="utf-8")
    (out / "estimate.md").write_text(report(result) + "\n", encoding="utf-8")
    return result


def _run(selected: list[goldens.Golden], engine: str, model: str, cache_dir: Path, copy: Path, out: Path,
         history: dict[str, tuple[Decimal, int]]) -> dict[str, Any]:
    adapter = jev_estimate.EstimatingAdapter(model, cache_dir)
    gpt = _Gpt()

    def expected_output(kind: str) -> int:
        every = list(history.values())
        mean = history[kind][0] if kind in history else (sum((m for m, _ in every), Decimal(0)) / len(every) if every else 0)
        return int(mean)

    options = goldens.Options(engine=engine, jev_budget_usd=NO_LIMIT, budget_usd=NO_LIMIT)
    raw_runs = config.RUNS_DIR
    before = set(raw_runs.glob("*.jsonl")) if raw_runs.is_dir() else set()
    sets: list[dict[str, Any]] = []
    with keys_withheld(), jev_estimate.only_adapter(adapter), native_judge_stood_in(adapter), \
            config.use_chat_model(lambda: stand_in_model(gpt, expected_output)), counting_gpt(gpt), \
            jev_estimate.runs_redirected(out, RAW_RUN_MODULES), store.use_store(copy), overall_budget.not_counted(), \
            answer_store.use_root(cache_dir), answer_store.not_saved(), \
            (out / "estimate.log").open("w", encoding="utf-8", newline="\n") as fh:
        print(WITHHELD_NOTE, file=fh, flush=True)
        try:
            for golden in selected:
                if not golden.engines:
                    continue  # asks no AI: free
                adapter.step = gpt.golden = golden.key
                print(f"\n## {golden.key}\n", file=fh, flush=True)
                t0 = time.perf_counter()
                with contextlib.redirect_stdout(fh), contextlib.redirect_stderr(fh):
                    outcome = goldens.measure_one(golden, options)  # one that breaks: an error row
                seconds = round(time.perf_counter() - t0, 1)
                sets.append({"key": golden.key, "cases": outcome.cases, "asks_ai": bool(golden.engines),
                             "without_result": outcome.without_result,
                             "refused": outcome.refused, "error": outcome.error, "seconds": seconds})
                print(f"{golden.key}: estimated ({seconds} s)", flush=True)
        finally:
            calls.release_holder()  # the copy's holder lock, so the copy and its folder can be removed
    after = set(raw_runs.glob("*.jsonl")) if raw_runs.is_dir() else set()
    jev = jev_estimate.summary(adapter.requests)["steps"]
    empty_jev = {"requests": 0, "cached": 0, "live": 0, "live_chars": 0, "expected_usd": Decimal(0),
                 "upper_usd": Decimal(0), "max_reserve_usd": Decimal(0)}
    for s in sets:
        s["jev"] = {k: jev.get(s["key"], empty_jev)[k] for k in empty_jev}
        s["gpt"] = _gpt_summary([c for c in gpt.calls if c.golden == s["key"]], gpt.reused.get(s["key"], 0), history)
        s["suggested"] = suggestions(s["jev"], s["gpt"])
        s["jev_after_stand_in"] = jev_after_stand_in(s["jev"], s["gpt"])  # 302: the report says the doubling
        # its figures count only what ran before it stopped; a case without a result failed somewhere, and the calls
        # after that point are not counted either
        # a set of an AI engine that found no case was not estimated at all (the type recognition without the legacy
        # project); its 0 is not a free round's figure
        s["no_case"] = bool(s.get("asks_ai") and not s["cases"] and not (s["error"] or s["refused"]))
        s["complete"] = not (s["error"] or s["refused"] or s["without_result"] or s["no_case"])
    return {"sets": sets, "outside_call_log": gpt.outside,
            "written_into_runs": sorted(p.name for p in after - before)}


def incomplete(result: dict[str, Any]) -> bool:
    """Whether the estimate falls short: a set broke off, was refused, left cases without a result or (an AI engine's
    set) found no case at all (302: said here too; `estimate_round` marks it incomplete), a GPT request
    went outside the call log (its cost is in no set), a raw file of stand-in answers landed in runs/ (a report would
    take it for the latest run), or a copy holding personal data stays."""
    return (bool(result.get("not_removed")) or bool(result.get("outside_call_log"))
            or bool(result.get("written_into_runs")) or any(not s.get("complete", True) for s in result["sets"]))


def report(result: dict[str, Any]) -> str:
    head = ("| set | cases | JEV live / asked | JEV expected USD | JEV upper USD | GPT live / reused | GPT expected USD | "
            "GPT upper USD | largest reservation USD (JEV / GPT) | suggested sub-budget USD (JEV / OpenAI) | note |")
    lines = [head, "|" + "---|" * 11]
    total = {k: Decimal(0) for k in ("je", "ju", "ge", "gu", "sj", "so")}
    for s in result["sets"]:
        j, g, sug = s["jev"], s["gpt"], s["suggested"]
        note = "; ".join(x for x in (not s.get("complete", True) and "incomplete, not in the total",
                                     s.get("no_case") and "no case found: is the legacy project reachable "
                                                          "(JAV_LEGACY_ROOT)?",
                                     s.get("without_result") and f"{s['without_result']} cases without a result: the "
                                                                 "calls after their failure are not counted",
                                     s["refused"] and f"refused: {s['refused']}", s["error"] and f"error: {s['error']}",
                                     g["refused_stand_ins"] and f"{g['refused_stand_ins']} stand-in answers refused",
                                     s.get("jev_after_stand_in") and f"JEV sub-budget at {JEV_AFTER_STAND_IN}x the upper "
                                                                       "bound: JEV judges GPT stand-in answers",
                                     g["without_history"] and f"no history: {', '.join(g['without_history'])}") if x)
        lines.append(f"| {s['key']} | {s['cases']} | {j['live']} / {j['requests']} | {j['expected_usd']} | "
                     f"{j['upper_usd']} | {g['live']} / {g['reused']} | {g['expected_usd']} | {g['upper_usd']} | "
                     f"{j['max_reserve_usd']} / {g['max_reserve_usd']} | {sug['jev_usd']} / {sug['openai_usd']} | {note} |")
        if not s.get("complete", True):
            continue
        for k, v in (("je", j["expected_usd"]), ("ju", j["upper_usd"]), ("ge", g["expected_usd"]), ("gu", g["upper_usd"]),
                     ("sj", sug["jev_usd"]), ("so", sug["openai_usd"])):
            total[k] += Decimal(v)
    lines.append(f"| total | | | {total['je']} | {total['ju']} | | {total['ge']} | {total['gu']} | | "
                 f"{total['sj']} / {total['so']} | |")
    tail = []
    if result.get("outside_call_log"):
        tail.append(f"GPT requests outside the call log: {result['outside_call_log']} (a caller that skips calls.invoke)")
    if result.get("not_removed"):
        tail.append(f"Not removed, it holds personal data (remove it by hand): {', '.join(result['not_removed'])}")
    if result.get("written_into_runs"):
        tail.append(f"Raw files written into runs/ meanwhile: {', '.join(result['written_into_runs'])}")
    return "\n".join(lines + ([""] + tail if tail else []))
