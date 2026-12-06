"""The golden sets in one registry, measured by one command (188, plan 185 T3a).

Plain-language summary: a golden set is a list of cases whose right answer is known in advance; measuring the system
on it shows how many answers come out as expected. Until now every golden set had its own command: the data points
of a type pack, the type recognition, the email intent and the reconciliation. This registry lists every golden set
in one place, and `python -m jav.cli measure` measures them with one command, the same way, with one receipt.

Where the golden sets come from:

- the data points: every type pack with cases in the legacy golden manifest or among the synthetic cases
  (`configs/golden_synthetic.json`), on each of its paths (S, G); they follow from the type packs, so nothing is
  registered by hand;
- the type recognition and the email intent: the two flows' golden sets, described here; 190: the quote request's
  invented emails, their intent and the requests read from them (`jav/evals/evals_quotes.py`);
- a logic pack: the golden sets of its domain's measurement modules, which the domain module names (`GOLDENS`, 204),
  as the reconciliation's and the quote's (`jav/domains/finance/goldens.py`, `jav/domains/quotes/goldens.py`); this registry imports
  them by name, so a logic pack's own module never imports the measurement layer;
- 197: the general facts of a held-out family (`configs/golden_facts.json`, `jav/evals/evals_facts.py`): a type pack's
  legacy golden documents with the pack withheld, as a document of an unknown type continues.

A golden set is measured by the same function its own command calls, with the same arguments
(`tests/test_golden_commands_188.py`), so the raw run files, their names and the reports stay comparable with the
earlier measurements. The one intended difference: the incoming money kinds can be measured without a budget too, from
earlier answers, which their own command refuses (158).

Budget (160): without a budget only earlier answers count (the JEV cache, the call log's earlier answers), so a round
over every golden set is free; a case without an earlier answer is left without a result and counted. A paid round
measures exactly one golden set that asks AI, so the owner's sub-budget belongs to that set alone.

A round writes the sets' own reports into one log (`runs/<stamp>_measure.log`) and one receipt
(`runs/<stamp>_measure.jsonl`: the commit, whether the working tree was clean and the options, then one line per set
with its counts and the raw run files it wrote), and prints one line per set.

Layer: business module (the registry and the round); the measuring functions are imported where they run, a domain's
measurement module by its name (204, as `jav.service.api.service_modules` adds a domain's service modules).
"""

from __future__ import annotations

import contextlib
import logging
import importlib
import json
import time
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable

from jav.ai import engine as engines
from jav.core import cfg, providers, values
from jav.core.config import RUNS_DIR

log = logging.getLogger(__name__)

LAYERS = ("datapoints", "type", "intent", "rules", "logic_pack", "process_pack")  # 231: a process pack's too; D-c7h: the rules
ENGINES = tuple(engines.ids())  # 265: every engine of the registry (until then "jev", "gpt")
JUDGED = tuple(e for e in ENGINES if engines.get(e).judged)  # the engines a judgement service answers (the S path's)
SYNTHETIC = "synthetic"
RECEIPT = "measure"

S_NEEDS_JEV = ("the S path needs a judgement service (it chooses among the candidates the code finds): measure it with "
               f"--engine {' or '.join(JUDGED)}, or measure the G path")


class UnknownGolden(LookupError):
    """A selector that names no golden set."""


class RoundRefused(ValueError):
    """A round that cannot run as asked: a paid round of more than one golden set or of one that asks no AI, or a
    round that asks again without a budget."""


@dataclass(frozen=True)
class Options:
    """How a round measures.

    - `engine`: the AI engine (`configs/engines.json`): "jev" (JEV, and GPT where the path asks it: the G path's
      extraction), "decisions" (OpenAI Decisions in JEV's place, 265) or "gpt" (GPT alone, 160-D);
    - `use_cache`: False asks every question again (live calls, so it needs a budget);
    - `jev_again` (231, F1): asks the judgement service again without its cache but reuses the earlier GPT answers, so
      the G path's check can be measured again, and its determinism measured (a live call, so it needs the service's
      budget; only a set that runs the data points' flow takes it);
    - `jev_budget_usd`, `budget_usd`: the owner's sub-budgets for JEV and OpenAI (OpenAI Decisions spends from
      OpenAI's, 265); without them earlier answers only.
    """

    engine: str = "jev"
    use_cache: bool = True
    jev_budget_usd: Decimal | None = None
    budget_usd: Decimal | None = None
    jev_again: bool = False

    def __post_init__(self) -> None:
        if self.engine not in ENGINES:
            raise ValueError(f"unknown engine {self.engine!r}: one of {ENGINES}")
        if self.jev_again and (self.engine not in JUDGED or not self.use_cache):
            raise RoundRefused("asking the judgement service again keeps the earlier GPT answers: it takes an engine "
                               f"with one ({', '.join(JUDGED)}) and not --no-cache")

    @property
    def jev_cache(self) -> bool:
        """Whether JEV answers from its cache (231, F1: not when it is asked again)."""
        return self.use_cache and not self.jev_again

    @property
    def reuse_kwargs(self) -> dict[str, bool]:
        """231 (F1): the earlier GPT answers stay reused when JEV is asked again (otherwise as the set's own command)."""
        return {"reuse": True} if self.jev_again else {}

    @property
    def judged(self) -> bool:
        """Whether a judgement service answers the engine's typed questions (265; until then `jev`)."""
        return engines.get(self.engine).judged

    @property
    def budgeted(self) -> bool:
        return self.jev_budget_usd is not None or self.budget_usd is not None

    def answering_budget(self, what: str) -> tuple[Decimal | None, str | None]:
        """The budget of a golden set whose command takes one budget, for the engine that answers: (the budget, None),
        or (None, why it is refused) when only the other engine's budget is given, so a budget is never moved over."""
        given = {"jev": (self.jev_budget_usd, "--jev-budget-usd"), "openai": (self.budget_usd, "--budget-usd")}
        pool = providers.budget_of(engines.get(self.engine).answerer)  # 265: OpenAI Decisions answers from OpenAI's
        mine, flag = given[pool]
        if mine is None and any(b is not None for p, (b, _) in given.items() if p != pool):
            return None, f"{what} with {self.engine} takes its budget from {flag}"
        return mine, None


