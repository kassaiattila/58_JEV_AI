"""289: the owner's overall budget per paid budget (OpenAI, JEV): what was approved, what was spent, what is left.

Plain-language summary: every paid measurement's sub-budget comes out of an overall budget the owner approved per
provider, but nothing kept its remainder: the store's call log sees only its own calls, and measurements often run on a
copy of the store. This module keeps the overall budget in the work store: its amount, every change a version with who
set it, when and why; the spending recorded from calls made on another store copy; and the owner's corrections. From
these and the call log it tells what is spent and what is left, and the call log refuses to open a budget larger than
what is left (`jav/core/calls.py`).

- **Where:** always the work store (`store.STORE_PATH`), also while a process runs on a copy (a measurement round, a
  before/after snapshot): the overall budget is the installation's, not the copy's. No work store yet (a fresh
  installation, the tests' empty default): nothing is set, nothing is checked, nothing recorded.
- **Spent:** the known cost of every call in the work store's call log, per budget (`providers.budget_of`: OpenAI
  Decisions' calls count in OpenAI's), plus what was spent elsewhere (`overall_budget_elsewhere`, one row per call,
  never twice) and the corrections. **Held:** the reserved maximum of the calls whose cost is not known (reserved,
  uncertain, failed or answered without a cost), as a run's budget counts them. **Reserved for runs** (298, the
  owner's decision of 2026-12-03): what the queued and running runs (the application's `runs` table) have not spent of
  their budgets yet. **Left:** the amount less all three.
- **Elsewhere:** a call made on another store is recorded when it closes (`record_call`), or later from that store's
  call log (`import_stores`), keyed by its run, step, attempt, provider and time, so a store copied from the work store
  (whose calls are already in the work store's log) adds nothing twice. A call whose cost is not known yet there (still
  reserved, uncertain, failed without a cost) is recorded as held at its maximum, and its row takes the known cost once
  the call is settled (recorded again, or read again).
- `not_counted()`: a stand-in round (the free estimate) neither checks nor records: it sends nothing.

Money: `Decimal`, kept as text. Layer: shared core; it imports only the store, the providers, the versions and who acts;
it reads the application's `runs` table by name (298), and a store without it holds nothing for runs.
"""

from __future__ import annotations

import contextlib
import logging
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from jav.core import identity, providers, store, store_copies, versions
from jav.core.clock import utc_stamp as _now
from jav.core.decisions import RevisionConflict
from jav.core.user_messages import explained

log = logging.getLogger(__name__)

__all__ = ["BudgetValueError", "CommittedUnreadable", "UnknownBudget", "budget_ids", "committed", "correct", "import_stores", "left", "not_counted",
           "record_call", "room", "set_total", "status"]

store.register_schema("runtime.overall_budget", """
-- 289: the overall budget per paid budget, every change a version of its own (`jav/core/versions.py`)
CREATE TABLE IF NOT EXISTS overall_budget_versions (
    budget_id       TEXT NOT NULL,     -- a budget of the provider registry: openai, jev, azure_di
    version         INTEGER NOT NULL,
    state           TEXT NOT NULL,     -- draft | active | superseded | retired
    usd             TEXT NOT NULL,     -- Decimal
    note            TEXT NOT NULL,     -- why it is set so
    made_by         TEXT NOT NULL,
    made_by_id      TEXT,
    made_at         TEXT NOT NULL,
    activated_by    TEXT,
    activated_by_id TEXT,
    activated_at    TEXT,
    retired_by      TEXT,
    retired_by_id   TEXT,
    retired_at      TEXT,
    PRIMARY KEY (budget_id, version)
);
-- 289: the owner's corrections of what is spent (a positive amount spent where no call log shows it, a negative one
-- given back)
CREATE TABLE IF NOT EXISTS overall_budget_corrections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    budget_id   TEXT NOT NULL,
    usd         TEXT NOT NULL,
    note        TEXT NOT NULL,
    made_by     TEXT NOT NULL,
    made_by_id  TEXT,
    made_at     TEXT NOT NULL
);
-- 289: the calls made on another store (a measurement's copy), one row per call
CREATE TABLE IF NOT EXISTS overall_budget_elsewhere (
    call_key    TEXT PRIMARY KEY,      -- run | step | attempt | provider | when
    budget_id   TEXT NOT NULL,
    provider    TEXT NOT NULL,
    usd         TEXT NOT NULL,         -- its known cost, or its reserved maximum when not known
    known       INTEGER NOT NULL,
    store       TEXT NOT NULL,         -- the store it was made on
    recorded_at TEXT NOT NULL,
    how         TEXT NOT NULL          -- closed (recorded as it closed or was settled) | imported
);
""")


