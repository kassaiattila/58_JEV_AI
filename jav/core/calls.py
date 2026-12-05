"""Unified call log and upfront cost reservation (040 K1; for findings F05 and F06 of the 038 review).

Before every physical provider call (OpenAI, JEV, later OCR) a durable `reserved` entry is made with the maximum cost,
and if there is a budget (`budget_scope`) the reservation is created ONLY if the committed amount + the maximum fits.
Reservation and check run in one `BEGIN IMMEDIATE` transaction, so they stay correct under concurrent requests.

States and the amount counted against the budget:
- `reserved`   : the call is in progress or the process crashed → the maximum is committed; the same step is NOT called
                 again automatically (`UncertainAttempt`); at startup `recover_uncertain()` marks it `uncertain` once
                 the process that reserved it has stopped (092: the reservation names its holder, a lock the process
                 holds for its lifetime). It cannot be settled by hand (090, audit N03): it may still finish and cost
                 money.
- `uncertain`  : like `reserved`; manual resolution: `resolve_uncertain(id, cost_usd)`. A completion arriving later
                 closes it only while nobody has settled it.
- `succeeded`  : the actual amount if the cost is known, otherwise the maximum stays committed. The response is saved as
                 a receipt; repeating the step returns the saved response (`replayed=True`) without a new call.
- `failed`     : the error type is logged; the cost is unknown, so the maximum stays committed (not zero, not released).
                 The same step can be retried with a new attempt number (the caller decides, e.g. the work queue's
                 retry allowance). Only for an error that shows the request was not processed (refused before it was
                 sent, or answered with an error).
- an error after the request was sent but before an answer came (a read timeout, a dropped connection; 085, re-audit
  A04: `outcome_unknown`) makes the call `uncertain` at once: the provider may have done (and billed) the work, so the
  maximum stays committed and the step is not called again automatically.
- 231 (C2a): a `repeatable` call (a free question that changes nothing, a connector's lookup) has nothing to settle: an
  answer lost after sending, or a reservation its stopped process left open, makes it `failed`, never `uncertain`.
Money: `Decimal`, stored as text. The existing adapters still write the old `ledger` table; this log is the source of
truth for reservations and resumability.

265 (plan L): a call is booked under its provider's own name, but it reserves from the budget of the provider the
provider registry names (`configs/providers.json` `budget`; `jav.core.providers`): OpenAI Decisions spends from the
OpenAI budget. A budget's committed amount counts every provider that spends from it.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import IO, Any, Callable

from jav.core import answer_store, overall_budget, providers, store
from jav.core import lock
from jav.core.user_messages import explained
from jav.core.clock import utc_stamp as _now

log = logging.getLogger("jav.calls")

store.register_schema("runtime.calls", """
CREATE TABLE IF NOT EXISTS invocations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL,
    step_id         TEXT NOT NULL,
    attempt         INTEGER NOT NULL,
    provider        TEXT NOT NULL,
    model_requested TEXT,
    model_actual    TEXT,
    request_hash    TEXT,
    budget_scope    TEXT,
    status          TEXT NOT NULL,              -- reserved | uncertain | succeeded | failed
    max_cost_usd    TEXT NOT NULL,
    cost_usd        TEXT,
    cost_known      INTEGER NOT NULL DEFAULT 0,
    input_tokens    INTEGER,
    output_tokens   INTEGER,
    error           TEXT,
    note            TEXT,
    created_at      TEXT NOT NULL,
    finished_at     TEXT,
    holder          TEXT,                       -- 092: the reserving process's holder lock (`holder()`)
    UNIQUE (run_id, step_id, attempt)
);
CREATE INDEX IF NOT EXISTS ix_invocations_step ON invocations(run_id, step_id);
CREATE INDEX IF NOT EXISTS ix_invocations_scope ON invocations(budget_scope, provider);
CREATE INDEX IF NOT EXISTS ix_invocations_provider_at ON invocations(provider, created_at);
-- 265 (code review CORE-05): an earlier answer to the same question, looked up under the write lock
CREATE INDEX IF NOT EXISTS ix_invocations_answer ON invocations(provider, request_hash, status);
-- 204 (R1i): the reservation's look for an overrun in its budget (`_reserve`) is one lookup, not a read of its every call
CREATE INDEX IF NOT EXISTS ix_invocations_scope_note ON invocations(budget_scope, provider, note);
CREATE TABLE IF NOT EXISTS budgets (
    scope       TEXT NOT NULL,
    provider    TEXT NOT NULL,
    limit_usd   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (scope, provider)
);
""")



def _add_holder_column(conn) -> None:
    """092: the holder column on a call log created before it."""
    store.add_columns(conn, "invocations", {"holder": "TEXT"})


store.register_migration("runtime.calls.holder", _add_holder_column)

RESPONSE_KIND = answer_store.RESPONSE_KIND  # "invocation_response"; 290: one name for both
_OPEN = "('reserved', 'uncertain')"  # 090: the states a completion may still close


class BudgetExceeded(RuntimeError):
    """The maximum cost does not fit into the budget; the network was never reached."""


class OverallBudgetExceeded(BudgetExceeded):
    """289: a budget opened (or raised) by more than what is left of the owner's overall budget; nothing was opened."""


class BudgetAmountInvalid(ValueError):
    """294: a paid budget that is no amount of 0 USD or more (not a number, NaN, infinite or negative); nothing was
    opened."""