@dataclass(frozen=True)
class Outcome:
    """What the measurement of one golden set counted.

    - `cases`: the cases measured; `answered`: those with a result (the rest had no earlier answer, ran out of budget
      or failed);
    - `right` of `scored`: the judgements as expected, counted in `unit`: "fields" (a type pack's scored fields without
      the informational ones, as in the golden report's total), "cases" (one judgement per case) or "judgements" (190:
      the quote requests' fields, numbers of items and item quantities) or "values" (197: the expected values found
      among the general facts);
    - `refused`: why the set was not measured as asked (nothing was run); `error`: why its measurement broke off;
    - `failures`: the cases a code-only golden set got wrong, with what differed;
    - `disputed` (313): the cases whose label the owner disputed (`configs/golden_disputes.json`), with the label and
      what the system gave: shown apart, counted neither right nor wrong (a case with a result still counts as
      answered); `stale_disputes`: a dispute that no longer holds: one naming a case the set does not hold now, or
      one whose case has another golden label now (that case counts again).
    """

    cases: int = 0
    answered: int = 0
    right: int = 0
    scored: int = 0
    unit: str = "cases"
    refused: str | None = None
    error: str | None = None
    failures: tuple[str, ...] = ()
    disputed: tuple[str, ...] = ()
    stale_disputes: tuple[str, ...] = ()

    @property
    def without_result(self) -> int:
        return self.cases - self.answered


@dataclass(frozen=True)
class Golden:
    """One golden set.

    - `key`: its name in the command: `datapoints:<type>:<path>[:synthetic]`, `types`, `intents` or
      `<logic pack kind>:<name>`;
    - `layer`: one of `LAYERS`; `owner`: the type pack, the flow or the logic pack it measures; `what`: one sentence;
    - `engines`: the engines it can be measured with (`ENGINES`); none: code only, it asks no AI and is always free;
    - `count()`: its number of cases, without measuring;
    - `measure(options)`: measures it, printing its own report, and returns the `Outcome`;
    - `module`: the module that describes it;
    - `jev_again` (231, F1): whether it can ask JEV again while keeping the earlier GPT answers (`Options.jev_again`);
    - `suggests` (320): a code-only set that measures how good a suggestion is (the batch scan split's boundaries), so a
      case it gets wrong is a figure to follow, not a failure of the code (`_exit_code`).
    """

    key: str
    layer: str
    owner: str
    what: str
    engines: tuple[str, ...]
    count: Callable[[], int]
    measure: Callable[[Options], Outcome]
    module: str
    jev_again: bool = False
    suggests: bool = False

    def __post_init__(self) -> None:
        if not self.key or any(ch.isspace() for ch in self.key):
            raise ValueError(f"golden set key {self.key!r}: a name without spaces")
        if self.layer not in LAYERS:
            raise ValueError(f"golden set {self.key!r}: unknown layer {self.layer!r}, one of {LAYERS}")
        if not set(self.engines) <= set(ENGINES):
            raise ValueError(f"golden set {self.key!r}: unknown engine in {self.engines}, one of {ENGINES}")


# --- the data points of the type packs ---------------------------------------------------------------------------------


def _datapoint_outcome(rows: list[dict[str, Any]], type_key: str) -> Outcome:
    """200: a case the budget refused has no result even when it returned data points (the S path goes on with every
    field empty when JEV is refused), as the golden command reports it (`eval_report.budget_skips`)."""
    from jav.evals.eval_report import budget_skips
    from jav.ai.typepack import get as get_pack

    strict = get_pack(type_key).strict_scored
    skipped = set(budget_skips(rows))
    with_result = [r for r in rows if r.get("datapoints") is not None and str(r.get("case_id")) not in skipped]
    vals = [r["scores"][f] for r in with_result for f in strict if r["scores"].get(f) is not None]
    return Outcome(cases=len(rows), answered=len(with_result), right=sum(vals), scored=len(vals), unit="fields")


