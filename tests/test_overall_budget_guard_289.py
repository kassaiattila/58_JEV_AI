"""289 (S1): a paid budget never opens by more than what is left of the owner's overall budget, and a call made on
another store (a measurement's copy) is recorded in the work store's account. Invented amounts; no AI."""

from __future__ import annotations

from decimal import Decimal

import pytest

from jav.core import calls, overall_budget, store
from tests.test_api import env  # noqa: F401 - the service tests' package with two invented invoices
from tests.test_measure_estimate_288 import work  # noqa: F401 - the estimate tests' store and seeded cache


@pytest.fixture()
def owner() -> None:
    """A work store (the tests' temporary one) with an overall budget of 1 USD for OpenAI and nothing spent."""
    overall_budget.set_total("openai", "1", note="invented", actor="Owner")


def _budget(scope: str, provider: str) -> Decimal | None:
    with store.connect() as c:
        row = c.execute("SELECT limit_usd FROM budgets WHERE scope=? AND provider=?", (scope, provider)).fetchone()
    return None if row is None else Decimal(row["limit_usd"])


def test_a_budget_above_what_is_left_is_refused_and_not_opened(owner) -> None:
    with pytest.raises(calls.OverallBudgetExceeded) as err:
        calls.set_budget("run-a", "openai", Decimal("1.50"))
    assert isinstance(err.value, calls.BudgetExceeded)
    assert str(err.value) == "the OpenAI budget of 1.50 USD is more than the 1.000000 USD left of the overall budget"
    assert err.value.template.startswith("the {{budget}} budget of {{amount}} USD")  # the interface translates it
    assert _budget("run-a", "openai") is None


def test_a_budget_within_it_opens_and_a_rise_is_checked_by_the_rise(owner) -> None:
    calls.set_budget("run-b", "openai", Decimal("0.60"))
    calls.set_budget("run-b", "openai", Decimal("0.60"))  # a run started again with the same budget
    calls.set_budget("run-b", "openai", Decimal("1.50"))  # a rise of 0.90: an open budget spends nothing yet
    with pytest.raises(calls.OverallBudgetExceeded):
        calls.set_budget("run-b", "openai", Decimal("2.60"))  # a rise of 1.10
    calls.set_budget("run-b", "openai", Decimal("0.10"))  # lowered: nothing to check
    assert _budget("run-b", "openai") == Decimal("0.10")


def test_an_existing_budget_is_kept_and_only_a_new_one_checked(owner) -> None:
    calls.ensure_budget("run-c", "openai", Decimal("0.80"))
    calls.ensure_budget("run-c", "openai", Decimal("5"))  # completing a half-finished start: the one there stays
    assert _budget("run-c", "openai") == Decimal("0.80")
    with pytest.raises(calls.OverallBudgetExceeded):
        calls.ensure_budget("run-d", "openai", Decimal("1.20"))


def test_what_is_spent_and_held_narrows_it_and_decisions_share_openai_s(owner) -> None:
    calls.set_budget("run-e", "openai", Decimal("1"))
    calls.invoke(run_id="run-e", step_id="s1", provider="openai_decisions", model="invented",
                 max_cost_usd=Decimal("0.30"), budget_scope="run-e",
                 fn=lambda: calls.Outcome(response={}, cost_usd=Decimal("0.70")))  # costs more than it reserved
    assert overall_budget.left("openai") == Decimal("0.30")
    with pytest.raises(calls.OverallBudgetExceeded):
        calls.set_budget("run-f", "openai_decisions", Decimal("0.40"))  # pooled into OpenAI's budget


def test_without_an_overall_budget_or_in_a_stand_in_round_nothing_is_checked(owner) -> None:
    calls.set_budget("run-g", "jev", Decimal("50"))  # no overall budget set for JEV
    with overall_budget.not_counted():
        calls.set_budget("run-h", "openai", Decimal("1000"))  # the free estimate's unlimited budget
    assert _budget("run-g", "jev") == Decimal(50) and _budget("run-h", "openai") == Decimal(1000)


def test_a_measurement_above_what_is_left_never_starts(owner) -> None:
    with pytest.raises(calls.OverallBudgetExceeded):
        with calls.measurement("cli-test-round", {"openai": Decimal("2")}):
            pytest.fail("the round must not start")