def budget_amount(value: Decimal | str | float | int) -> Decimal:
    """294: a paid budget's amount, checked: a finite number of 0 USD or more, else `BudgetAmountInvalid`; the call
    log's openings, every budget option's type (`usd_option`) and the commands' entry use it, before any comparison (a
    NaN cannot be compared: Python's `Decimal` raises on it). An overall budget a person types is read by
    `overall_budget` (thousands separators and a decimal comma too), and the service's run settings by their own
    checks, each with its own named error. 300 (the owner's decision of 2026-12-03): it is not built on
    `values.stored_decimal`, which reads only a plain decimal and so refuses ".5" and "+1"; those are clear amounts a
    person may type, and they stay accepted."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        amount = None
    if amount is None or not amount.is_finite() or amount < 0:
        raise explained(BudgetAmountInvalid, "a budget must be an amount of 0 USD or more: {{value}}", value=value)
    return amount


def usd_option(raw: str) -> str:
    """294: the type of every paid budget option (the commands', the stand-alone tools', the smoke test's): an amount
    of 0 USD or more (`budget_amount`), else the command stops before it does anything, saying so (argparse's own
    error, exit 2). The text is kept as given."""
    try:
        budget_amount(raw)
    except BudgetAmountInvalid as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return raw


class UncertainAttempt(RuntimeError):
    """The step has an unfinished attempt (crashed or with an uncertain outcome); an automatic new call is forbidden."""


class RateLimited(RuntimeError):
    """265 (code review CORE-10): the provider's calls of the last minute reached its limit; the network was never
    reached."""


class NotUncertain(ValueError):
    """090 (audit N03): manual settlement refused: the call is unknown, still in progress (`reserved`), or settled."""


class InvalidSettlement(ValueError):
    """167 (review R-9): manual settlement refused: the cost is not a finite amount between 0 and the cap."""


# 167 (review R-9): the largest cost a person may book for one call by hand; the local service's request model uses it
# too. A negative amount would free budget for dearer calls, and NaN breaks every later sum of the budget.
MAX_SETTLED_COST_USD = Decimal("100")


@dataclass(frozen=True)
class Outcome:
    """The result of the physical call, as returned by the call function (`fn`)."""
    response: Any
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None


@dataclass(frozen=True)
class Result:
    response: Any
    invocation_id: int
    replayed: bool
    reused_from: int | None = None  # 090: the earlier call whose answer was reused (another run, the same question)


@dataclass(frozen=True)
class RunContext:
    """Set by the worker for an item of a run: the provider adapters then call through the call log and the budget.
    `reuse` (090): the run's "earlier answers" setting allows reusing an earlier answer to the same question.
    `measurement` (127): a paid measurement outside a work run (`measurement()`), which must not read the store's
    earlier documents (the duplicate check, the party-role history), so that its result does not depend on them."""
    budget_scope: str | None
    reuse: bool = False
    measurement: bool = False


_context: ContextVar[RunContext | None] = ContextVar("jav_run_context", default=None)


@contextmanager
def use_run(*, budget_scope: str | None, reuse: bool = False, measurement: bool = False):
    token = _context.set(RunContext(budget_scope=budget_scope, reuse=reuse, measurement=measurement))
    try:
        yield
    finally:
        _context.reset(token)


@contextmanager
def outside_run(scope: str, limits: dict[str, Decimal], *, reuse: bool = True):
    """231 (plan stage A, A3a): business work outside a work run (a quote's proposal or letter, a case's paid step)
    under its cap: `scope` gets a budget per provider once (a scope used again keeps its cap and what it has spent, so a
    repeated job cannot spend it twice), and every call inside goes through the call log and may reuse an earlier
    answer. Unlike `measurement`, it is not a measurement: the work may read the store's earlier documents."""
    for provider, limit in providers.pooled(limits).items():  # 265: per budget the calls reserve from
        ensure_budget(scope, provider, limit)
    with use_run(budget_scope=scope, reuse=reuse):
        yield scope


@contextmanager
def measurement(scope: str, limits: dict[str, Decimal], *, reuse: bool = False):
    """086: a paid measurement outside a work run, under a hard budget (the owner's sub-budget): every call reserves from
    `scope`'s budget and goes into the call log; a provider without a limit here cannot be called at all (e.g. no
    Azure escalation, no stray JEV call). 160 (review AI-8): with no limit at all, only earlier answers count (the JEV
    cache); the commands and measurements that used to run outside the call log without a budget run so. A name used
    again keeps its budget and what it has spent (a rerun cannot spend the sub-budget twice), unless the earlier use
    budgeted a provider this one gives none: then the name gets a suffix, so that provider stays uncallable here. The
    scope actually used is yielded. 160-D: `reuse` lets the measurement reuse an earlier answer to the same question
    (090), free and without a budget, as a work run does; a golden measurement passes its cache setting, a determinism
    measurement never reuses. At the end it prints how many calls were live and how many answers were reused. 231
    (D-h): at its start it names a budgeted provider whose key this environment lacks (a live call to it is refused)."""
    for provider in missing_keys(limits):
        print(KEY_MISSING_NOTE.format(provider=providers.label(provider)), flush=True)
    limits = providers.pooled(limits)  # 265: per budget the calls reserve from (OpenAI Decisions' in OpenAI's)
    scope = _fresh_scope(scope, set(limits))
    for provider, limit in limits.items():
        set_budget(scope, provider, limit)
    try:
        with use_run(budget_scope=scope, reuse=reuse, measurement=True):
            yield scope
    finally:
        counts = scope_calls(scope)
        if counts["live"] or counts["reused"]:
            print(scope_calls_text(counts), flush=True)


KEY_MISSING_NOTE = ("No {provider} key in this environment: its budget cannot be spent, and every live {provider} call is "
                    "refused and becomes the item's to-do. Give the key (the .env of the folder the command runs from, or the "
                    "environment) and run again.")


def missing_keys(limits: dict[str, Decimal]) -> list[str]:
    """231 (D-h): the budgeted providers whose key this environment lacks, in the budget's order; 265: every provider the
    registry describes is checked with its own key (`jav.core.providers`), an undescribed name is not. 279: Azure DI
    too: the legacy sidecar route it had without its own key (274, `key_fallback`) is gone."""
    known = set(providers.ids())
    return [provider for provider in limits if provider in known and not providers.has_key(provider)]


def scope_calls(scope: str) -> dict[str, Any]:
    """160-D: the calls of a budget scope: the live ones with what they cost, and the reused answers (090)."""
    with store.connect() as c:
        rows = c.execute("SELECT note, cost_usd FROM invocations WHERE budget_scope=?", (scope,)).fetchall()
    reused = [r for r in rows if is_reused(r["note"])]
    live = [r for r in rows if not is_reused(r["note"])]
    cost = sum((Decimal(str(r["cost_usd"])) for r in live if r["cost_usd"] is not None), Decimal("0"))
    return {"live": len(live), "live_cost_usd": cost, "reused": len(reused)}


def scope_calls_text(counts: dict[str, Any]) -> str:
    live, reused = counts["live"], counts["reused"]
    return (f"Calls: {live} live call{'' if live == 1 else 's'} ({counts['live_cost_usd']} USD), "
            f"{reused} earlier answer{'' if reused == 1 else 's'} reused (0 USD).")


def _fresh_scope(scope: str, providers: set[str]) -> str:
    """`scope`, unless its budgets name a provider outside `providers`; then the first of `scope-2`, `scope-3`, ...
    without a budget (160: two measurements of one name in the same second, the second without a budget, shared the
    first one's JEV budget)."""
    with store.connect() as c:
        def budgeted(name: str) -> set[str]:
            return {r[0] for r in c.execute("SELECT provider FROM budgets WHERE scope=?", (name,))}

        if budgeted(scope) <= providers:
            return scope
        n = 2
        while budgeted(f"{scope}-{n}"):
            n += 1
    return f"{scope}-{n}"


NO_BUDGET_NOTE = ("No budget given: only earlier answers are used (the JEV cache), a live call is refused. A live call "
                  "needs the owner's sub-budget: --jev-budget-usd for JEV, --budget-usd for OpenAI.")


def current() -> RunContext | None:
    """None: the legacy command-line / measurement path, without call log or budget (the earlier behaviour)."""
    return _context.get()


TOKEN_OVERHEAD = 1024
"""Tokens added to every physical request on top of its UTF-8 bytes: message framing and the provider's own wrapping.
Measured in the call log (2026-09-30): the smallest JEV request (the model probe) was 282 tokens; over 1385 JEV and 126
OpenAI calls the input tokens were at most 0.60 and 0.90 of the request's characters."""

OVERRUN_NOTE = "actual_exceeds_reserved"
LEAN_NOTE = "lean_bound"
REPEATABLE_NOTE = "repeatable"
"""231 (C2a): a free question that changes nothing (`invoke(repeatable=True)`): never uncertain, nothing to settle."""
"""149: the call was sent with its lean bound (e.g. one request, no validation retry), because the full one did not fit."""

NOT_SENT = frozenset({"ConnectTimeout", "ConnectError", "PoolTimeout", "ProxyError", "UnsupportedProtocol", "LocalProtocolError",
                      "InvalidURL", "URLError"})
"""Errors (by class name, anywhere in the chain) that show the request never reached the provider, or got a definite
answer (urllib's `URLError` covers a failure while connecting or sending, and its `HTTPError` an error response)."""
OUTCOME_UNKNOWN = frozenset({"TimeoutError", "TimeoutException", "ReadTimeout", "WriteTimeout", "ReadError", "WriteError",
                             "RemoteProtocolError", "APITimeoutError", "TypeSafeAPITimeoutError", "KeyboardInterrupt", "SystemExit",
                             "AzureOutcomeUnknown"})
"""Errors after the request was handed over and before the answer arrived. Class names, so that the run time imports
no provider SDK; the SDKs' own wrappers keep the transport error as the cause (httpx / httpx2, openai, typesafe_sdk).
121: `AzureOutcomeUnknown` (jav/documents/azure_di.py): Azure accepted the analysis, but its result could not be read."""


def _chain(exc: BaseException):
    """The exception and the ones it was raised from, as Python prints them: the cause, or else the context."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ if cur.__cause__ is not None else (None if cur.__suppress_context__ else cur.__context__)


def outcome_unknown(exc: BaseException) -> bool:
    """085 (re-audit A04): whether a failed call may still have been processed by the provider. A sign that the
    request was not sent wins; otherwise any timeout or broken read/write after sending means unknown. Anything else
    (a validation error, an error response, a refused budget) is a definite failure."""
    names = {cls.__name__ for e in _chain(exc) for cls in type(e).__mro__}
    return not names & NOT_SENT and bool(names & OUTCOME_UNKNOWN)


def never_sent(exc: BaseException) -> bool:
    """265 (code review X-12): whether the request certainly never reached the provider (a connection that could not
    be made); an error response (urllib's `HTTPError`, a `URLError` too) is an answer, not this. httpx's errors have a
    base of the same name, so urllib's is told by its type."""
    from urllib.error import HTTPError

    names = {cls.__name__ for e in _chain(exc) for cls in type(e).__mro__}
    return bool(names & NOT_SENT) and not any(isinstance(e, HTTPError) for e in _chain(exc))


def known_outcome(exc: BaseException) -> Outcome | None:
    """202 (backlog Q-elutasitott-hivas-foglalas, the owner's decision of 2026-10-22): the certain cost of a failed
    call, which its caller attached to the error as `known_outcome` (an `Outcome` with `cost_usd`): a request the
    provider refused without processing it costs 0, an answer cut off at its output cap costs the tokens it used.
    None when nothing in the chain carries one; the call's maximum then stays committed."""
    for e in _chain(exc):
        out = getattr(e, "known_outcome", None)
        if isinstance(out, Outcome) and out.cost_usd is not None:
            return out
    return None


def _error_text(exc: BaseException) -> str:
    """The class names of the chain (`JevUnavailableError<-TypeSafeAPITimeoutError<-ReadTimeout`), for the log."""
    return "<-".join(type(e).__name__ for e in _chain(exc))[:200]


def utf8_bytes(*texts: str) -> int:
    return sum(len(t.encode("utf-8")) for t in texts)


def estimate_max_cost(*, input_bytes: int, max_output_tokens: int, usd_per_mtok: tuple[Decimal, Decimal],
                      rounds: int = 1, repeats: int = 1) -> Decimal:
    """Upper bound of one step's cost (075, finding S02 of the repeated security audit; before 075: 2 characters per
    token, which was not a bound). A byte-level BPE token covers at least one UTF-8 byte, so one request has at most
    `input_bytes + TOKEN_OVERHEAD` input tokens (`input_bytes`: everything sent, instructions and output schema too).
    `rounds`: conversation rounds (Pydantic AI's validation retries); round k also carries the k earlier answers and
    the retry prompts quoting them, so it adds k * (2 * max_output_tokens + TOKEN_OVERHEAD) input tokens. `repeats`:
    identical transport attempts per round (an SDK's own retries), each at full price. Rounded up to 0.000001 USD."""
    price_in, price_out = usd_per_mtok
    total = Decimal(0)
    for k in range(rounds):
        in_tok = input_bytes + TOKEN_OVERHEAD + k * (2 * max_output_tokens + TOKEN_OVERHEAD)
        total += Decimal(in_tok) * price_in + Decimal(max_output_tokens) * price_out
    return (total * repeats / Decimal(1_000_000)).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


def set_budget(scope: str, provider: str, limit_usd: Decimal) -> None:
    """Opens the budget, or sets its limit anew. 289: by no more than is left of the overall budget (the rise only, for
    one already open), else `OverallBudgetExceeded` and nothing changes. 298 (review): the check and the write under one
    write lock, so two budgets opened at the same moment (two run starts) are checked one after the other, the second
    beside the first."""
    limit_usd = budget_amount(limit_usd)  # 294: refused by name before anything is read or compared
    with store.connect() as c:
        store.begin_immediate(c)
        before = c.execute("SELECT limit_usd FROM budgets WHERE scope=? AND provider=?", (scope, provider)).fetchone()
        _within_overall(provider, limit_usd - (Decimal(before["limit_usd"]) if before else Decimal(0)))
        c.execute("INSERT INTO budgets(scope, provider, limit_usd, created_at) VALUES (?,?,?,?)"
                  " ON CONFLICT(scope, provider) DO UPDATE SET limit_usd=excluded.limit_usd", (scope, provider, str(limit_usd), _now()))


def ensure_budget(scope: str, provider: str, limit_usd: Decimal) -> None:
    """063: adds a budget only if there is none yet (to complete a half-finished run start; an existing one stays).
    289: a new one by no more than is left of the overall budget. 294: its amount checked first (`budget_amount`). 298:
    the check and the write under one write lock, as `set_budget`'s."""
    limit_usd = budget_amount(limit_usd)
    with store.connect() as c:
        store.begin_immediate(c)
        if c.execute("SELECT 1 FROM budgets WHERE scope=? AND provider=?", (scope, provider)).fetchone() is None:
            _within_overall(provider, Decimal(limit_usd))
        c.execute("INSERT INTO budgets(scope, provider, limit_usd, created_at) VALUES (?,?,?,?) ON CONFLICT(scope, provider) DO NOTHING",
                  (scope, provider, str(limit_usd), _now()))


def within_overall(amounts: dict[str, Decimal]) -> None:
    """289: refuses (`OverallBudgetExceeded`) budgets that together, per budget they spend from (OpenAI Decisions' in
    OpenAI's), are more than what is left of the overall budget; before a run's row is written, so a refused start
    leaves nothing behind."""
    checked = {provider: budget_amount(amount) for provider, amount in amounts.items()}  # 294: each one first
    for budget, amount in providers.pooled(checked).items():
        _within_overall(budget, amount)


def _within_overall(provider: str, rise: Decimal) -> None:
    """289 (the owner's decision of 2026-12-02): a paid budget never opens by more than what is left of the owner's
    overall budget for it (none set: no check)."""
    budget = providers.budget_of(provider)
    room, runs = overall_budget.room(budget)
    if room is not None and rise > 0 and rise > room:
        if runs > 0:  # 312 (T-keret-uto-299): the part the runs hold frees up as they finish
            raise explained(OverallBudgetExceeded, "the {{budget}} budget of {{amount}} USD is more than the {{left}} USD "
                            "left of the overall budget; queued and running runs hold another {{runs}} USD of it until "
                            "they finish", budget=providers.label(budget), amount=rise,
                            left=room.quantize(Decimal("0.000001")), runs=runs.quantize(Decimal("0.000001")))
        raise explained(OverallBudgetExceeded, "the {{budget}} budget of {{amount}} USD is more than the {{left}} USD left of the overall budget",
                        budget=providers.label(budget), amount=rise, left=room.quantize(Decimal("0.000001")))


def _pool(provider: str) -> tuple[str, list[str]]:
    """265 (plan L): the budget a provider's calls reserve from, and every provider that spends from that budget."""
    budget = providers.budget_of(provider)
    return budget, providers.sharing(budget)


def has_budget(scope: str, provider: str) -> bool:
    """075: whether the run has a budget for this provider at all (e.g. no Azure budget = the recipe switch is off);
    265: the budget it spends from."""
    with store.connect() as c:
        return c.execute("SELECT 1 FROM budgets WHERE scope=? AND provider=?",
                         (scope, _pool(provider)[0])).fetchone() is not None


def left(scope: str, provider: str) -> Decimal | None:
    """265 (code review AI-01): what the provider's budget in `scope` has left (its limit less what is committed); None
    when the scope has no budget for it (265: the budget it spends from)."""
    with store.connect() as c:
        lim = c.execute("SELECT limit_usd FROM budgets WHERE scope=? AND provider=?", (scope, _pool(provider)[0])).fetchone()
        return None if lim is None else Decimal(lim["limit_usd"]) - overall_budget.committed(c, scope, provider)


def answered(provider: str, request_hash: str) -> bool:
    """265 (code review AI-01): whether a call to the same question already succeeded (its answer may be reused). 290:
    or its answer is kept in the answer folder, which `_reuse_earlier` reads as well."""
    with store.connect() as c:
        if c.execute("SELECT 1 FROM invocations WHERE provider=? AND request_hash=? AND status='succeeded' LIMIT 1",
                     (provider, request_hash)).fetchone() is not None:
            return True
    return answer_store.load(provider, request_hash) is not None


def budget_usage(scope: str) -> dict[str, Any]:
    with store.connect() as c:
        limits = {r["provider"]: Decimal(r["limit_usd"]) for r in c.execute("SELECT provider, limit_usd FROM budgets WHERE scope=?", (scope,))}
        per = {p: {"limit_usd": lim, "committed_usd": overall_budget.committed(c, scope, p)} for p, lim in limits.items()}
        return {"scope": scope, "committed_usd": overall_budget.committed(c, scope), "providers": per}


REUSED_NOTE = answer_store.REUSED_NOTE  # 090: `reused_answer:<id of the call whose answer was reused>`


def is_reused(note: str | None) -> bool:
    """265 (code review APPW-11): whether a call-log row is an earlier answer reused (090: free, not a paid call); the
    one test every cost view uses."""
    return (note or "").startswith(f"{REUSED_NOTE}:")


def answer_key(provider: str, model: str | None, *parts: str) -> str:
    """090: the fingerprint of a question for reusing an earlier answer: the provider, the configured model and every
    text that shapes the answer (instructions, output schema, settings, the document). A change to any of them asks
    again. The configured model name counts: a model behind an unchanged name is not told apart."""
    return hashlib.sha256(json.dumps([provider, model, *parts], ensure_ascii=False).encode("utf-8")).hexdigest()


SAVED_ORIGIN = answer_store.SAVED_ORIGIN
"""290: the origin noted on a row reused from the answer folder (`reused_answer:saved`), not from a call of this log."""


def _asked_at(c, row) -> str | None:
    """291: when the answer of a call-log row was asked: its own call's time, or, for an answer it copied (090), its
    original call's, followed back through this log; None when it came from the answer folder or its original call is
    not in this log (each step goes to an earlier call, so the walk ends)."""
    note, created, row_id = row["note"], row["created_at"], int(row["id"])
    while True:
        origin = answer_store.origin_of(note)
        if origin is None:
            return created
        if not isinstance(origin, int) or origin >= row_id:
            return None  # `saved`: from the answer folder (or a note naming no earlier call)
        prev = c.execute("SELECT note, created_at FROM invocations WHERE id=?", (origin,)).fetchone()
        if prev is None:
            return None
        note, created, row_id = prev["note"], prev["created_at"], origin


def _reuse_earlier(c, *, run_id: str, step_id: str, attempt: int, provider: str, model: str | None,
                   request_hash: str, budget_scope: str | None) -> tuple[int, int | None, Any] | None:
    """090: the latest succeeded answer of another call to the same question, copied as this step's answer (cost 0,
    noted with its origin, the saved response beside it so that the step replays within its run); None if there is
    none. Runs inside the reservation's transaction. 290: an answer kept in the answer folder (`answer_store`; asked
    on another store: a measurement's copy) counts too, its origin `saved` (None as the call it came from), and this
    log's latest answer is kept there as well. 291: the answer asked later of the two is taken, as the folder keeps
    it; at the same time, this log's; when this log's answer came from the folder or its original call is unknown,
    the folder's (which only ever moves to a later answer)."""
    hit = c.execute("SELECT i.id, i.model_actual, i.note, i.created_at, a.payload FROM invocations i JOIN artifacts a"
                    " ON a.kind=? AND a.artifact_id=CAST(i.id AS TEXT) WHERE i.provider=? AND i.request_hash=?"
                    " AND i.status='succeeded' ORDER BY i.id DESC LIMIT 1", (RESPONSE_KIND, provider, request_hash)).fetchone()
    kept = answer_store.load(provider, request_hash)
    asked_at = None if hit is None else _asked_at(c, hit)
    if hit is not None:
        answer_store.save(provider, request_hash, json.loads(hit["payload"]), model=hit["model_actual"], asked_at=asked_at)
    if kept is not None and (hit is None or asked_at is None
                             or answer_store.later(answer_store.asked(kept), answer_store.parse_time(asked_at))):
        origin: int | None = None
        model_actual = kept.get("model")
        payload = json.dumps(kept["answer"], ensure_ascii=False, sort_keys=True, allow_nan=False)
    elif hit is not None:
        origin, model_actual, payload = int(hit["id"]), hit["model_actual"], hit["payload"]
    else:
        return None
    now = _now()
    cur = c.execute(
        "INSERT INTO invocations(run_id, step_id, attempt, provider, model_requested, model_actual, request_hash, budget_scope,"
        " status, max_cost_usd, cost_usd, cost_known, note, created_at, finished_at)"
        " VALUES (?,?,?,?,?,?,?,?,'succeeded','0','0',1,?,?,?)",
        (run_id, step_id, attempt, provider, model, model_actual, request_hash, budget_scope,
         f"{REUSED_NOTE}:{SAVED_ORIGIN if origin is None else origin}", now, now))
    new_id = int(cur.lastrowid)
    c.execute("INSERT INTO artifacts VALUES (?,?,?,?)", (RESPONSE_KIND, str(new_id), payload, now))
    return new_id, origin, json.loads(payload)["response"]


HOLDER_DIR = "call-holders"
HOLDER_STALE_S = 60
"""092: a holder's lock file lies next to the store; a file nobody holds is removed by the recovery once it is older than
this (a process creates and locks its file at once, so a young file may belong to a process that is just starting)."""
_HOLDER_TOKEN = re.compile(r"[0-9]+-[0-9a-f]+")
_holders: dict[str, tuple[str, IO[bytes]]] = {}
_holders_guard = threading.Lock()


def holder_path(token: str) -> Path:
    return store.current_path().with_name(HOLDER_DIR) / f"{token}.lock"


def holder() -> str:
    """092: this process's holder on the current store: a token whose lock file the process keeps locked for its
    lifetime (the operating system releases it when the process dies). Every reservation records it, so that a worker
    start can tell a call still in progress in another process (e.g. a command-line measurement) from a crashed one."""
    key = str(store.current_path())
    with _holders_guard:
        held = _holders.get(key)
        if held is None:
            token = f"{os.getpid()}-{secrets.token_hex(8)}"
            held = _holders[key] = (token, lock.hold(holder_path(token)))
        return held[0]


def release_holder() -> None:
    """092: the process lets go of its holder on the current store (at exit; the tests simulate the process's death
    with it). Its open reservations then count as abandoned; a later reservation takes a new holder."""
    with _holders_guard:
        held = _holders.pop(str(store.current_path()), None)
    if held is not None:
        lock.release(held[1])
        holder_path(held[0]).unlink(missing_ok=True)


@atexit.register
def release_all_holders() -> None:
    """092: at exit (and after each test) every holder this process took is let go."""
    with _holders_guard:
        held = list(_holders.values())
        _holders.clear()
    for _, f in held:
        lock.release(f)


def holder_alive(token: str | None) -> bool:
    """Whether the process behind a reservation (231 E1: or a work queue claim) is still running; one without a holder
    (before 092) or with an unreadable one counts as stopped, as all reservations did before."""
    return bool(token) and _HOLDER_TOKEN.fullmatch(token) is not None and lock.is_held(holder_path(token))


def _remove_stopped_holder_files() -> None:
    folder = store.current_path().with_name(HOLDER_DIR)
    if not folder.is_dir():
        return
    cutoff = time.time() - HOLDER_STALE_S
    for path in folder.glob("*.lock"):
        try:
            if path.stat().st_mtime < cutoff and not lock.is_held(path):
                path.unlink()
        except OSError as exc:  # taken or removed meanwhile by another process: the next start tries again
            log.debug("holder file %s left in place: %s", path.name, exc)


def _reserve(*, run_id: str, step_id: str, provider: str, model: str | None, max_cost_usd: Decimal,
             budget_scope: str | None, request_hash: str | None, reuse: bool = False,
             lean_cost_usd: Decimal | None = None, note: str | None = None,
             per_minute: int | None = None) -> tuple[int | None, Any]:
    """Reserves in one transaction. Returns (new invocation id, None), or on a repeat (None, (id, saved response)), or,
    090, with `reuse`, an earlier answer to the same question: (None, (id, response, the call it came from)). 149: when
    `max_cost_usd` does not fit the budget left but `lean_cost_usd` does, the lean bound is reserved and the row is
    marked `LEAN_NOTE`. `note`: the row's note otherwise (231: `REPEATABLE_NOTE`). 265 (code review CORE-10):
    `per_minute`, the provider's calls a minute, counted in this transaction (`RateLimited`), so two callers at once
    cannot both pass a count taken before either reserved."""
    me = holder()
    with store.connect() as c:
        store.begin_immediate(c)
        prior = c.execute("SELECT id, attempt, status FROM invocations WHERE run_id=? AND step_id=? ORDER BY attempt",
                          (run_id, step_id)).fetchall()
        for p in prior:
            if p["status"] == "succeeded":
                saved = c.execute("SELECT payload FROM artifacts WHERE kind=? AND artifact_id=?",
                                  (RESPONSE_KIND, str(p["id"]))).fetchone()
                return None, (p["id"], json.loads(saved["payload"])["response"] if saved else None)
            if p["status"] in ("reserved", "uncertain"):
                raise UncertainAttempt(f"{run_id}/{step_id} attempt {p['attempt']} is {p['status']}")
        attempt = (prior[-1]["attempt"] + 1) if prior else 1
        if reuse and request_hash:
            reused = _reuse_earlier(c, run_id=run_id, step_id=step_id, attempt=attempt, provider=provider, model=model,
                                    request_hash=request_hash, budget_scope=budget_scope)
            if reused is not None:
                return None, (reused[0], reused[2], reused[1])
        # 272 (K2, the rest of CORE-10): after the earlier answer is looked for, so a free reused one is never held back,
        # and counting only what was sent (a reused answer is a row, not a call)
        if per_minute is not None:
            since = (datetime.fromisoformat(_now()) - timedelta(minutes=1)).isoformat(timespec="seconds")
            asked = c.execute("SELECT COUNT(*) FROM invocations WHERE provider=? AND created_at>=?"
                              " AND (note IS NULL OR note NOT LIKE ?)", (provider, since, f"{REUSED_NOTE}:%")).fetchone()[0]
            if asked >= per_minute:
                raise RateLimited(f"{provider}: {asked} calls in the last minute, the limit is {per_minute}")
        if budget_scope is not None:
            budget, members = _pool(provider)  # 265: the budget the provider spends from, and who else spends from it
            lim = c.execute("SELECT limit_usd FROM budgets WHERE scope=? AND provider=?", (budget_scope, budget)).fetchone()
            if lim is None:
                raise BudgetExceeded(f"no budget for provider {provider!r} in scope {budget_scope!r}"
                                     + (f" (it spends from {budget!r})" if budget != provider else ""))
            if c.execute(f"SELECT 1 FROM invocations WHERE budget_scope=? AND provider IN ({','.join('?' * len(members))})"
                         " AND note=?", (budget_scope, *members, OVERRUN_NOTE)).fetchone():
                raise BudgetExceeded(f"{budget_scope}/{budget}: an earlier call exceeded its reservation; no further calls")
            committed, limit = overall_budget.committed(c, budget_scope, provider), Decimal(lim["limit_usd"])
            if committed + max_cost_usd > limit:
                if lean_cost_usd is None or committed + lean_cost_usd > limit:
                    raise BudgetExceeded(f"{budget_scope}/{provider}: committed {committed} + max {max_cost_usd} > limit {limit}")
                max_cost_usd, note = lean_cost_usd, LEAN_NOTE
        cur = c.execute(
            "INSERT INTO invocations(run_id, step_id, attempt, provider, model_requested, request_hash, budget_scope, status,"
            " max_cost_usd, note, created_at, holder) VALUES (?,?,?,?,?,?,?,'reserved',?,?,?,?)",
            (run_id, step_id, attempt, provider, model, request_hash, budget_scope, str(max_cost_usd), note, _now(), me))
        return int(cur.lastrowid), None


def invoke(*, run_id: str, step_id: str, provider: str, model: str | None, max_cost_usd: Decimal,
           fn: Callable[[], Outcome], budget_scope: str | None = None, request_hash: str | None = None,
           reusable: bool = False, lean: tuple[Decimal, Callable[[], Outcome]] | None = None,
           repeatable: bool = False, per_minute: int | None = None, retried_inside: bool = False) -> Result:
    """One physical call through the call log and the budget. Repeating a successful step returns the saved response.
    090: a `reusable` caller (its `request_hash` is an `answer_key`) gets an earlier answer to the same question when
    the run allows it (`use_run(reuse=True)`): no call, cost 0, a cached row in the ledger. 149: `lean` = (a lower
    bound, the call that keeps to it), sent instead of `fn` when only the lower bound fits the budget left; it must be
    a true bound as well (e.g. the same request without validation retries). 231 (C2a): a `repeatable` call is free
    and changes nothing (a connector's lookup): a failure of it is never uncertain. 272 (K2): `retried_inside` when
    `fn` repeats a failed request by itself (the JEV SDK's retry policy) and raises only its last attempt's error: a
    last attempt that could not connect may follow one that was sent, so such a failure is not settled at 0."""
    if repeatable and (max_cost_usd != 0 or lean is not None):
        raise ValueError("only a free call without a lean bound is repeatable")
    ctx = current()
    reuse = reusable and ctx is not None and ctx.reuse
    inv_id, replay = _reserve(run_id=run_id, step_id=step_id, provider=provider, model=model, max_cost_usd=max_cost_usd,
                              budget_scope=budget_scope, request_hash=request_hash, reuse=reuse,
                              lean_cost_usd=lean[0] if lean else None, note=REPEATABLE_NOTE if repeatable else None,
                              per_minute=per_minute)
    if inv_id is None:
        if len(replay) == 3:  # 090: reused from another call
            store.ledger_add(run_id=run_id, step=step_id, provider=provider, model=model, input_tokens=None, output_tokens=None,
                             cost_usd=0.0, seconds=0.0, cached=True, cache_key=(request_hash or "")[:16])
            return Result(response=replay[1], invocation_id=replay[0], replayed=True, reused_from=replay[2])
        return Result(response=replay[1], invocation_id=replay[0], replayed=True)
    if lean is not None:
        with store.connect() as c:
            if c.execute("SELECT note FROM invocations WHERE id=?", (inv_id,)).fetchone()["note"] == LEAN_NOTE:
                max_cost_usd, fn = lean
                log.info("call %s/%s sent with its lean bound %s: the full one did not fit the budget", run_id, step_id, max_cost_usd)
    try:
        out = fn()
    except BaseException as exc:
        # 085 (A04): sent but unanswered is not failed, unless nothing was spent or changed (231: repeatable)
        status = "uncertain" if outcome_unknown(exc) and not repeatable else "failed"
        if status == "uncertain":
            log.warning("call %s/%s may have been processed (%s); its maximum stays reserved until settled by hand",
                        run_id, step_id, _error_text(exc))
        # 202: a definite failure whose cost is certain is settled at that cost, not at its reserved maximum; 265 (code
        # review X-12): a request that never reached the provider is certain too, at 0
        known = known_outcome(exc) if status == "failed" else None
        if known is None and status == "failed" and not retried_inside and never_sent(exc):
            known = Outcome(response=None, cost_usd=Decimal(0))
        with store.connect() as c:
            if known is None:
                c.execute(f"UPDATE invocations SET status=?, error=?, finished_at=? WHERE id=? AND status IN {_OPEN}",
                          (status, _error_text(exc), _now(), inv_id))
            else:
                overrun = known.cost_usd > max_cost_usd
                c.execute("UPDATE invocations SET status=?, error=?, model_actual=?, input_tokens=?, output_tokens=?,"
                          f" cost_usd=?, cost_known=1, note=COALESCE(?, note), finished_at=? WHERE id=? AND status IN {_OPEN}",
                          (status, _error_text(exc), known.model, known.input_tokens, known.output_tokens,
                           str(known.cost_usd), OVERRUN_NOTE if overrun else None, _now(), inv_id))
        overall_budget.record_call(inv_id)  # 289: made on another store (a measurement's copy): into the work store's
        raise
    # 066 Á30: cost and tokens are saved with the response too, so that recovery after a shutdown can close it exactly
    answer = {"response": out.response, "model": out.model, "input_tokens": out.input_tokens,
              "output_tokens": out.output_tokens, "cost_usd": None if out.cost_usd is None else str(out.cost_usd)}
    store.save_artifact(RESPONSE_KIND, str(inv_id), answer)
    # 075 (S02): the bound failed if the actual cost is above it; the answer is kept (the money is spent), but the run
    # may not reserve with this provider again (`_reserve`), because its other reservations may be too low as well
    overrun = out.cost_usd is not None and out.cost_usd > max_cost_usd
    with store.connect() as c:
        # 090 (audit N03): an open attempt only. One settled by hand in the meantime (a worker start marked it
        # uncertain while this process was still waiting) keeps that settlement; the answer is in the saved receipt.
        closed = c.execute(
            "UPDATE invocations SET status='succeeded', model_actual=?, input_tokens=?, output_tokens=?, cost_usd=?, cost_known=?,"
            f" note=COALESCE(?, note), finished_at=? WHERE id=? AND status IN {_OPEN}",
            (out.model, out.input_tokens, out.output_tokens, None if out.cost_usd is None else str(out.cost_usd),
             int(out.cost_usd is not None), OVERRUN_NOTE if overrun else None, _now(), inv_id)).rowcount
        # 291: asked when the call was reserved, as a later import of this log counts it; read where it was closed
        asked_at = (c.execute("SELECT created_at FROM invocations WHERE id=?", (inv_id,)).fetchone()["created_at"]
                    if closed and reusable and request_hash else None)
    if not closed:
        log.warning("call %s/%s answered (cost %s) after it was settled by hand; the settlement stays", run_id, step_id,
                    out.cost_usd)
    elif reusable and request_hash:  # 290: kept in the answer folder too, for a run on another store (never raises)
        answer_store.save(provider, request_hash, answer, model=out.model, asked_at=asked_at)
    overall_budget.record_call(inv_id)  # 289: made on another store (a measurement's copy): into the work store's
    if overrun:
        log.warning("call %s/%s cost %s, above its reserved maximum %s", run_id, step_id, out.cost_usd, max_cost_usd)
    return Result(response=out.response, invocation_id=inv_id, replayed=False)


def recover_uncertain() -> int:
    """At worker startup: unfinished reservations become uncertain (the maximum stays committed). 066 Á30: if the
    response is already saved (the shutdown came between saving it and marking the call "succeeded"), the call becomes
    succeeded with the saved cost (failing that, with an unknown cost and the maximum committed), so repeating the step
    returns the saved response. 085 (re-audit A05): a saved cost above the reservation sets the same overrun lock as
    the normal path. 092: only the reservations of processes that have stopped; a running process (e.g. a command-line
    measurement waiting for its answer) closes its own calls. Returns the number of reservations that became uncertain."""
    with store.connect() as c:
        store.begin_immediate(c)
        live = sorted(r["holder"] for r in c.execute(
            "SELECT DISTINCT holder FROM invocations WHERE status IN ('reserved','uncertain') AND holder IS NOT NULL")
            if holder_alive(r["holder"]))
        stopped = f" AND (holder IS NULL OR holder NOT IN ({','.join('?' * len(live))}))" if live else ""
        if live:
            log.info("%d running process(es) still hold reservations; their calls stay in progress", len(live))
        recovered: list[int] = []
        for r in c.execute("SELECT i.id, i.max_cost_usd, a.payload FROM invocations i JOIN artifacts a ON a.kind=?"
                           " AND a.artifact_id=CAST(i.id AS TEXT) WHERE i.status IN ('reserved','uncertain')"
                           + stopped.replace("holder", "i.holder"), (RESPONSE_KIND, *live)).fetchall():
            saved = json.loads(r["payload"])
            cost = saved.get("cost_usd")
            overrun = cost is not None and Decimal(cost) > Decimal(r["max_cost_usd"])
            if overrun:
                log.warning("recovered call %s cost %s, above its reserved maximum %s", r["id"], cost, r["max_cost_usd"])
            c.execute("UPDATE invocations SET status='succeeded', model_actual=?, input_tokens=?, output_tokens=?, cost_usd=?,"
                      " cost_known=?, note=CASE WHEN ? THEN ? ELSE COALESCE(note, 'recovered_saved_response') END, finished_at=?"
                      " WHERE id=?",
                      (saved.get("model"), saved.get("input_tokens"), saved.get("output_tokens"), cost, int(cost is not None),
                       int(overrun), OVERRUN_NOTE, _now(), r["id"]))
            recovered.append(r["id"])
        # 231 (C2a): a free question that changes nothing has nothing to settle
        c.execute("UPDATE invocations SET status='failed', error=COALESCE(error, 'interrupted'), finished_at=?"
                  " WHERE status='reserved' AND note=?" + stopped, (_now(), REPEATABLE_NOTE, *live))
        recovered += [r["id"] for r in c.execute("SELECT id FROM invocations WHERE status='reserved'" + stopped, live)]
        marked = c.execute("UPDATE invocations SET status='uncertain' WHERE status='reserved'" + stopped, live).rowcount
    _remove_stopped_holder_files()
    for invocation_id in recovered:  # 289: on another store, the account takes each call's state now
        overall_budget.record_call(invocation_id)
    return marked


def resolve_uncertain(invocation_id: int, *, cost_usd: Decimal | None, note: str) -> None:
    """Manual resolution (e.g. after checking the provider's console): the attempt becomes `failed`, with a known cost
    or with the maximum still committed; afterwards the step can run with a new attempt.
    090 (audit N03): only an `uncertain` attempt, in one conditional write. A `reserved` one may still be in progress:
    releasing its maximum would let a second call spend the same budget while the first one can still finish and cost
    money. An interrupted process's reservation becomes uncertain at the next worker start (`recover_uncertain`), once
    that process has stopped (092).
    167 (review R-9): a known cost must be finite and between 0 and `MAX_SETTLED_COST_USD`, otherwise
    `InvalidSettlement` and nothing changes."""
    if cost_usd is not None:
        if not cost_usd.is_finite() or cost_usd < 0 or cost_usd > MAX_SETTLED_COST_USD:
            raise explained(InvalidSettlement, "a settled cost must be between 0 and {{max_settled_cost_usd}} USD, not {{cost_usd}}",
                            max_settled_cost_usd=MAX_SETTLED_COST_USD, cost_usd=cost_usd)
        cost_usd = cost_usd.copy_abs()  # -0 is stored as 0
    with store.connect() as c:
        settled = c.execute(
            "UPDATE invocations SET status='failed', cost_usd=?, cost_known=?, note=?, error=COALESCE(error, 'uncertain_resolved'),"
            " finished_at=? WHERE id=? AND status='uncertain'",
            (None if cost_usd is None else str(cost_usd), int(cost_usd is not None), note, _now(), invocation_id)).rowcount
        row = None if settled else c.execute("SELECT status FROM invocations WHERE id=?", (invocation_id,)).fetchone()
    if settled:
        overall_budget.record_call(invocation_id)  # 289: settled on another store: the account takes its cost
        return
    if row is not None and row["status"] == "reserved":
        raise explained(NotUncertain, "invocation {{invocation_id}} is still in progress (reserved); it cannot be settled by hand",
                        invocation_id=invocation_id)
    raise explained(NotUncertain, "invocation {{invocation_id}} is not uncertain", invocation_id=invocation_id)


def uncertain_list() -> list[dict[str, Any]]:
    """Calls with an uncertain outcome awaiting manual resolution (066 Á30: CLI listing before `resolve_uncertain`)."""
    with store.connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, run_id, step_id, attempt, provider, model_requested, budget_scope, max_cost_usd, created_at, status"
            " FROM invocations WHERE status='uncertain' ORDER BY id")]