def _datapoint_golden(type_key: str, arm: str, *, synthetic: bool) -> Golden:
    """A type pack's data points on one path, on the legacy golden set or on its synthetic cases, measured as
    `golden --arm <arm> --type <type> [--synthetic]` measures them."""
    from jav.evals import evals
    from jav.core import cfg

    def count() -> int:
        if synthetic:
            return sum(1 for c in cfg.load("golden_synthetic")["cases"] if c["type_key"] == type_key)
        return evals.count_cases(type_key)

    def measure(options: Options) -> Outcome:
        from jav.flows.flow import run_one

        if arm == "S" and not options.judged:
            return Outcome(unit="fields", refused=S_NEEDS_JEV)
        cases = evals.load_synthetic_cases(type_key) if synthetic else None
        if synthetic and not cases:
            return Outcome(unit="fields", refused=f"no synthetic case for {type_key}")
        rows = evals.golden(arm, run_one, cases=cases, tracker=False, use_cache=options.jev_cache, type_key=type_key,
                            engine=options.engine, budget_usd=options.budget_usd, jev_budget_usd=options.jev_budget_usd,
                            label=SYNTHETIC if synthetic else "golden", **options.reuse_kwargs)
        return _datapoint_outcome(rows, type_key)

    where = "its synthetic cases (configs/golden_synthetic.json)" if synthetic else "the legacy golden documents"
    return Golden(key=f"datapoints:{type_key}:{arm}" + (f":{SYNTHETIC}" if synthetic else ""), layer="datapoints",
                  owner=type_key, what=f"the data points of {type_key} on the {arm} path, on {where}",
                  engines=JUDGED if arm == "S" else ENGINES, count=count, measure=measure, module=__name__,
                  jev_again=True)


def datapoint_goldens() -> list[Golden]:
    """Every type pack with golden cases, on each of its paths: the legacy golden set first, then the synthetic cases."""
    from jav.ai import typepack

    out: list[Golden] = []
    for type_key in typepack.extractable_keys():
        arms = typepack.get(type_key).arms
        for synthetic in (False, True):
            for arm in ("S", "G"):
                if arm in arms:
                    golden = _datapoint_golden(type_key, arm, synthetic=synthetic)
                    if golden.count():
                        out.append(golden)
    return out


# --- the two flows: the type recognition and the email intent ----------------------------------------------------------


# 313 (the owner's decision of 2026-12-05): the sets measured one judgement per case, the only ones a dispute fits
DISPUTABLE = ("types", "intents", "quotes:intents")


class DisputeInvalid(ValueError):
    """313: `configs/golden_disputes.json` does not fit: not a list of disputes, an entry that is not an object, a
    field missing or not a text, a set that takes no dispute, or a case disputed twice."""


DISPUTE_FIELDS = ("set", "case", "label", "decided", "why")


def disputes(set_key: str) -> dict[str, dict[str, Any]]:
    """313: the disputed cases of a golden set by their case id (`configs/golden_disputes.json`); `DisputeInvalid` for
    a list that does not fit (every entry is checked, whichever set is asked), so a round refuses it by name before
    anything is measured instead of counting a set wrongly or failing after a paid run."""
    data = cfg.load("golden_disputes")
    entries = data.get("disputes") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise DisputeInvalid("configs/golden_disputes.json holds no list of disputes ('disputes')")
    out: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str]] = set()
    for d in entries:
        if not isinstance(d, dict):
            raise DisputeInvalid(f"a dispute in configs/golden_disputes.json is not an object: {d!r}")
        missing = [k for k in DISPUTE_FIELDS if not isinstance(d.get(k), str) or not d[k].strip()]
        if missing:
            raise DisputeInvalid(f"a dispute in configs/golden_disputes.json lacks {', '.join(missing)} (each a text): {d}")
        if d["set"] not in DISPUTABLE:
            raise DisputeInvalid(f"the set {d['set']} takes no dispute (only {', '.join(DISPUTABLE)}, measured one "
                                 f"judgement per case): {d['case']}")
        if (d["set"], d["case"]) in seen:
            raise DisputeInvalid(f"the case {d['case']} of the set {d['set']} is disputed twice in "
                                 "configs/golden_disputes.json")
        seen.add((d["set"], d["case"]))
        if d["set"] == set_key:
            out[d["case"]] = d
    return out


