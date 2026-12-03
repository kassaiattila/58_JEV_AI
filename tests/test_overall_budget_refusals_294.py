"""294 (the 289 review's findings (3) and (8)): business work outside a work run (a quote's proposal or letter, a rule
proposal, a case's paid step: every one opens its cap through `calls.outside_run`) is refused before any call when its
cap is above what is left of the overall budget, opens nothing and shows why; a run whose budget is refused after its
row was written is stopped with a log line naming it. Invented data; no paid call.
"""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest

from jav.app import product_sets, rule_proposal_runs
from jav.core import calls, overall_budget, queue, store
from tests.test_api import env  # noqa: F401 - the service tests' package with two invented invoices

ANNA = "Minta Anna"
GENERAL = "inv_general_conditions@1"


def _budgets() -> list:
    with store.connect() as c:
        return c.execute("SELECT scope, provider FROM budgets").fetchall()


def test_business_work_above_what_is_left_never_starts_and_opens_nothing(tmp_path) -> None:
    with store.use_store(tmp_path / "w.sqlite"):
        overall_budget.set_total("openai", "0.10", note="invented", actor="Owner")
        with pytest.raises(calls.OverallBudgetExceeded, match="more than the 0.100000 USD left"):
            with calls.outside_run("quote-wp-invented", {"openai": Decimal("0.50")}):
                pytest.fail("the work must not start")
        assert _budgets() == []
        with calls.outside_run("quote-wp-invented", {"openai": Decimal("0.05")}) as scope:  # within it: opens
            assert scope == "quote-wp-invented"
        assert [(r["scope"], r["provider"]) for r in _budgets()] == [("quote-wp-invented", "openai")]


def test_a_rule_proposal_run_above_what_is_left_fails_and_says_why(tmp_path) -> None:
    sample = product_sets.load()
    written = product_sets.write_documents(sample, tmp_path / "documents")
    with store.use_store(tmp_path / "runs.sqlite"):
        product_sets.install(sample, maker=ANNA)
        overall_budget.set_total("jev", "0.10", note="invented", actor="Owner")
        started = rule_proposal_runs.start(GENERAL, written["inv_general_conditions"], catalogue="property", actor=ANNA,
                                           proposer="stand_in:golden_products", limits={"jev": Decimal("0.50")},
                                           verify=True)
        rule_proposal_runs.process_job(queue.claim("test", kinds=(rule_proposal_runs.JOB_KIND,)))
        run = rule_proposal_runs.run(started["run_id"])
        assert run["state"] == "failed" and "OverallBudgetExceeded" in run["error"]
        assert "more than the 0.100000 USD left of the overall budget" in run["error"]
        assert run["proposals"] == [] and _budgets() == []


def test_a_refusal_after_the_run_s_row_is_logged_with_the_run(env, monkeypatch, caplog) -> None:  # noqa: F811
    from tests.test_api import _ready_wp, _start

    for b in ("openai", "jev"):
        overall_budget.set_total(b, "0", note="invented: nothing to spend", actor="Owner")
    wp = _ready_wp(env["client"], env["folder"])
    with monkeypatch.context() as late, caplog.at_level(logging.WARNING, logger="jav.app.work"):
        late.setattr(calls, "within_overall", lambda amounts: None)  # what is left changed after the check
        assert _start(env["client"], wp["id"]).status_code == 409
    with store.use_store(env["db"]), store.connect() as c:
        run_id = c.execute("SELECT run_id FROM runs").fetchone()["run_id"]
    assert any(f"run {run_id} stopped before it started" in r.getMessage() and "overall budget" in r.getMessage()
               for r in caplog.records)