def test_a_paid_call_on_a_copy_counts_in_the_work_store(owner, tmp_path) -> None:
    copy = tmp_path / "measure-copy.sqlite"
    with store.use_store(copy):
        with calls.measurement("cli-test-copy", {"openai": Decimal("0.50")}) as scope:
            calls.invoke(run_id=scope, step_id="s1", provider="openai", model="invented", max_cost_usd=Decimal("0.20"),
                         budget_scope=scope, fn=lambda: calls.Outcome(response={}, cost_usd=Decimal("0.15")))

            class CutOff(RuntimeError):  # an answer cut off at its cap: a failure at a certain cost
                known_outcome = calls.Outcome(response=None, cost_usd=Decimal("0.05"))

            def cut_off() -> calls.Outcome:
                raise CutOff("cut off")

            with pytest.raises(CutOff):
                calls.invoke(run_id=scope, step_id="s2", provider="openai", model="invented",
                             max_cost_usd=Decimal("0.20"), budget_scope=scope, fn=cut_off)
    row = overall_budget.status("openai")[0]
    assert (row["spent_elsewhere_usd"], row["spent_here_usd"], row["held_usd"]) == (Decimal("0.20"), 0, 0)
    assert row["left_usd"] == Decimal("0.80")
    with store.connect(store.STORE_PATH) as c:
        assert {r["how"] for r in c.execute("SELECT how FROM overall_budget_elsewhere")} == {"closed"}


def test_the_service_answers_a_refused_start_with_its_message(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from jav.core.user_messages import explained
    from jav.service import api

    app = api.create_app(store_path=tmp_path / "s.sqlite")

    @app.get("/api/_test/overall")
    def refused() -> None:
        raise explained(calls.OverallBudgetExceeded, "the {{budget}} budget of {{amount}} USD is more than the {{left}} USD"
                        " left of the overall budget", budget="OpenAI", amount="1.50", left="1.00")

    app.router.routes[:0] = [app.router.routes.pop()]  # ahead of the interface's catch-all route
    r = TestClient(app, base_url="http://127.0.0.1").get("/api/_test/overall")
    assert r.status_code == 409 and r.json()["error"] == "overall_budget_exceeded"
    assert r.json()["params"] == {"budget": "OpenAI", "amount": "1.50", "left": "1.00"}


def test_an_uncertain_call_on_a_copy_is_held_until_it_is_settled(owner, tmp_path) -> None:
    copy = tmp_path / "measure-copy.sqlite"
    with store.use_store(copy):
        with calls.measurement("cli-test-uncertain", {"openai": Decimal("0.50")}) as scope:
            def timed_out() -> calls.Outcome:
                raise TimeoutError("no answer after sending")

            with pytest.raises(TimeoutError):
                calls.invoke(run_id=scope, step_id="s1", provider="openai", model="invented",
                             max_cost_usd=Decimal("0.30"), budget_scope=scope, fn=timed_out)
            (row,) = calls.uncertain_list()
    held = overall_budget.status("openai")[0]
    assert (held["held_usd"], held["spent_elsewhere_usd"], held["left_usd"]) == (row_max(row), 0, 1 - row_max(row))
    with store.use_store(copy):
        calls.resolve_uncertain(row["id"], cost_usd=Decimal("0.12"), note="the provider's console")
    settled = overall_budget.status("openai")[0]
    assert (settled["held_usd"], settled["spent_elsewhere_usd"], settled["left_usd"]) == (0, Decimal("0.12"), Decimal("0.88"))


def row_max(row: dict) -> Decimal:
    return Decimal(str(row["max_cost_usd"]))


def _no_run_left(db) -> bool:
    with store.use_store(db), store.connect() as c:
        return c.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0 and c.execute(
            "SELECT COUNT(*) FROM budgets").fetchone()[0] == 0


def test_a_run_start_above_what_is_left_leaves_nothing_behind(env, capsys) -> None:  # noqa: F811 - the fixture
    from jav.cli import main
    from tests.test_api import _ready_wp, _start

    for budget in ("openai", "jev"):
        overall_budget.set_total(budget, "0", note="invented: nothing to spend", actor="Owner")
    wp = _ready_wp(env["client"], env["folder"])
    r = _start(env["client"], wp["id"])
    assert r.status_code == 409, r.text
    assert r.json()["error"] == "overall_budget_exceeded" and "left of the overall budget" in r.json()["message"]
    assert _no_run_left(env["db"])  # no queued run without a budget and jobs stands in the way of a later start
    assert main(["run-start", wp["id"], "--mode", "apply"]) == 2
    assert capsys.readouterr().out.startswith("Refused: the ")
    assert _no_run_left(env["db"])
    overall_budget.set_total("jev", "50", note="invented: raised", actor="Owner")
    overall_budget.set_total("openai", "50", note="invented: raised", actor="Owner")
    assert _start(env["client"], wp["id"]).status_code == 201  # once raised, the same start goes


def test_the_free_estimates_open_no_paid_budget_and_spend_nothing(owner, tmp_path, monkeypatch) -> None:
    import json

    from typesafe_sdk import Noul

    from jav.ai import jev
    from jav.core import config
    from jav.evals import jev_estimate

    overall_budget.set_total("jev", "1", note="invented", actor="Owner")
    before = overall_budget.status()
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "_model_versions.json").write_text(json.dumps({config.JEV_MODEL: {"model": "jev-1.13.0"}}), encoding="utf-8")

    def step(name, out) -> None:  # a step as the estimate runs one: an unlimited budget and a stand-in question
        with calls.measurement(f"jev-estimate-{name}", {"jev": jev_estimate.NO_LIMIT}) as scope:
            jev.get_adapter().ask("est-q", {"text": "invented"}, {"a": Noul(instructions="Is it there?")}, run_id=scope)

    monkeypatch.setattr(jev_estimate, "run_step", step)
    jev_estimate.estimate(["invented"], tmp_path / "out", cache_dir=cache)
    assert overall_budget.status() == before  # neither refused nor recorded as spent