def _case_outcome(rows: list[dict[str, Any]], set_key: str) -> Outcome:
    """One judgement per case; 313: a disputed case is shown apart and counted neither right nor wrong. A dispute
    holds only while the case keeps the label it disputes: a case whose golden label is another now counts again,
    and the dispute is said to be stale, as is one naming a case the set no longer holds."""
    named = disputes(set_key)
    moved: dict[str, Any] = {r["case_id"]: r.get("expected") for r in rows
                             if r.get("case_id") in named and r.get("expected") != named[r["case_id"]]["label"]}
    apart = {case: d for case, d in named.items() if case not in moved}
    answered = [r for r in rows if r.get("got") is not None]
    scored = [r for r in answered if r.get("case_id") not in apart]
    disputed = tuple(f"{r['case_id']} (labelled {apart[r['case_id']]['label']}, got {r.get('got') or 'no result'})"
                     for r in rows if r.get("case_id") in apart)
    held = {r.get("case_id") for r in rows}
    stale = tuple(sorted([f"{case} (not in the set now)" for case in named if case not in held]
                         + [f"{case} (labelled {now} now, the dispute names {named[case]['label']}; counted)"
                            for case, now in moved.items()])) if rows else ()  # no case found: nothing to say
    return Outcome(cases=len(rows), answered=len(answered), right=sum(r["got"] == r["expected"] for r in scored),
                   scored=len(scored), disputed=disputed, stale_disputes=stale)


def _count_types() -> int:
    from jav.evals import evals_detect

    return len(evals_detect.load_detect_cases())


def _measure_types(options: Options) -> Outcome:
    """As `detect-golden` measures it: one budget, the answering engine's."""
    from jav.evals import evals_detect

    budget, refused = options.answering_budget("the type recognition")
    if refused:
        return Outcome(refused=refused)
    return _case_outcome(evals_detect.detect_golden(use_cache=options.use_cache, engine=options.engine, descriptions=True,
                                                    budget_usd=budget, cases=None, label="golden"), "types")


def _count_intents() -> int:
    from jav.evals import evals_email

    return evals_email.count_cases()


def _measure_intents(options: Options) -> Outcome:
    """As `email-golden` measures it."""
    from jav.evals import evals_email

    return _case_outcome(evals_email.email_golden(use_cache=options.use_cache, limit=None, engine=options.engine,
                                                  budget_usd=options.budget_usd,
                                                  jev_budget_usd=options.jev_budget_usd), "intents")


def _count_quote_intents() -> int:
    from jav.evals import evals_quotes

    return evals_quotes.count_intents()


def _measure_quote_intents(options: Options) -> Outcome:
    from jav.evals import evals_quotes

    return _case_outcome(evals_quotes.quote_intents(use_cache=options.use_cache, engine=options.engine,
                                                    budget_usd=options.budget_usd, jev_budget_usd=options.jev_budget_usd),
                         "quotes:intents")


def _count_quote_requests() -> int:
    from jav.evals import evals_quotes

    return evals_quotes.count_requests()


def _measure_quote_requests(options: Options) -> Outcome:
    from jav.evals import evals_quotes

    rows = evals_quotes.quote_requests(use_cache=options.use_cache, engine=options.engine, budget_usd=options.budget_usd,
                                       jev_budget_usd=options.jev_budget_usd)
    right, scored = evals_quotes.judgements(rows)
    return Outcome(cases=len(rows), answered=sum(1 for r in rows if r.get("score")), right=right, scored=scored,
                   unit="judgements")


def _split_golden(name: str) -> Golden:
    """320: a batch scan split's golden set (`jav/evals/split_golden.py`): the code's boundary suggestion against the
    legacy project's page-level ground truth; code only, always free."""
    from jav.evals import split_golden

    def count() -> int:
        return len(split_golden.cases(name))

    def measure(options: Options) -> Outcome:
        found = split_golden.measure(name)
        return Outcome(cases=found["cases"], answered=found["read"], right=found["right"], scored=found["read"],
                       unit="cases", failures=tuple(found["failures"]))

    return Golden(key=f"split:{name}", layer="type", owner="doc_detect", what=split_golden.SETS[name][1], engines=(),
                  count=count, measure=measure, module="jav.evals.split_golden", suggests=True)


FLOW_GOLDENS = (
    Golden(key="types", layer="type", owner="doc_detect", what="the document type recognition on the legacy golden "
           "documents", engines=ENGINES, count=_count_types, measure=_measure_types, module=__name__),
    _split_golden("composites"),
    _split_golden("statements"),
    Golden(key="intents", layer="intent", owner="email_intent", what="the email intent on the legacy golden emails",
           engines=ENGINES, count=_count_intents, measure=_measure_intents, module=__name__),
    # 190 (plan 189 A2g): the quote request's invented golden set (configs/golden_quotes.json, jav/evals/evals_quotes.py)
    Golden(key="quotes:intents", layer="intent", owner="email_intent", what="the email intent on the invented quote "
           "request emails", engines=ENGINES, count=_count_quote_intents, measure=_measure_quote_intents, module=__name__),
)
# 190: the quote requests read from the same emails, with the type packs' data points (the registry's layer order)
QUOTE_GOLDENS = (
    Golden(key="quotes:requests", layer="datapoints", owner="quote_request", what="the quote requests read from the "
           "invented emails' text and attachments", engines=ENGINES, count=_count_quote_requests,
           measure=_measure_quote_requests, module=__name__),
)


# 197 (plan 197 K1): the general facts of each held-out family, with the data points (the registry's layer order)


