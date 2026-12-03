"""298 (the owner's decision of 2026-12-03): what is left of the overall budget also holds what the queued and running
runs have not spent of their budgets yet.

Plain-language summary: what is left used to subtract only the calls already made or reserved, so two runs started
side by side could each fit and together go past the overall budget. Now a queued or running run's budget, less what
its calls have committed, is held from what is left; a finished run holds nothing, and a run's own calls are still
checked against its own budget only. Invented runs, budgets and calls in a temporary store; no AI.
"""

from __future__ import annotations

import sqlite3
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
    with closing(sqlite3.connect(":memory:")) as c:
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE budgets (scope TEXT, provider TEXT, limit_usd TEXT, created_at TEXT)")
        assert ob._run_reservations(c) == {}


def test_the_budget_command_says_what_the_runs_hold(wp, capsys) -> None:
    with store.connect(store.STORE_PATH) as c:
        _run(c, wp, "run-q", "queued", jev="0.40")
    assert main(["budget"]) == 0
    assert "reserved for queued and running runs (their budgets not spent yet): 0.400000" in capsys.readouterr().out
