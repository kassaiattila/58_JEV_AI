"""312 (the owner's decision of 2026-12-05): the service's side of the visible bundle.

Plain-language summary: a paid budget above what is left of the overall budget is refused; when queued and running
runs hold part of the overall budget, the refusal now says how much, as that part frees up when they finish. The
backup command says when no earlier backup holds a copy of a further folder it left out. Invented amounts and runs.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from jav.app import work
from jav.core import calls, store
from jav.core import overall_budget as ob
from jav.core.user_messages import message_fields

WHEN = "2026-12-05T10:00:00+00:00"


@pytest.fixture()
def wp() -> str:
    return work.create_workpackage(name="Invented", source_kind="manual", source_ref=None)["id"]


def _running(wp_id: str, run_id: str, openai: str) -> None:
    with store.connect(store.STORE_PATH) as c:
        c.execute("INSERT INTO runs(run_id,workpackage_id,dedup_key,mode,assignment_revision,recipe_id,recipe_version,"
                  "recipe_hash,recipe,params,input,input_hash,status,actor,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, wp_id, f"key-{run_id}", "shadow", 1, "invented", 1, "a" * 16, "{}", "{}", "{}", "b" * 16,
                   "running", "Owner", WHEN))
        c.execute("INSERT INTO budgets(scope, provider, limit_usd, created_at) VALUES (?,?,?,?)",
                  (run_id, "openai", openai, WHEN))


def test_the_room_says_what_is_left_and_what_the_runs_hold(wp) -> None:
    ob.set_total("openai", "2", note="an invented amount", actor="Owner")
    assert ob.room("openai") == (Decimal("2"), Decimal("0"))
    _running(wp, "run-a", "0.75")
    assert ob.room("openai") == (Decimal("1.25"), Decimal("0.75")) and ob.left("openai") == Decimal("1.25")
    assert ob.room("gemini") == (None, Decimal("0"))  # no such budget: no check


def test_a_refusal_names_what_the_queued_and_running_runs_hold(wp) -> None:
    ob.set_total("openai", "2", note="an invented amount", actor="Owner")
    _running(wp, "run-a", "0.75")
    with pytest.raises(calls.OverallBudgetExceeded) as refused:
        calls.set_budget("run-b", "openai", Decimal("1.50"))
    assert str(refused.value) == ("the OpenAI budget of 1.50 USD is more than the 1.250000 USD left of the overall "
                                  "budget; queued and running runs hold another 0.750000 USD of it until they finish")


def test_a_refusal_without_runs_says_what_is_left_only(wp) -> None:
    ob.set_total("openai", "1", note="an invented amount", actor="Owner")
    with pytest.raises(calls.OverallBudgetExceeded) as refused:
        calls.set_budget("run-b", "openai", Decimal("1.50"))
    assert str(refused.value) == "the OpenAI budget of 1.50 USD is more than the 1.000000 USD left of the overall budget"


def test_the_refusal_reaches_the_interface_as_a_template_it_translates(wp) -> None:
    ob.set_total("openai", "2", note="an invented amount", actor="Owner")
    _running(wp, "run-a", "0.75")
    with pytest.raises(calls.OverallBudgetExceeded) as refused:
        calls.set_budget("run-b", "openai", Decimal("1.50"))
    fields = message_fields(refused.value)
    assert fields["template"].endswith("queued and running runs hold another {{runs}} USD of it until they finish")
    assert fields["params"]["runs"] == "0.750000"