def _fact_golden(family: str) -> Golden:
    from jav.evals import evals_facts

    def measure(options: Options) -> Outcome:
        rows = evals_facts.measure(family, engine=options.engine, use_cache=options.use_cache, budget_usd=options.budget_usd,
                                   jev_budget_usd=options.jev_budget_usd)
        t = evals_facts.totals(rows)
        return Outcome(cases=t["documents"], answered=t["answered"], right=t["found"], scored=t["expected"], unit="values")

    return Golden(key=f"facts:{family}", layer="datapoints", owner="native",
                  what=f"the general facts of {family}'s legacy golden documents, its type pack withheld",
                  engines=ENGINES, count=lambda: evals_facts.count(family), measure=measure, module=__name__)


def fact_goldens() -> list[Golden]:
    from jav.evals import evals_facts

    return [g for g in (_fact_golden(family) for family in evals_facts.families()) if g.count()]


# 197 (plan 197 K2c): a taught type's candidate pack on its family's evaluation half (its draft learnt from the
# development half), on the G path, scored as the data point golden sets are: `taught:<key>:evaluation`, and
# `taught:<key>:development` on its own development half, an in-sample check before the evaluation (a draft is
# corrected from that half only); each half is named, so one selector never names both


def _taught_golden(key: str, half: str = "evaluation") -> Golden:
    from dataclasses import replace

    from jav.evals import evals, evals_facts, type_teaching

    family = type_teaching.load_draft(key).family

    def cases() -> list:
        return [replace(fc.case, type_key=key) for fc in evals_facts.cases(family) if fc.half == half]

    def count() -> int:
        try:
            return len(cases())
        except OSError:
            return 0

    def measure(options: Options) -> Outcome:
        from jav.flows.flow import run_one

        rows = evals.golden("G", run_one, cases=cases(), tracker=False, use_cache=options.jev_cache, type_key=key,
                            engine=options.engine, budget_usd=options.budget_usd, jev_budget_usd=options.jev_budget_usd,
                            label="taught" if half == "evaluation" else "taught_development", **options.reuse_kwargs)
        return _datapoint_outcome(rows, key)

    own = " (its own training examples: an in-sample check)" if half == "development" else ""
    return Golden(key=f"taught:{key}:{half}", layer="datapoints", owner=key,
                  what=f"the taught type {key} on the {family} family's {half} half{own}, on the G path",
                  engines=ENGINES, count=count, measure=measure, module=__name__, jev_again=True)


def taught_goldens() -> list[Golden]:
    """Every taught draft whose candidate pack exists."""
    from jav.evals import type_teaching
    from jav.ai import typepack

    packs = set(typepack.keys())
    keys = [p.stem for p in sorted(type_teaching.DRAFTS_DIR.glob("*.json")) if p.stem in packs]
    return [g for g in (_taught_golden(k, half) for k in keys for half in ("development", "evaluation")) if g.count()]


# --- the logic packs' golden sets, from the domains' measurement modules -----------------------------------------------


def measurement_modules() -> list[str]:
    """204 (plan G-process-core R1h): the domains' measurement modules, by name (each domain module's `GOLDENS`, as `jav.cli`
    reads its `COMMANDS`; a domain without golden sets names none), in the domains' order."""
    from jav.domains import DOMAINS

    return [name for domain in DOMAINS for name in getattr(importlib.import_module(domain), "GOLDENS", ())]


def logic_pack_goldens() -> list[Golden]:
    """The golden sets of the domains' measurement modules (204; until then each logic pack named its own in its
    registration, so its module imported this registry), in their logic packs' registration order as before, then
    (231) the process packs'. Each is a logic pack's, owned by a registered pack and named `<kind>:<name>`, or a process
    pack's, owned by a pack that names it among its golden sets; otherwise the registry refuses to list."""
    from jav.app import logic_packs, process_packs, registrations

    registrations.load_all()
    logic = [pack.kind for pack in logic_packs.packs()]
    named = {pack.id: set(pack.goldens) for pack in process_packs.packs()}
    order = {owner: i for i, owner in enumerate([*logic, *(p for p in named if p not in logic)])}
    found: list[Golden] = []
    for name in measurement_modules():
        for golden in importlib.import_module(name).GOLDENS:
            owned = (golden.layer == "logic_pack" and golden.owner in logic and golden.key.startswith(f"{golden.owner}:")
                     or golden.layer == "process_pack" and golden.key in named.get(golden.owner, ()))
            if not owned:
                raise ValueError(f"{name}: its golden set {golden.key!r} must be a registered logic pack's, owned by "
                                 "it and named <kind>:<name>, or a process pack's that names it")
            found.append(golden)
    return sorted(found, key=lambda g: order[g.owner])


# 231 (stage D, D-c7h): the rule proposals from the invented insurer's condition documents (`jav/evals/rule_proposal_golden.py`)


def _count_rule_proposals() -> int:
    from jav.evals import rule_proposal_golden

    return rule_proposal_golden.count()


def _measure_rule_proposals(options: Options) -> Outcome:
    from jav.evals import rule_proposal_golden

    return rule_proposal_golden.measure(options)


