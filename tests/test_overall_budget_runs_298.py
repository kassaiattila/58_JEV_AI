"""298 (the owner's decision of 2026-12-03): what is left of the overall budget also holds what the queued and running
runs have not spent of their budgets yet.

Plain-language summary: what is left used to subtract only the calls already made or reserved, so two runs started
side by side could each fit and together go past the overall budget. Now a queued or running run's budget, less what
its calls have committed, is held from what is left; a finished run holds nothing, and a run's own calls are still
checked against its own budget only. Invented runs, budgets and calls in a temporary store; no AI.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing
from decimal import Decimal

import pytest

from jav.app import work
from jav.cli import main
from jav.core import calls, store
from jav.core import overall_budget as ob

WHEN = "2026-12-03T10:00:00+00:00"


@pytest.fixture()
def wp() -> str:
    return work.create_workpackage(name="Invented", source_kind="manual", source_ref=None)["id"]


def _run(c, wp_id: str, run_id: str, status: str, **budgets: str) -> None:
    c.execute("INSERT INTO runs(run_id,workpackage_id,dedup_key,mode,assignment_revision,recipe_id,recipe_version,"
              "recipe_hash,recipe,params,input,input_hash,status,actor,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (run_id, wp_id, f"key-{run_id}", "shadow", 1, "invented", 1, "a" * 16, "{}", "{}", "{}", "b" * 16, status,
               "Owner", WHEN))
    for provider, usd in budgets.items():
        c.execute("INSERT INTO budgets(scope, provider, limit_usd, created_at) VALUES (?,?,?,?)", (run_id, provider, usd, WHEN))


def _call(c, scope: str, provider: str, cost: str | None, max_cost: str, step: str = "s") -> None:
    c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
              " created_at, budget_scope) VALUES (?,?,?,?,?,?,?,?,?,?)",
              (scope, step, 1, provider, "succeeded" if cost else "uncertain", max_cost, cost, int(cost is not None), WHEN,
               scope))


def _row(budget: str) -> dict:
    return ob.status(budget)[0]


def test_a_running_run_s_unspent_budget_is_held_from_what_is_left(wp) -> None:
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-a", "running", openai="1.00", jev="0.10")
        _call(c, "run-a", "openai_decisions", "0.20", "0.50", "d")  # OpenAI Decisions spends OpenAI's budget
        _call(c, "run-a", "openai", None, "0.30")  # unknown cost: its maximum
    ob.set_total("openai", "20", note="set", actor="Owner")
    openai = _row("openai")
    assert (openai["spent_here_usd"], openai["held_usd"], openai["reserved_for_runs_usd"]) == (
        Decimal("0.20"), Decimal("0.30"), Decimal("0.50"))  # 1.00 less the 0.50 committed
    assert openai["left_usd"] == Decimal("19.00") and ob.left("openai") == Decimal("19.00")
    assert _row("jev")["reserved_for_runs_usd"] == Decimal("0.10")


def test_the_open_runs_on_one_budget_add_up(wp) -> None:
    """Review: the point of it all, two runs side by side on one budget: each fits alone, not both together."""
    ob.set_total("jev", "2", note="set", actor="Owner")
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-q", "queued", jev="0.40")
        _run(c, wp, "run-r", "running", jev="0.70")
        _call(c, "run-r", "jev", "0.20", "0.30")
    assert _row("jev")["reserved_for_runs_usd"] == Decimal("0.90")  # 0.40 + (0.70 - 0.20)
    assert ob.left("jev") == Decimal("0.90")  # 2 - 0.20 spent - 0.90 reserved
    with pytest.raises(calls.OverallBudgetExceeded):
        calls.within_overall({"jev": Decimal("0.95")})  # beside one of them alone it would fit
    calls.within_overall({"jev": Decimal("0.90")})


def test_a_run_subtracts_only_its_own_calls(wp) -> None:
    """Review: what a run committed is read by the calls' budget, not by their flow's run id, and another scope's calls
    on the same budget (a measurement, another run) are no part of it."""
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-a", "running", jev="0.70")
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at, budget_scope) VALUES ('flow-of-run-a', 's', 1, 'jev', 'succeeded', '0.30', '0.20', 1, ?,"
                  " 'run-a')", (WHEN,))  # a work run's call: its flow's own run id, the run's budget
        _call(c, "measure:invented", "jev", "0.50", "0.50")  # another scope on the same budget
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at, budget_scope) VALUES ('run-a', 'x', 1, 'jev', 'succeeded', '0.10', '0.10', 1, ?,"
                  " 'measure:other')", (WHEN,))  # named after the run, but another budget's
    assert _row("jev")["reserved_for_runs_usd"] == Decimal("0.50")  # 0.70 - 0.20, its own call only


def test_the_open_runs_are_the_application_s_stoppable_ones() -> None:
    """Review: the core names the open run states itself; they stay those the application can stop (queued, running)."""
    from jav.app import work_runs

    assert ob.OPEN_RUNS == work_runs.STOPPABLE


def test_a_queued_run_holds_its_whole_budget_and_a_finished_one_nothing(wp) -> None:
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-q", "queued", jev="0.40")
        for n, done in enumerate(("needs_review", "done", "failed", "cancelled")):
            _run(c, wp, f"run-{n}", done, jev="5")
    assert _row("jev")["reserved_for_runs_usd"] == Decimal("0.40")


def test_a_run_that_spent_its_budget_holds_nothing_more(wp) -> None:
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-o", "running", jev="0.05")
        _call(c, "run-o", "jev", "0.08", "0.10")  # past its budget: never a negative reservation
    ob.set_total("jev", "1", note="set", actor="Owner")
    assert _row("jev")["reserved_for_runs_usd"] == Decimal(0) and ob.left("jev") == Decimal("0.92")


def test_a_new_budget_is_refused_beside_a_running_run_s_reservation(wp) -> None:
    ob.set_total("jev", "1", note="set", actor="Owner")
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-a", "running", jev="0.70")
    with pytest.raises(calls.OverallBudgetExceeded, match="more than the 0.300000 USD left"):
        calls.within_overall({"jev": Decimal("0.50")})  # fits alone, not beside run-a
    calls.within_overall({"jev": Decimal("0.30")})


def test_a_running_run_keeps_its_own_budget(wp) -> None:
    """Its own budget is already held: setting it again checks only a rise, against what is left beside it."""
    ob.set_total("jev", "1", note="set", actor="Owner")
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-a", "running", jev="0.70")
    calls.set_budget("run-a", "jev", Decimal("0.70"))  # no rise: nothing to check, though only 0.30 is left
    calls.set_budget("run-a", "jev", Decimal("1.00"))  # a rise of 0.30: fits what is left
    with pytest.raises(calls.OverallBudgetExceeded):
        calls.set_budget("run-a", "jev", Decimal("1.01"))


def test_a_store_without_runs_holds_nothing() -> None:
    """Through the helper itself: a store's set-up makes every registered table again (the runs table too), so a
    store without one is reached only on a bare connection."""
    with closing(sqlite3.connect(":memory:")) as c:
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE budgets (scope TEXT, provider TEXT, limit_usd TEXT, created_at TEXT)")
        assert ob._run_reservations(c) == {}


def test_the_budget_command_says_what_the_runs_hold(wp, capsys) -> None:
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-q", "queued", jev="0.40")
    assert main(["budget"]) == 0
    assert "reserved for queued and running runs (their budgets not spent yet): 0.400000" in capsys.readouterr().out


@pytest.mark.parametrize("opening", ["set_budget", "ensure_budget"])
def test_two_budgets_opened_at_the_same_moment_are_checked_one_after_the_other(wp, monkeypatch, opening) -> None:
    """Review: the check and the write are under one write lock. The first opening waits a moment between reading what
    is left and writing its row; the second, started meanwhile, waits for it and is checked beside it."""
    ob.set_total("jev", "1", note="set", actor="Owner")
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-x", "queued")
        _run(c, wp, "run-y", "queued")
    real, first_read = ob.room, threading.Event()  # 312: the check reads what is left and what the runs hold

    def slow_room(budget):
        room = real(budget)
        if not first_read.is_set():
            first_read.set()
            time.sleep(0.5)  # the second opening starts meanwhile
        return room

    monkeypatch.setattr(ob, "room", slow_room)
    outcome: dict[str, str] = {}

    def open_one(scope: str) -> None:
        try:
            getattr(calls, opening)(scope, "jev", Decimal("0.60"))
            outcome[scope] = "opened"
        except calls.OverallBudgetExceeded:
            outcome[scope] = "refused"

    first = threading.Thread(target=open_one, args=("run-x",))
    first.start()
    assert first_read.wait(5)
    second = threading.Thread(target=open_one, args=("run-y",))
    second.start()
    first.join(10)
    second.join(10)
    assert outcome == {"run-x": "opened", "run-y": "refused"}  # 0.60 + 0.60 is more than the 1 USD


def test_what_is_left_reads_the_calls_and_the_runs_in_one_snapshot(wp, monkeypatch) -> None:
    """Review: a call a running run makes between reading the call log and reading the runs is in both or in neither;
    read apart, it would be missing from what is spent and already subtracted from the run's reservation."""
    ob.set_total("jev", "2", note="set", actor="Owner")
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-s", "running", jev="0.70")
    real = ob._run_reservations  # the seam between the two reads: the last read of `status`'s snapshot

    def a_call_meanwhile(c):
        with closing(sqlite3.connect(str(store.STORE_PATH), timeout=5)) as other:
            other.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd,"
                          " cost_known, created_at, budget_scope) VALUES ('run-s', 'm', 1, 'jev', 'succeeded', '0.30',"
                          " '0.20', 1, ?, 'run-s')", (WHEN,))
            other.commit()
        return real(c)

    monkeypatch.setattr(ob, "_run_reservations", a_call_meanwhile)
    assert _row("jev")["left_usd"] == Decimal("1.30")  # read apart: 1.50 (the call missing, its run holding 0.20 less)
    monkeypatch.setattr(ob, "_run_reservations", real)
    assert _row("jev")["left_usd"] == Decimal("1.30")  # afterwards: 0.20 spent, 0.50 reserved