def test_the_free_estimate_of_a_measurement_round_opens_no_paid_budget_and_spends_nothing(work) -> None:  # noqa: F811 - the fixture
    from jav.evals import measure_estimate
    from tests import test_measure_estimate_288 as m

    source, cache, out = work
    overall_budget.set_total("openai", "1", note="invented", actor="Owner")
    overall_budget.set_total("jev", "1", note="invented", actor="Owner")
    before = overall_budget.status()
    s = m._set("rules:invented", jev_states=[{"text": "seeded"}, {"text": "new"}], gpt_prompts=["note one"])
    (row,) = measure_estimate.estimate_round([s], store_path=source, cache_dir=cache, out=out)["sets"]
    assert row["error"] is None and row["complete"]
    assert overall_budget.status() == before


def test_a_run_s_budgets_are_checked_together_per_budget_they_spend(owner) -> None:
    calls.within_overall({"openai": Decimal("0.60")})
    with pytest.raises(calls.OverallBudgetExceeded):  # 0.60 + 0.60 of OpenAI's budget: more than the 1 USD left
        calls.within_overall({"openai": Decimal("0.60"), "openai_decisions": Decimal("0.60")})
    calls.within_overall({"jev": Decimal("40")})  # none set for JEV


def _ready_budget(client, wp_id: str) -> dict[str, Decimal]:
    from jav.core import providers

    ready = client.get(f"/api/workpackages/{wp_id}/workflow/readiness").json()
    return providers.pooled({p: Decimal(v) for p, v in ready["budget"].items()})


def test_a_repeated_start_returns_the_run_even_after_it_spent(env) -> None:  # noqa: F811 - the fixture
    from tests.test_api import _ready_wp, _start

    wp = _ready_wp(env["client"], env["folder"])
    budget = _ready_budget(env["client"], wp["id"])
    for b in ("openai", "jev"):  # exactly the run's budget: it fits once
        overall_budget.set_total(b, str(budget.get(b, Decimal(0))), note="invented: the run's own budget", actor="Owner")
    first = _start(env["client"], wp["id"])
    assert first.status_code == 201, first.text
    with store.connect(store.STORE_PATH) as c:  # the run spent meanwhile: what is left is below its budget now
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at) VALUES ('spent','s',1,'jev','succeeded','0.01','0.01',1,'2026-12-02T10:00:00+00:00')")
    assert budget.get("jev", Decimal(0)) > 0 and overall_budget.left("jev") < budget["jev"]  # the check would refuse it
    again = _start(env["client"], wp["id"])  # a double click: the same run, nothing new opened
    assert again.status_code == 200 and again.json()["run_id"] == first.json()["run_id"] and again.json()["deduped"]