class UnknownBudget(versions.VersionNotFound):
    """No such budget in the provider registry, or no such version."""


class BudgetStateError(versions.VersionStateError):
    """A version not in a state that allows this."""


class CommittedUnreadable(TypeError):
    """300 (T-keret-uto-299): the call log's exact committed sum met a call marked known without an amount (never
    written by the call log, only by hand); it names the call and its budget scope. A `TypeError`, as the bare one it
    replaces (204: the sum fails rather than counting the call as something it is not), so nothing that let it through
    before catches it now."""


class BudgetValueError(ValueError):
    """An amount that is not a number, a negative overall budget, or a change without a reason."""


VERSIONS = versions.VersionTable("overall_budget_versions", "budget_id", UnknownBudget, BudgetStateError)
_off: ContextVar[bool] = ContextVar("jav_overall_budget_off", default=False)


@contextlib.contextmanager
def not_counted() -> Iterator[None]:
    """A stand-in round (nothing is sent): no budget it opens is checked against the overall budget, and none of its
    stand-in calls is recorded as spent."""
    token = _off.set(True)
    try:
        yield
    finally:
        _off.reset(token)


def counted() -> bool:
    """Whether checks and records apply now: not inside `not_counted`, and a work store exists."""
    return not _off.get() and store.STORE_PATH.is_file()


def budget_ids() -> list[str]:
    """The budgets an overall budget can be set for, in the provider registry's order."""
    return providers.budgets()


def _budget(budget_id: str) -> str:
    try:
        return providers.check_budget(budget_id)
    except ValueError as exc:
        raise UnknownBudget(str(exc)) from exc


# one separator after a non-zero number and exactly three digits: a thousands separator or a decimal one ("1.000")
_TWO_WAYS = re.compile(r"-?[1-9]\d{0,2}[.,]\d{3}")


def _amount(value: Decimal | str, *, signed: bool) -> Decimal:
    text = str(value).strip()
    if not isinstance(value, Decimal) and _TWO_WAYS.fullmatch(text):  # the shared number rule refuses it too (081)
        raise explained(BudgetValueError, "{{value}} can be read two ways: write the amount without a thousands separator "
                        "(1000) or with two decimals (1.00)", value=text)
    try:
        usd = Decimal(text.replace(",", "."))  # the Hungarian decimal comma too
    except (InvalidOperation, ValueError) as exc:
        raise explained(BudgetValueError, "not an amount: {{value}}", value=value) from exc
    if not usd.is_finite():
        raise explained(BudgetValueError, "not an amount: {{value}}", value=value)
    if not signed and usd < 0:
        raise explained(BudgetValueError, "an overall budget cannot be negative: {{value}}", value=value)
    return usd


def _reason(note: str | None) -> str:
    text = (note or "").strip()
    if not text:
        raise explained(BudgetValueError, "say why it changes")
    return text


@contextlib.contextmanager
def _work() -> Iterator[sqlite3.Connection]:
    with store.connect(store.STORE_PATH) as c:
        yield c


def set_total(budget_id: str, usd: Decimal | str, *, note: str, actor: identity.Who,
              expected_version: int | None = None) -> dict[str, Any]:
    """Sets the overall budget: a new version, active at once (the one before it superseded). Returns its status. With
    `expected_version` (the active version the page read, 0 for none), one set meanwhile is not overwritten
    (`RevisionConflict`); None: not checked (the command line)."""
    _budget(budget_id)
    amount, why = _amount(usd, signed=False), _reason(note)
    with _work() as c:
        store.begin_immediate(c)
        if expected_version is not None:
            active = c.execute("SELECT version FROM overall_budget_versions WHERE budget_id=? AND state=?",
                               (budget_id, versions.ACTIVE)).fetchone()
            if (active["version"] if active else 0) != expected_version:
                raise explained(RevisionConflict, "the overall budget changed meanwhile; reload it")
        try:
            version = int(VERSIONS.latest(c, budget_id)["version"]) + 1
        except UnknownBudget:
            version = 1
        c.execute("INSERT INTO overall_budget_versions(budget_id, version, state, usd, note, made_by, made_by_id, made_at)"
                  " VALUES (?,?,?,?,?,?,?,?)", (budget_id, version, versions.DRAFT, str(amount), why,
                                                identity.name_of(actor), identity.id_of(actor), _now()))
        VERSIONS.activate(c, budget_id, version, actor=actor)
    log.info("overall budget %s set to %s USD (version %s) by %s: %s", budget_id, amount, version,
             identity.name_of(actor), why)
    return _after_save(budget_id, total_usd=amount, version=version)