def journal(run_id: str) -> list[dict[str, Any]]:
    with store.connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM invocations WHERE run_id=? ORDER BY id", (run_id,))]


def scopes_under(prefix: str) -> list[str]:
    """231 (A7e): the budget scopes that start with `prefix` (a case's step's rounds), in the order of their first call."""
    escaped = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    with store.connect() as c:
        return [r["budget_scope"] for r in c.execute(
            "SELECT budget_scope, MIN(id) AS first FROM invocations WHERE budget_scope LIKE ? ESCAPE '!'"
            " GROUP BY budget_scope ORDER BY first", (escaped + "%",))]


def scope_costs(scopes: list[str]) -> dict[str, list[dict[str, Any]]]:
    """265 (code review APPW-08): the calls of several budgets with only what a cost view adds up (provider, note,
    cost, reserved maximum), in one query; `scope_journal` read every column of each budget separately."""
    if not scopes:
        return {}
    with store.connect() as c:
        rows = c.execute("SELECT budget_scope, provider, note, cost_usd, max_cost_usd FROM invocations WHERE budget_scope IN"
                         f" ({','.join('?' * len(scopes))}) ORDER BY id", tuple(scopes)).fetchall()
    out: dict[str, list[dict[str, Any]]] = {s: [] for s in scopes}
    for r in rows:
        out[r["budget_scope"]].append(dict(r))
    return out


def scope_journal(scope: str) -> list[dict[str, Any]]:
    """All calls of one budget (run), regardless of items: for the run's cost view (040 K2)."""
    with store.connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM invocations WHERE budget_scope=? ORDER BY id", (scope,))]