def test_a_read_snapshot_begins_only_outside_a_transaction(tmp_path) -> None:
    """The store's helper for one snapshot (298): it begins a read transaction, and inside one (a write lock, a shared
    session's block) it does nothing rather than fail."""
    with closing(sqlite3.connect(str(tmp_path / "snapshot.sqlite"))) as c:
        store.begin_read(c)
        assert c.in_transaction
        store.begin_read(c)  # already in one: nothing
        c.commit()
        store.begin_immediate(c)
        store.begin_read(c)  # under a write lock: nothing
        assert c.in_transaction


def test_a_hand_damaged_call_in_an_open_run_is_held_at_its_maximum(wp) -> None:
    """299 (review): a call marked known without an amount (never written by the call log, only by hand) in an open
    run's scope counts at its reserved maximum in what the run holds, as `held` counts it: the overview and every
    budget opening go on (the run's own reservation still refuses it, `tests/test_run_scaling_204.py`)."""
    ob.set_total("jev", "2", note="set", actor="Owner")
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-d", "running", jev="0.70")
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at, budget_scope) VALUES ('run-d', 'd', 1, 'jev', 'succeeded', '0.30', NULL, 1, ?, 'run-d')",
                  (WHEN,))
    row = _row("jev")
    assert row["reserved_for_runs_usd"] == Decimal("0.40")  # 0.70 - 0.30
    assert row["held_usd"] == Decimal("0.30") and row["left_usd"] == Decimal("1.30")  # 2 - 0.30 - 0.40
    calls.within_overall({"jev": Decimal("1.30")})  # a budget opening is checked, not stopped
    with pytest.raises(ob.CommittedUnreadable, match="in budget scope run-d is marked as of known cost"):
        with store.connect(store.STORE_PATH) as c:
            ob.committed(c, "run-d", "jev")  # the call log's exact rule (204) still refuses the sum, naming the call