RULE_GOLDENS = (
    Golden(key="rules:proposals", layer="rules", owner="rule_proposal", what="the rules proposed from the invented insurer's "
           "condition documents against the 16 a careful person reads", engines=ENGINES, count=_count_rule_proposals,
           measure=_measure_rule_proposals, module=__name__),
)


# 231 (stage D, D-e3): the invented insurance application documents (`jav/evals/property_documents.py`)


def _count_property_documents() -> int:
    from jav.evals import property_documents

    return property_documents.count()


def _measure_property_documents(options: Options) -> Outcome:
    from jav.evals import property_documents

    return property_documents.measure(options)


AZ_DOCUMENTS = "golden_allianz_property_documents"  # 231 (U-A6): the real corporate property product's invented customers


def _count_allianz_documents() -> int:
    from jav.evals import property_documents

    return property_documents.count(AZ_DOCUMENTS)


def _measure_allianz_documents(options: Options) -> Outcome:
    from jav.evals import property_documents

    return property_documents.measure(options, name=AZ_DOCUMENTS)


PROPERTY_GOLDENS = (
    Golden(key="insurance_application:documents", layer="datapoints", owner="insurance_application",
           what="the 23 invented insurance application documents recognised and read with their type packs, and their "
                "sets' facts read from them", engines=ENGINES, count=_count_property_documents,
           measure=_measure_property_documents, module=__name__),
    Golden(key="insurance_application:allianz_documents", layer="datapoints", owner="insurance_application",
           what="the real corporate property product's 9 invented customer documents recognised and read with their type "
                "packs, and their sets' facts read into the product's catalogue", engines=ENGINES,
           count=_count_allianz_documents, measure=_measure_allianz_documents, module=__name__),
)


# --- the registry ------------------------------------------------------------------------------------------------------


def sets() -> list[Golden]:
    """Every golden set: the type packs' data points, the two flows', then the logic packs' in their registration
    order."""
    from jav.app import registrations

    registrations.load_all()
    return [*datapoint_goldens(), *QUOTE_GOLDENS, *PROPERTY_GOLDENS, *fact_goldens(), *taught_goldens(), *FLOW_GOLDENS,
            *RULE_GOLDENS, *logic_pack_goldens()]


def get(key: str) -> Golden:
    for golden in sets():
        if golden.key == key:
            return golden
    raise UnknownGolden(f"no golden set {key!r} (python -m jav.cli measure --list)")


def _matches(key: str, selector: str) -> bool:
    return key == selector or key.startswith(f"{selector}:")


def select(selectors: Iterable[str]) -> list[Golden]:
    """The golden sets a selector names, in the registry's order: a selector is a key or its first parts
    (`datapoints:invoice_hu` = both paths, with the synthetic cases; `reconcile` = the reconciliation's sets). No
    selector: every golden set. 200: a whole key names its own set alone, even when it is also the first parts of a
    longer key (`datapoints:invoice_hu:S` is not `datapoints:invoice_hu:S:synthetic`), so a paid round can name it."""
    selectors = list(selectors)
    every = sets()
    if not selectors:
        return every
    keys = {g.key for g in every}

    def names(key: str, selector: str) -> bool:
        return key == selector if selector in keys else _matches(key, selector)

    if unknown := [s for s in selectors if not any(names(g.key, s) for g in every)]:
        raise UnknownGolden(f"no golden set named {', '.join(unknown)} (python -m jav.cli measure --list)")
    return [g for g in every if any(names(g.key, s) for s in selectors)]


# --- a round -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    golden: Golden
    outcome: Outcome
    raw: tuple[str, ...]
    seconds: float


@dataclass(frozen=True)
class Round:
    results: tuple[Result, ...]
    receipt: Path
    log: Path
    exit_code: int


def _check(selected: list[Golden], options: Options) -> None:
    if options.budgeted:
        if len(selected) != 1:
            raise RoundRefused(f"a paid measurement measures one golden set, so its sub-budget belongs to it alone; "
                               f"{len(selected)} are named")
        if not selected[0].engines:
            raise RoundRefused(f"{selected[0].key} asks no AI: it is measured without a budget")
    elif not options.jev_cache and any(g.engines for g in selected):
        raise RoundRefused("asking again (--no-cache, --jev-again) makes live calls, which need the owner's sub-budget "
                           "(--jev-budget-usd, --budget-usd)")
    if options.jev_again and (cannot := [g.key for g in selected if not g.jev_again]):
        raise RoundRefused(f"asking JEV again while keeping the earlier GPT answers is only for the data points' sets: "
                           f"{', '.join(cannot)}")
    try:  # 313: a dispute that does not fit refuses the round before anything is measured or paid for
        disputes("")
    except DisputeInvalid as exc:
        raise RoundRefused(str(exc)) from exc


def measure_one(golden: Golden, options: Options) -> Outcome:
    try:
        return golden.measure(options)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one set that cannot be measured does not stop the round
        traceback.print_exc()  # into the round's log, next to the set's report
        return Outcome(error=f"{type(exc).__name__}: {exc}")