def correct(budget_id: str, usd: Decimal | str, *, note: str, actor: identity.Who) -> dict[str, Any]:
    """Records a correction of what is spent (positive: spent where no call log shows it; negative: given back)."""
    _budget(budget_id)
    amount, why = _amount(usd, signed=True), _reason(note)
    if amount == 0:
        raise explained(BudgetValueError, "a correction of 0 changes nothing")
    with _work() as c:
        c.execute("INSERT INTO overall_budget_corrections(budget_id, usd, note, made_by, made_by_id, made_at)"
                  " VALUES (?,?,?,?,?,?)", (budget_id, str(amount), why, identity.name_of(actor),
                                            identity.id_of(actor), _now()))
    log.info("overall budget %s corrected by %s USD by %s: %s", budget_id, amount, identity.name_of(actor), why)
    return _after_save(budget_id)


def _after_save(budget_id: str, *, total_usd: Decimal | None = None, version: int | None = None) -> dict[str, Any]:
    """The status after a change that is already saved. 308 (T-keret-uto-299): when it cannot be read (a locked or
    damaged store), the saved change is still no failure (a correction repeated after an error would count twice): the
    reply says what was saved, that what is left is not known now (`left_usd` None) and why (`status_error`). A
    correction's reply names no total (None there would read as "not set"); a reader checks `status_error` first."""
    try:
        return status(budget_id)[0]
    except (sqlite3.Error, OSError, ArithmeticError, LookupError, TypeError, ValueError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        log.warning("overall budget %s: the change is saved, but its status cannot be read now: %s", budget_id, reason,
                    exc_info=True)
        saved = {} if total_usd is None else {"total_usd": total_usd, "version": version}
        return {"budget": budget_id, "label": providers.label(budget_id), **saved, "left_usd": None,
                "status_error": reason}


def _key(row: Any) -> str:
    return "|".join(str(row[k]) for k in ("run_id", "step_id", "attempt", "provider", "created_at"))


def _cost(row: Any) -> tuple[Decimal, bool]:
    """A call's cost: its known cost, or (unknown) its reserved maximum."""
    if row["cost_known"] and row["cost_usd"] is not None:
        return Decimal(str(row["cost_usd"])), True
    return Decimal(str(row["max_cost_usd"] or 0)), False


_CALL = "SELECT run_id, step_id, attempt, provider, created_at, status, cost_usd, cost_known, max_cost_usd FROM invocations"


def record_call(invocation_id: int) -> None:
    """A call that closed (or was settled) on another store than the work store goes into the work store's account:
    its known cost, or its maximum held while the cost is not known (an uncertain outcome), taken over by the known
    cost when it is settled. A failure to record is told, never raised: the call is made and paid, and its answer or
    its own error must reach the caller; `budget-import` brings it in later."""
    if not counted() or store.current_path().resolve() == store.STORE_PATH.resolve():
        return
    try:
        with store.connect() as here:
            row = here.execute(_CALL + " WHERE id=?", (invocation_id,)).fetchone()
        if row is not None:
            _record([row], str(store.current_path()), "closed")
    except Exception as exc:  # noqa: BLE001 - a side record after the paid call: logged with its cause, never in the caller's way
        log.warning("overall budget: the call %s made on %s could not be recorded (%s: %s); `python -m jav.cli "
                    "budget-import` from the main folder brings it in", invocation_id, store.current_path(),
                    type(exc).__name__, exc)


def _record(rows: Iterable[Any], where: str, how: str) -> int:
    """Records each call once; a row still held (cost not known) takes the call's later state."""
    changed = 0
    with _work() as c:
        for r in rows:
            usd, known = _cost(r)
            changed += c.execute("INSERT INTO overall_budget_elsewhere(call_key, budget_id, provider, usd, known, store,"
                                 " recorded_at, how) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(call_key) DO UPDATE SET"
                                 " usd=excluded.usd, known=excluded.known, recorded_at=excluded.recorded_at,"
                                 " how=excluded.how WHERE overall_budget_elsewhere.known=0"
                                 " AND (excluded.known=1 OR excluded.usd <> overall_budget_elsewhere.usd)",
                                 (_key(r), providers.budget_of(r["provider"]), r["provider"], str(usd), int(known),
                                  where, _now(), how)).rowcount
    return changed


def import_stores(paths: Iterable[Path]) -> dict[str, Any]:
    """The calls of other stores (every `*.sqlite` under the paths given; the work store itself, the backups, copies of
    it, and the free estimates' store copies, whose costs are stand-ins, left out and counted: `store_copies`) that
    the work store's call log does not hold: recorded once, a known cost as spent elsewhere, an unknown one held at
    its maximum until a later read finds it settled. Returns per budget what it added as spent and as held, the stores
    read, what was left out and what it skipped (a path that does not exist, a file that is no store). Stores are only
    read."""
    with _work() as c:
        mine = {_key(r) for r in c.execute(_CALL)}
        kept = {r["call_key"]: bool(r["known"]) for r in c.execute("SELECT call_key, known FROM overall_budget_elsewhere")}
    found = store_copies.find(paths, work=store.STORE_PATH)
    read, added, held, skipped = 0, {}, {}, found.skipped
    for f in found.files:
        rows = store_copies.read(f, _CALL, skipped=skipped)
        if rows is None:
            continue
        read += 1
        new = []
        for r in rows:
            key, (usd, known) = _key(r), _cost(r)
            if key in mine or kept.get(key) or (key in kept and not known):
                continue  # in the work store's log, recorded with its cost, or still held as it was
            new.append(r)
            kept[key] = known
            into = added if known else held
            into[providers.budget_of(r["provider"])] = into.get(providers.budget_of(r["provider"]), Decimal(0)) + usd
        if new:
            _record(new, str(f), "imported")
    return {"stores_read": read, "added_usd": added, "held_usd": held, "backups_left_out": found.backups,
            "estimates_left_out": found.estimates, "skipped": skipped}


OPEN_RUNS = ("queued", "running")  # 298: the runs whose unspent budgets are held from what is left


def committed(c: sqlite3.Connection, scope: str, provider: str | None = None, *, exact: bool = True) -> Decimal:
    """What is committed in a budget scope, each call at its known cost or, unknown, its reserved maximum: of the
    budget `provider` spends from (every provider sharing it, so OpenAI Decisions' calls count in OpenAI's), or of
    all. 299: the one sum the call log's budget check (`calls`) and the runs' reservations read; it was written twice.
    A call marked known without an amount is never written by the call log, only by hand. `exact` (the call log's rule,
    204): it fails the sum, so the run's own reservation refuses rather than counting it as something it is not. Not
    `exact` (the overview: what the runs hold, beside what is held): it is counted at its reserved maximum, as `held`
    counts it (`_cost`), so one damaged row does not stop every budget opening and the Cost budget page."""
    members = providers.sharing(providers.budget_of(provider)) if provider else []
    rows = c.execute("SELECT id, cost_usd, cost_known, max_cost_usd FROM invocations WHERE budget_scope=?"
                     + (f" AND provider IN ({','.join('?' * len(members))})" if members else ""),
                     (scope, *members)).fetchall()
    total = Decimal(0)
    for r in rows:
        if exact:
            if r["cost_known"] and r["cost_usd"] is None:
                raise CommittedUnreadable(f"call {r['id']} in budget scope {scope} is marked as of known cost but has "
                                          "no amount (the call log never writes such a row): correct it by hand")
            total += Decimal(r["cost_usd"]) if r["cost_known"] else Decimal(r["max_cost_usd"])
        else:
            total += _cost(r)[0]
    return total


def _run_reservations(c: sqlite3.Connection) -> dict[str, Decimal]:
    """298 (the owner's decision of 2026-12-03): per budget, what the queued and running runs have not spent of their
    budgets yet (a run's budget less what its calls have committed, each call at its known cost or, unknown, its
    reserved maximum; never below 0), so runs side by side never go past the overall budget together. A run's own
    calls are checked against its own budget only (the overall budget is checked when a budget opens or rises), so a
    running run is never refused what its budget holds. A store without runs holds nothing. 299: a call marked known
    without an amount (only ever written by hand) counts at its maximum here, as in `held` (`committed(exact=False)`)."""
    if not store.has_table(c, "runs"):
        return {}
    marks = ",".join("?" * len(OPEN_RUNS))
    rows = c.execute(f"SELECT b.scope, b.provider, b.limit_usd FROM budgets b JOIN runs r ON r.run_id = b.scope"
                     f" WHERE r.status IN ({marks})", OPEN_RUNS).fetchall()
    out: dict[str, Decimal] = {}
    for row in rows:
        budget = providers.budget_of(row["provider"])
        unspent = Decimal(row["limit_usd"]) - committed(c, row["scope"], row["provider"], exact=False)
        if unspent > 0:
            out[budget] = out.get(budget, Decimal(0)) + unspent
    return out


def status(budget_id: str | None = None) -> list[dict[str, Any]]:
    """Per budget (one, or every one): the overall budget (None when not set) with its version, what is spent in the
    work store's call log, elsewhere and by correction, what is held for calls of unknown cost, what the queued and
    running runs have not spent of their budgets yet (298), and what is left (None without an overall budget)."""
    wanted = [_budget(budget_id)] if budget_id else budget_ids()
    if not store.STORE_PATH.is_file():
        return [_row(b, None, {}, [], [], [], Decimal(0)) for b in wanted]
    with _work() as c:
        store.begin_read(c)  # 298 (review): one snapshot, so a call made meanwhile is in both reads or in neither
        calls = c.execute("SELECT provider, status, cost_usd, cost_known, max_cost_usd FROM invocations").fetchall()
        elsewhere = c.execute("SELECT budget_id, usd, known FROM overall_budget_elsewhere").fetchall()
        corrections = c.execute("SELECT * FROM overall_budget_corrections ORDER BY id DESC").fetchall()
        history = c.execute("SELECT * FROM overall_budget_versions ORDER BY budget_id, version DESC").fetchall()
        reserved = _run_reservations(c)
    spent: dict[tuple[str, bool], Decimal] = {}
    for r in calls:
        usd, known = _cost(r)
        key = (providers.budget_of(r["provider"]), known)
        spent[key] = spent.get(key, Decimal(0)) + usd
    return [_row(b, next((h for h in history if h["budget_id"] == b and h["state"] == versions.ACTIVE), None), spent,
                 [e for e in elsewhere if e["budget_id"] == b], [k for k in corrections if k["budget_id"] == b],
                 [h for h in history if h["budget_id"] == b], reserved.get(b, Decimal(0))) for b in wanted]


def _row(budget_id: str, active: Any, spent: dict[tuple[str, bool], Decimal], elsewhere: list[Any],
         corrections: list[Any], history: list[Any], runs: Decimal) -> dict[str, Any]:
    here = spent.get((budget_id, True), Decimal(0))
    held = spent.get((budget_id, False), Decimal(0)) + sum((Decimal(e["usd"]) for e in elsewhere if not e["known"]),
                                                           Decimal(0))
    away = sum((Decimal(e["usd"]) for e in elsewhere if e["known"]), Decimal(0))
    fixed = sum((Decimal(k["usd"]) for k in corrections), Decimal(0))
    total = Decimal(active["usd"]) if active is not None else None
    return {"budget": budget_id, "label": providers.label(budget_id),
            "total_usd": total, "version": active["version"] if active is not None else None,
            "spent_here_usd": here, "spent_elsewhere_usd": away, "corrections_usd": fixed, "held_usd": held,
            "reserved_for_runs_usd": runs,
            "left_usd": None if total is None else total - here - away - fixed - held - runs,
            "history": [{"version": h["version"], "state": h["state"], "usd": Decimal(h["usd"]), "note": h["note"],
                         "by": h["made_by"], "at": h["made_at"]} for h in history],
            "corrections": [{"usd": Decimal(k["usd"]), "note": k["note"], "by": k["made_by"], "at": k["made_at"]}
                            for k in corrections]}


def left(budget_id: str) -> Decimal | None:
    """What is left of the budget's overall budget; None when none is set, when checks do not apply now
    (`not_counted`, no work store), or for a name the registry does not know as a budget."""
    return room(budget_id)[0]


def room(budget_id: str) -> tuple[Decimal | None, Decimal]:
    """312 (T-keret-uto-299): what is left (as `left`) and what the queued and running runs hold of the overall budget
    (their budgets not spent yet, already taken from what is left), so a refusal can say that part frees up."""
    if not counted() or budget_id not in budget_ids():
        return None, Decimal(0)
    row = status(budget_id)[0]
    return row["left_usd"], row["reserved_for_runs_usd"]