def test_a_refusal_after_the_run_s_row_stops_the_run(env, monkeypatch) -> None:  # noqa: F811 - the fixture
    from jav.app import work_runs
    from tests.test_api import _ready_wp, _start

    for b in ("openai", "jev"):
        overall_budget.set_total(b, "0", note="invented: nothing to spend", actor="Owner")
    wp = _ready_wp(env["client"], env["folder"])
    with monkeypatch.context() as late:  # what is left changed after the check
        late.setattr(calls, "within_overall", lambda amounts: None)
        r = _start(env["client"], wp["id"])
    assert r.status_code == 409, r.text
    with store.use_store(env["db"]), store.connect() as c:
        runs = c.execute("SELECT status, stopped_at FROM runs").fetchall()
    assert [(row["status"], row["stopped_at"] is not None) for row in runs] == [("cancelled", True)]
    assert work_runs.pending_items(wp["id"], "apply")  # its items wait for a new start, none counts as running
    for b in ("openai", "jev"):
        overall_budget.set_total(b, "50", note="invented: raised", actor="Owner")
    again = _start(env["client"], wp["id"])  # the same start once the budget allows it: a new run, not the stopped one
    assert again.status_code == 201, again.text
    with store.use_store(env["db"]), store.connect() as c:
        jobs = {r["run_id"]: r["n"] for r in c.execute("SELECT run_id, COUNT(*) AS n FROM jobs GROUP BY run_id")}
    assert again.json()["run_id"] != runs_id(env["db"], "cancelled") and set(jobs) == {again.json()["run_id"]}


def test_the_start_up_recovery_on_a_copy_records_each_call_s_state(owner, tmp_path) -> None:
    copy = tmp_path / "measure-copy.sqlite"
    with store.use_store(copy):
        with store.connect() as c:
            answered = c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd,"
                                 " created_at) VALUES ('m','a',1,'openai','reserved','0.20','2026-12-02T10:00:00+00:00')").lastrowid
            c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, created_at)"
                      " VALUES ('m','b',1,'openai','reserved','0.30','2026-12-02T10:00:00+00:00')")
        store.save_artifact(calls.RESPONSE_KIND, str(answered), {"response": {}, "model": "invented", "input_tokens": 1,
                                                                   "output_tokens": 1, "cost_usd": "0.05"})
        assert calls.recover_uncertain() == 1  # the one without a saved answer becomes uncertain
    row = overall_budget.status("openai")[0]
    assert (row["spent_elsewhere_usd"], row["held_usd"], row["left_usd"]) == (Decimal("0.05"), Decimal("0.30"), Decimal("0.65"))


def test_an_overspent_overall_budget_still_lets_a_lower_or_unchanged_budget_be_set(owner) -> None:
    calls.set_budget("run-k", "openai", Decimal("0.50"))
    overall_budget.correct("openai", "1.20", note="invented: spent on a deleted copy", actor="Owner")  # 0.20 below zero
    assert overall_budget.left("openai") == Decimal("-0.20")
    calls.set_budget("run-k", "openai", Decimal("0.50"))  # the same limit set again: no rise
    calls.set_budget("run-k", "openai", Decimal("0.10"))  # lowered
    calls.set_budget("run-l", "openai", Decimal(0))  # a budget of nothing
    calls.within_overall({"openai": Decimal(0)})
    with pytest.raises(calls.OverallBudgetExceeded):
        calls.set_budget("run-k", "openai", Decimal("0.11"))  # any rise is refused now


def test_a_repeated_start_of_a_half_started_run_that_cannot_get_its_budget_stops_it(env) -> None:  # noqa: F811
    from tests.test_api import _ready_wp, _start

    wp = _ready_wp(env["client"], env["folder"])
    first = _start(env["client"], wp["id"])
    assert first.status_code == 201, first.text
    with store.use_store(env["db"]), store.connect() as c:  # the start broke off after the run's row (063)
        c.execute("DELETE FROM budgets")
        c.execute("DELETE FROM jobs")
    for b in ("openai", "jev"):
        overall_budget.set_total(b, "0", note="invented: nothing to spend", actor="Owner")
    again = _start(env["client"], wp["id"])
    assert again.status_code == 409, again.text
    with store.use_store(env["db"]), store.connect() as c:
        assert [r["status"] for r in c.execute("SELECT status FROM runs")] == ["cancelled"]


def runs_id(db, status: str) -> str:
    with store.use_store(db), store.connect() as c:
        return c.execute("SELECT run_id FROM runs WHERE status=?", (status,)).fetchone()["run_id"]


def test_a_stopped_run_is_never_filled_in_by_a_repeated_start(env) -> None:  # noqa: F811 - the fixture
    from tests.test_api import _ready_wp, _start

    wp = _ready_wp(env["client"], env["folder"])
    first = _start(env["client"], wp["id"])
    assert first.status_code == 201, first.text
    with store.use_store(env["db"]), store.connect() as c:  # a half-started run stopped before this code freed its key
        c.execute("DELETE FROM budgets")
        c.execute("DELETE FROM jobs")
        c.execute("UPDATE runs SET status='cancelled'")
    again = _start(env["client"], wp["id"])
    assert again.status_code == 200 and again.json()["deduped"]  # the stopped run, as it is
    with store.use_store(env["db"]), store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0  # nothing to process, nothing to pay