def _result_text(golden: Golden, outcome: Outcome) -> str:
    if outcome.refused or outcome.error:
        return f"{golden.key}: {'refused' if outcome.refused else 'error'}: {outcome.refused or outcome.error}"
    share = f" = {outcome.right / outcome.scored:.1%}" if outcome.scored else ""
    missing = f", {outcome.without_result} without a result" if outcome.without_result else ""
    failed = f", wrong: {'; '.join(outcome.failures)}" if outcome.failures else ""
    # 313: the owner's disputed labels, apart; a dispute naming a case the set no longer holds is said too
    disputed = (f", {len(outcome.disputed)} disputed label(s) not counted: {'; '.join(outcome.disputed)}"
                if outcome.disputed else "")
    stale = (f", a dispute that no longer holds (configs/golden_disputes.json): {'; '.join(outcome.stale_disputes)}"
             if outcome.stale_disputes else "")
    return (f"{golden.key}: {outcome.cases} cases, {outcome.right}/{outcome.scored} {outcome.unit} as expected"
            f"{share}{missing}{failed}{disputed}{stale}")


def _measured(results: list[Result]) -> list[Result]:
    """The sets a round measured: not refused and not broken off (a refused or broken set counts no case either)."""
    return [r for r in results if not (r.outcome.refused or r.outcome.error)]


def found_no_case(results: list[Result]) -> list[str]:
    """306 (T-release-uto-303): the measured sets that found no case at all, as the type recognition without the
    legacy project; a paid round would find none either."""
    return [r.golden.key for r in _measured(results) if not r.outcome.cases]


def unchecked(results: list[Result], *, no_case: bool = True) -> dict[str, list[str]]:
    """287 (the owner's report of 2026-12-02): the sets a round could not check. A free round answers only from earlier
    answers, so a set none of whose cases has one gets no result at all, and comparing it with an earlier round says
    nothing ("the same": nothing then, nothing now). `none`: no case has a result (or the set found no case, as the
    type recognition without the legacy project); `partly`: some have none. 306: without `no_case`, `none` leaves out
    the sets that found no case (the round says them on their own line: a paid round would find none either)."""
    measured = _measured(results)  # a set that found no case: none
    return {"none": [f"{r.golden.key} ({r.outcome.cases} cases)" for r in measured
                     if not r.outcome.answered and (no_case or r.outcome.cases)],
            "partly": [f"{r.golden.key} ({r.outcome.without_result} of {r.outcome.cases})" for r in measured
                       if 0 < r.outcome.without_result < r.outcome.cases]}


def _exit_code(results: list[Result]) -> int:
    """1: a set broke off, or a code-only set got a case wrong (a model's wrong answer, or a code-only suggestion's
    miss, 320, is not a failure); 3: a case
    without a result, so the figures are not comparable; 2: nothing was measured (every set refused or, 303, found no
    case at all, as the type recognition without the legacy project); 0 otherwise."""
    if any(r.outcome.error or (not r.golden.engines and not r.golden.suggests and r.outcome.right < r.outcome.scored)
           for r in results):
        return 1
    if any(r.outcome.without_result for r in results):
        return 3
    if all(r.outcome.refused or not r.outcome.cases for r in results):  # 303 (T-release-uto-287): no case, nothing
        return 2
    return 0


def own_defaults() -> list[str]:
    """231 (U4; the owner's decision of 2026-10-29: a measurement reads the rule files): the rule keys the work store
    keeps an active default of, which this measurement does not read."""
    from jav.app import rule_defaults

    return sorted(f"{file}.{key}" for file, keys in rule_defaults.active()[0].items() for key in keys)


def _head(selected: list[Golden], options: Options, started: datetime, store_path: Path | None,
          defaults: list[str]) -> dict[str, Any]:
    from jav.core import devstate

    git = devstate.git_state()
    return {"receipt": RECEIPT, "started": started.isoformat(timespec="seconds"),
            "commit": git.head if git else None, "branch": git.branch if git else None,
            "clean": git.dirty == 0 if git else None, "engine": options.engine, "use_cache": options.use_cache,
            "jev_again": options.jev_again,
            "jev_budget_usd": str(options.jev_budget_usd) if options.jev_budget_usd is not None else None,
            "budget_usd": str(options.budget_usd) if options.budget_usd is not None else None,
            "store": str(store_path) if store_path else None, "selected": [g.key for g in selected],
            "own_defaults": defaults, **dict(zip(("native_answers", "native_answers_error"), native_answers(store_path)))}


def native_answers(store_path: Path | None) -> tuple[int | None, str | None]:
    """302 (the owner's decision of 2026-12-04): how many of the native path's judgement answers lie beside the store
    the round measures (a store copy has none unless they were unpacked next to it); the round says it and the receipt
    keeps it, so a fact set's judgement support that had to be asked again is not taken for a change. Answers only, as
    the backup counts them (`backup.answers_held`). (count, None), or (None, why) when the folder cannot be walked,
    never the 0 of an empty one; 305: the reason goes on the screen and into the receipt, as the measure command keeps
    no log of its own."""
    from jav.core import store
    from jav.documents import native_results
    from jav.runtime import backup

    folder = native_results.provider_cache_dir(store_path or store.current_path())
    try:
        return sum(backup.answers_held(folder).values()), None
    except OSError as exc:
        why = f"{folder}: {type(exc).__name__}: {exc}"
        log.warning("measure: the native reading's judgement answers cannot be counted (%s)", why)
        return None, why


def measure_round(selected: list[Golden], options: Options, *, runs_dir: Path | None = None,
                  store_path: Path | None = None) -> Round:
    """Measures the golden sets one after the other: their own reports into the round's log, one line each on the
    screen, one receipt. `store_path` (122): a separate measurement store, so the results, to-dos and call log of the
    measurement stay out of the work store (without it they go into the work store, as with the sets' own commands)."""
    from jav.core import store

    _check(selected, options)
    runs_dir = runs_dir or RUNS_DIR
    runs_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now()
    stamp = f"{started:%Y%m%d_%H%M%S}"
    log, receipt = runs_dir / f"{stamp}_{RECEIPT}.log", runs_dir / f"{stamp}_{RECEIPT}.jsonl"
    defaults = own_defaults()  # read from the work store, before a measurement store is used
    head = _head(selected, options, started, store_path, defaults)
    held = head["native_answers"]
    print("The native reading's judgement answers beside the store: "
          f"{held if held is not None else 'cannot be counted (' + head['native_answers_error'] + ')'}", flush=True)
    if defaults:
        print(f"The installation keeps its own defaults of {', '.join(defaults)}; this measurement reads the rule files.")
    results: list[Result] = []
    where = store.use_store(store_path) if store_path else contextlib.nullcontext()
    with where, log.open("w", encoding="utf-8", newline="\n") as fh:
        for golden in selected:
            before = {p.name for p in runs_dir.glob("*.jsonl")}
            print(f"\n## {golden.key}\n", file=fh, flush=True)
            t0 = time.perf_counter()
            with contextlib.redirect_stdout(fh), contextlib.redirect_stderr(fh):
                outcome = measure_one(golden, options)
            raw = tuple(sorted({p.name for p in runs_dir.glob("*.jsonl")} - before))
            results.append(Result(golden, outcome, raw, round(time.perf_counter() - t0, 1)))
            print(_result_text(golden, outcome), flush=True)
    head["unchecked"] = left = unchecked(results)
    # 306 (T-release-uto-303): a set that found no case (the legacy golden sets out of reach) is said on its own line,
    # as a paid round would find none either; the receipt's `unchecked` keeps it under `none`, as before
    if no_case := found_no_case(results):
        print("\nFound no case (its cases could not be found; a legacy golden set needs the legacy project, "
              "JAV_LEGACY_ROOT): " + ", ".join(no_case))
    if not_answered := unchecked(results, no_case=False)["none"]:
        print("\nNot checked at all (no case has a result; a free round needs earlier answers, a paid round with a "
              f"sub-budget measures it): {', '.join(not_answered)}")
    if left["partly"]:
        print(f"Partly checked (cases without a result): {', '.join(left['partly'])}")
    lines = [head] + [{"key": r.golden.key, "layer": r.golden.layer, "owner": r.golden.owner,
                       "engines": list(r.golden.engines), "seconds": r.seconds, "raw": list(r.raw),
                       "without_result": r.outcome.without_result,
                       **{k: (list(v) if isinstance(v, tuple) else v) for k, v in asdict(r.outcome).items()}}
                      for r in results]
    receipt.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")
    code = _exit_code(results)
    print(f"\nReports: {log}\nReceipt: {receipt}")
    return Round(tuple(results), receipt, log, code)


def latest_results(runs_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """The latest measured result of each golden set from the rounds' receipts (`runs/*_measure.jsonl`), with the
    receipt's name, its commit, whether the working tree was clean and the engine. A set refused or broken off in a
    later round, or left without any result there (no earlier answer, no budget), keeps its earlier result: that round
    measured nothing (as the golden table of the state snapshot skips a run whose every case failed, 076)."""
    runs_dir = runs_dir or RUNS_DIR
    latest: dict[str, dict[str, Any]] = {}
    for path in sorted(runs_dir.glob(f"*_{RECEIPT}.jsonl")):
        rows = values.json_lines(path)
        if not rows or rows[0].get("receipt") != RECEIPT:
            continue
        head = rows[0]
        for row in rows[1:]:
            # 306 (T-release-uto-303): a set that found no case measured nothing either, as `_exit_code` counts it
            if not (row.get("refused") or row.get("error") or not row.get("cases") or not row.get("answered")):
                latest[row["key"]] = {**row, "receipt": path.name, "commit": head.get("commit"),
                                      "clean": head.get("clean"), "engine": head.get("engine")}
    return latest


__all__ = ["ENGINES", "FLOW_GOLDENS", "JUDGED", "LAYERS", "QUOTE_GOLDENS", "Golden", "Options", "Outcome", "Result", "Round", "RoundRefused",
           "UnknownGolden", "datapoint_goldens", "get", "latest_results", "logic_pack_goldens", "measure_round",
           "measurement_modules", "select", "sets"]
