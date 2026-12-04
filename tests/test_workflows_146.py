"""146 (backlog F-package-kind-chooser; DECISIONS 146): workflows - the work packages of one job, chained.

The owner's decisions of 2026-10-11: a step-by-step wizard over templates; a template of several steps makes a
workflow of one own party and a period whose next step starts by itself once the steps it waits for are approved, as a
live run, and a paid step only within the budget a person approved in the wizard (never raised by itself); three
workflows: the monthly reconciliation, from the mailbox to the reconciliation, and both invoice sources together.

No AI call: the invoices' run is started but never processed (its approval is set by hand in the test, as a person's
would be), the bank statements are a synthetic Erste export read by code, and the mailbox is a stand-in.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from jav.app import document_processing, parties, process_runtime, work, work_readiness, work_runs, workflow_steps, workflows as wf
from jav.core import cfg, store
from jav.core.process import engine
from jav.domains.email import mailbox
from jav.runtime import worker
from jav.core import queue
from jav.app import workflow_advance
from tests import test_statement_erste_137 as erste
from tests.statement_pdf import pdf_lines_as_text

MONTH = ("2026-06-01", "2026-06-30")


@pytest.fixture
def db(tmp_path, monkeypatch):
    pdf_lines_as_text(monkeypatch)
    monkeypatch.setattr(workflow_advance, "_last_tick", 0.0)
    with store.use_store(tmp_path / "s.sqlite"):
        yield tmp_path


def _party() -> str:
    return parties.create("Example Kft.", identities=[], actor="tester")["id"]


def _invoices(folder: Path, n: int = 2) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):  # never processed: the test only makes the package and starts its run
        (folder / f"invoice-{i}.pdf").write_bytes(b"%PDF-1.4\n% synthetic invoice " + str(i).encode() + b"\n%%EOF\n")
    return folder


def _statements(folder: Path) -> Path:
    erste._export(folder, "20260630", erste.JUNE, pdf=erste.PDF_JUNE)
    return folder


def _process_all() -> None:
    while (job := queue.claim("workflow-test")) is not None:
        worker.process(job)


def _approve_by_hand(run_id: str) -> None:
    """A person's approval of the invoices' live run, which the test never processes (its items would call AI)."""
    with store.connect() as c:
        c.execute("UPDATE runs SET approval='approved', approved_by='tester', approved_at='2026-10-11T20:00:00+00:00'"
                  " WHERE run_id=?", (run_id,))


def _steps(view: dict) -> dict[str, dict]:
    return {s["id"]: s for s in view["steps"]}


# --- the templates ----------------------------------------------------------------------------------------------------------


def test_the_templates_are_the_four_kinds_and_three_workflows_each_waiting_only_for_earlier_steps():
    conf = cfg.load("workflows")
    kinds = set(conf["kinds"])
    # 181: the email routing is a fifth kind, with its own one-step template and a workflow after a mailbox download;
    # 191: the quote a sixth, with its own one-step template only; 231 (C1c): the routing is a process pack's case (kind
    # process); (C3a-2) the reconciliation too, its kind retired
    assert kinds == {"documents", "emails", "statements", "process"} == {k.kind for k in workflow_steps.kinds()}  # C3c: no quote
    groups = {g["id"] for g in conf["groups"]}
    singles = [t for t in conf["templates"] if not wf.is_workflow(t)]
    # 231 (C2d): the reconciliation's one-step template is its process pack's (kind process); the kind reconcile stays
    # for the workflows' steps until the live workflow is taken over (C2e)
    # (C3b3) the documents' and the bank statements' one-step templates are their process packs' cases too
    # (C3c) the quote's one-step template is the IT quote pack's case; (C3d) the emails' the mailbox pack's
    assert [t["steps"][0]["kind"] for t in singles] == ["process"] * 6
    assert sorted(t["id"] for t in singles) == ["bank_statements", "documents", "it_quote", "mail_routing", "mailbox",
                                                "reconciliation"]
    chains = {t["id"]: [s["kind"] for s in t["steps"]] for t in conf["templates"] if wf.is_workflow(t)}
    assert chains == {"monthly_reconciliation": ["documents", "statements", "process"],  # 231 C3a-2: the pack's case
                      "mailbox_reconciliation": ["emails", "statements", "process"],
                      "two_sources_reconciliation": ["documents", "emails", "statements", "process"],
                      "mailbox_routing": ["emails", "process"]}
    for t in conf["templates"]:
        assert t["group"] in groups
        seen: set[str] = set()
        for s in t["steps"]:
            assert s["kind"] in kinds and set(s.get("after", [])) <= seen, (t["id"], s["id"])
            seen.add(s["id"])


# --- making one ---------------------------------------------------------------------------------------------------------


def test_a_workflow_needs_a_template_of_several_steps_a_party_a_period_and_every_steps_source(db):
    party = _party()
    folder = _invoices(db / "inv")
    good = {"invoices": {"source": {"kind": "folder", "folder": str(folder)}},
            "statements": {"source": {"kind": "folder", "folder": str(folder)}}, "reconcile": {"source": {"kind": "none"}}}

    def make(**kw):
        args = {"template_id": "monthly_reconciliation", "party_id": party, "period_start": MONTH[0],
                "period_end": MONTH[1], "steps": good, "actor": "tester", "advance_now": False} | kw
        return wf.create(**args)

    for kw, message in (({"template_id": "documents"}, "one-step template"),
                        ({"template_id": "nothing"}, "unknown workflow template"),
                        ({"party_id": "party-000000000000"}, "unknown own party"),
                        ({"period_start": "2026-07-01"}, "ends before it starts"),
                        ({"steps": {k: v for k, v in good.items() if k != "statements"}}, "needs its source"),
                        ({"steps": good | {"extra": {}}}, "unknown step"),
                        ({"steps": good | {"reconcile": {"source": {"kind": "folder", "folder": str(folder)}}}}, "takes no 'folder'"),
                        ({"steps": good | {"invoices": {"source": {"kind": "folder", "folder": str(db / "nope")}}}}, "does not exist"),
                        ({"steps": good | {"invoices": {"source": good["invoices"]["source"], "budget": {"gpt": "1"}}}}, "unknown budget"),
                        ({"steps": good | {"invoices": {"source": good["invoices"]["source"], "budget": {"jev": "-1"}}}}, "between 0")):
        with pytest.raises(wf.WorkflowError, match=message):
            make(**kw)
    made = make(names={"invoices": "Example Kft. 2026-06 · Invoices"})
    steps = _steps(made)
    assert made["workflow"]["name"] == "Example Kft. 2026-06-01 – 2026-06-30" and made["total"] == 3 and made["done"] == 0
    assert [s["state"] for s in made["steps"]] == ["waiting", "waiting", "waiting"]
    assert [s["status"] for s in made["steps"]] == ["ready", "ready", "waiting"]  # the reconciliation waits for both
    assert steps["invoices"]["name"] == "Example Kft. 2026-06 · Invoices"
    assert steps["statements"]["name"] == "Example Kft. 2026-06-01 – 2026-06-30 · Bank statements"


def test_a_steps_package_must_be_of_its_kind_and_of_no_other_workflow(db):
    party = _party()
    docs = work.create_from_folder(_invoices(db / "inv"), name="Invoices", owner="tester")
    base = {"invoices": {"source": {"kind": "package", "workpackage_id": docs["id"]}},
            "statements": {"source": {"kind": "folder", "folder": str(db)}}, "reconcile": {"source": {"kind": "none"}}}
    with pytest.raises(wf.WorkflowError, match="not of a statements step's kind"):
        wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                  steps=base | {"statements": {"source": {"kind": "package", "workpackage_id": docs["id"]}}},
                  actor="tester", advance_now=False)
    made = wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                     steps=base, actor="tester", auto=False)
    assert _steps(made)["invoices"]["state"] == "linked" and wf.workflow_of(docs["id"])["id"] == made["workflow"]["id"]
    assert work_runs.run_rows(docs["id"]) == []  # the chain starts no run on a package a person brought
    with pytest.raises(wf.WorkflowError, match="already belongs to a workflow"):
        wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                  steps=base, actor="tester", advance_now=False)


# --- the chain ----------------------------------------------------------------------------------------------------------------


def test_the_monthly_reconciliation_runs_its_steps_waits_for_a_budget_and_makes_the_reconciliation_last(db):
    party = _party()
    made = wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                     steps={"invoices": {"source": {"kind": "folder", "folder": str(_invoices(db / "inv"))}},
                            "statements": {"source": {"kind": "folder", "folder": str(_statements(db / "erste"))}},
                            "reconcile": {"source": {"kind": "none"}}}, actor="tester")
    wf_id = made["workflow"]["id"]
    steps = _steps(made)
    # the invoices would cost money and no budget was approved: the package is made, its run waits for a person
    assert steps["invoices"]["state"] == steps["invoices"]["status"] == "needs_budget"
    assert steps["invoices"]["package"]["id"] and work_runs.run_rows(steps["invoices"]["package"]["id"]) == []
    assert set(steps["invoices"]["note"]["over"]) and steps["invoices"]["note"]["budget"] == {}
    # the statements are read by code for free: their live run started at once
    assert steps["statements"]["state"] == "started" and steps["statements"]["status"] == "running"
    assert work_runs.get_run(steps["statements"]["run_id"])["mode"] == "apply"
    # 231 (C3b4): the statements' package is a bank statements case's from the start; its workflow starts its run, so
    # the case's page offers no start of its own
    statements_wp = steps["statements"]["package"]["id"]
    [statements_case] = [r["id"] for r in work.list_workpackages() if r["source_kind"] == "case"
                         and document_processing.package_of(r["id"], "process") == statements_wp]
    assert document_processing.CAPABILITY.actions[0].available(statements_case, "process") is False
    # (C3b5b; the owner's decision of 2026-10-26) the invoices' package is a documents case's too, waiting for the budget
    invoices_wp = steps["invoices"]["package"]["id"]
    [invoices_case] = [r["id"] for r in work.list_workpackages() if r["source_kind"] == "case"
                       and document_processing.package_of(r["id"], "process") == invoices_wp]
    assert process_runtime.pack_of(invoices_case)[0] == "documents"
    assert document_processing.CAPABILITY.actions[0].available(invoices_case, "process") is False
    assert made["next"] == {"step": "invoices", "status": "needs_budget"}
    _process_all()  # only the statements' items are queued
    view = wf.view(wf_id)
    assert _steps(view)["statements"]["status"] == "approve"
    work_runs.approve_run(steps["statements"]["run_id"], actor="tester")
    for _ in range(2):  # (C3b4) the approved run finishes the statements case's step
        engine.turn(statements_case, wake=True)
    assert engine.state(statements_case)["status"] == "closed"
    assert wf.tick(now=1e9) == 1  # the reconciliation still waits for the invoices
    view = wf.view(wf_id)
    assert _steps(view)["statements"]["status"] == "approved" and _steps(view)["reconcile"]["status"] == "waiting"
    # a person approves a budget for the invoices: the run starts with the run's own estimate
    estimate = _steps(view)["invoices"]["note"]["estimate"]
    budget = {p: str(Decimal(v) + 1) for p, v in estimate.items()}
    view = wf.start_step(wf_id, "invoices", actor="Example Person", budget=budget)
    inv = _steps(view)["invoices"]
    assert inv["state"] == "started" and inv["budget"] == {p: str(Decimal(v)) for p, v in budget.items()}
    assert work_runs.get_run(inv["run_id"])["actor"] == "Example Person"
    _approve_by_hand(inv["run_id"])
    assert wf.tick(now=1e9) == 0  # throttled
    assert wf.tick(now=2e9) == 1
    view = wf.view(wf_id)
    rec = _steps(view)["reconcile"]
    assert rec["state"] == "started" and rec["status"] == "pairing" and view["done"] == 2
    package = work.get(rec["package"]["id"])
    assert package["source_kind"] == "case" and package["owner"] == "tester"  # 231 (C3a-2): the reconciliation's case
    assert wf.workflow_of(package["id"]) == {"id": wf_id, "name": view["workflow"]["name"], "step": "reconcile",
                                             "step_title": "Reconciliation"}
    actions = [(e["step"], e["action"]) for e in reversed(view["events"])]
    assert actions == [(None, "create"), ("invoices", "needs_budget"), ("statements", "run"), ("invoices", "budget"),
                       ("invoices", "run"), ("reconcile", "package")]
    assert next(e for e in view["events"] if e["action"] == "budget")["actor"] == "Example Person"


def test_a_step_with_nothing_new_is_done_and_leaves_no_empty_package(db):
    party = _party()
    (db / "empty").mkdir()
    statements = _statements(db / "erste")
    before = {w["id"] for w in work.list_workpackages()}
    made = wf.create(template_id="monthly_reconciliation", party_id=party, period_start="2025-01-01",
                     period_end="2025-01-31", steps={"invoices": {"source": {"kind": "folder", "folder": str(db / "empty")}},
                                                     "statements": {"source": {"kind": "folder", "folder": str(statements)}},
                                                     "reconcile": {"source": {"kind": "none"}}}, actor="tester")
    steps = _steps(made)
    assert steps["invoices"]["state"] == "nothing_new" and steps["invoices"]["done"]
    assert steps["statements"]["state"] == "nothing_new" and "outside the period" in steps["statements"]["note"]
    assert {w["id"] for w in work.list_workpackages()} == before
    # both done: the reconciliation starts, but the party has no account with a statement yet
    rec = steps["reconcile"]
    assert rec["state"] == "failed" and "no account" in rec["note"] and made["next"]["step"] == "reconcile"


def test_a_failed_step_shows_why_and_a_person_retries_it(db, monkeypatch):
    party = _party()
    folder = _invoices(db / "inv")
    calls = []

    def broken(*args, **kwargs):
        calls.append(1)
        raise OSError("the disk is gone")

    real = work.create_from_folder
    monkeypatch.setattr(work, "create_from_folder", broken)
    made = wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                     steps={"invoices": {"source": {"kind": "folder", "folder": str(folder)}, "budget": {"jev": "9", "openai": "9", "azure_di": "9"}},
                            "statements": {"source": {"kind": "folder", "folder": str(db)}},
                            "reconcile": {"source": {"kind": "none"}}}, actor="tester", auto=False)
    assert _steps(made)["invoices"]["state"] == "waiting"  # the chain is off: nothing started
    view = wf.update(made["workflow"]["id"], actor="tester", auto=True)
    inv = _steps(view)["invoices"]
    assert inv["state"] == inv["status"] == "failed" and inv["note"] == "the disk is gone" and len(calls) == 1
    monkeypatch.setattr(work, "create_from_folder", real)  # 302: only its own stand-in taken back; undo() also
    # took the shared guards (the OCR cache, the keys, OpenAI Decisions, the mailbox) away mid-test
    view = wf.start_step(view["workflow"]["id"], "invoices", actor="tester")
    assert _steps(view)["invoices"]["state"] == "started"
    with pytest.raises(wf.WorkflowError, match="cannot be started"):
        wf.start_step(view["workflow"]["id"], "invoices", actor="tester")


def test_the_mailbox_step_waits_for_its_download_then_runs_its_package(db, monkeypatch):
    party = _party()
    pulls = {"p1": {"id": "p1", "status": "running", "result": None}}
    monkeypatch.setattr(mailbox, "request_pull", lambda req, **kw: pulls["p1"] | {"request": req.model_dump(mode="json")})
    monkeypatch.setattr(mailbox, "pull", lambda pid: pulls[pid])
    request = {"accounts": ["someone@example.com"], "since_days": 31}
    made = wf.create(template_id="mailbox_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                     steps={"emails": {"source": {"kind": "mailbox", "request": request}, "budget": {"jev": "9", "openai": "9", "azure_di": "9"}},
                            "statements": {"source": {"kind": "folder", "folder": str(db)}},
                            "reconcile": {"source": {"kind": "none"}}}, actor="tester")
    wf_id = made["workflow"]["id"]
    assert _steps(made)["emails"]["state"] == "pulling" and _steps(made)["emails"]["pull_id"] == "p1"
    assert _steps(made)["emails"]["source"] == {"kind": "mailbox", "accounts": ["someone@example.com"], "folders": ["Inbox"]}
    wf.advance(wf_id, actor="tester (auto)")
    assert _steps(wf.view(wf_id))["emails"]["state"] == "pulling"
    package = work.create_from_files(sorted(_invoices(db / "mail").iterdir()), name="Mail", owner="tester")
    pulls["p1"] = {"id": "p1", "status": "ok", "result": {"workpackage": package["id"]}}
    view = wf.advance(wf_id, actor="tester (auto)")
    emails = _steps(view)["emails"]
    assert emails["state"] == "started" and emails["package"]["id"] == package["id"]
    assert work_runs.get_run(emails["run_id"])["actor"] == "tester (auto)"
    # 231 (C3d): the step's package is a mailbox case's (the mailbox pack's step kind wraps it), its run the workflow's
    [case] = [r["id"] for r in work.list_workpackages() if r["source_kind"] == "case"
              and document_processing.package_of(r["id"], "process") == package["id"]]
    assert process_runtime.pack_of(case)[0] == "mailbox"


def test_a_download_without_new_emails_is_nothing_new_and_a_failed_one_shows_its_error(db, monkeypatch):
    party = _party()
    results = iter([{"id": "a", "status": "ok", "result": {"workpackage": None}},
                    {"id": "b", "status": "error", "result": {"error": "Outlook is closed"}}])
    pulled = {}

    def request_pull(req, **kw):
        row = next(results)
        pulled[row["id"]] = row
        return row

    monkeypatch.setattr(mailbox, "request_pull", request_pull)
    monkeypatch.setattr(mailbox, "pull", lambda pid: pulled[pid])
    steps = {"emails": {"source": {"kind": "mailbox", "request": {"accounts": ["someone@example.com"]}}},
             "statements": {"source": {"kind": "folder", "folder": str(db)}}, "reconcile": {"source": {"kind": "none"}}}
    first = wf.create(template_id="mailbox_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                      steps=steps, actor="tester")
    view = wf.advance(first["workflow"]["id"], actor="tester")
    assert _steps(view)["emails"]["state"] == "nothing_new" and _steps(view)["emails"]["note"] == "no new emails"
    second = wf.create(template_id="mailbox_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                       steps=steps, actor="tester")
    view = wf.advance(second["workflow"]["id"], actor="tester")
    assert _steps(view)["emails"]["state"] == "failed" and _steps(view)["emails"]["note"] == "Outlook is closed"


def test_a_linked_package_counts_when_its_live_run_is_approved(db):
    party = _party()
    docs = work.create_from_folder(_invoices(db / "inv"), name="Invoices", owner="tester")
    made = wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                     steps={"invoices": {"source": {"kind": "folder", "folder": str(db / "inv")}},
                            "statements": {"source": {"kind": "folder", "folder": str(db)}},
                            "reconcile": {"source": {"kind": "none"}}}, actor="tester", auto=False)
    wf_id = made["workflow"]["id"]
    view = wf.link(wf_id, "invoices", docs["id"], actor="tester")
    inv = _steps(view)["invoices"]
    assert inv["state"] == "linked" and inv["status"] == "attention" and not inv["done"]  # no run yet: a person starts it
    ready = work_readiness.readiness(docs["id"])
    run_id = work_runs.start_run(docs["id"], mode="apply", expected_assignment_revision=ready["assignment_revision"],
                            input_hash=ready["input_hash"], actor="tester")["run_id"]
    _approve_by_hand(run_id)
    assert _steps(wf.view(wf_id))["invoices"]["done"]
    with pytest.raises(wf.WorkflowError, match="already belongs to a workflow"):
        wf.link(wf_id, "invoices", docs["id"], actor="tester")


def test_the_list_shows_each_workflow_with_its_steps_and_an_archived_one_only_on_request(db):
    party = _party()
    steps = {"invoices": {"source": {"kind": "folder", "folder": str(_invoices(db / "inv"))}},
             "statements": {"source": {"kind": "folder", "folder": str(db)}}, "reconcile": {"source": {"kind": "none"}}}
    a = wf.create(template_id="monthly_reconciliation", party_id=party, period_start=MONTH[0], period_end=MONTH[1],
                  steps=steps, actor="tester", auto=False, name="June")
    b = wf.create(template_id="monthly_reconciliation", party_id=party, period_start="2026-07-01", period_end="2026-07-31",
                  steps=steps, actor="tester", auto=False, name="July")
    wf.update(a["workflow"]["id"], actor="tester", archived=True)
    rows = wf.workflows()
    assert [r["name"] for r in rows] == ["July"] and rows[0]["party"] == "Example Kft."
    assert [s["status"] for s in rows[0]["steps"]] == ["ready", "ready", "waiting"] and rows[0]["next"]["step"] == "invoices"
    assert {r["name"] for r in wf.workflows(include_archived=True)} == {"June", "July"}
    with pytest.raises(wf.WorkflowError, match="archived"):
        wf.start_step(a["workflow"]["id"], "invoices", actor="tester")
    assert b["workflow"]["template_title"] == "Monthly reconciliation"


# --- the wizard's estimate ----------------------------------------------------------------------------------------------------


def test_the_estimate_is_the_recipes_item_budget_times_the_items(db):
    party = _party()
    folder = _invoices(db / "inv", n=3)
    per = workflow_advance._per_item("document")
    got = wf.estimate(kind="documents", source={"kind": "folder", "folder": str(folder)})
    assert got["items"] == 3 and got["usd"] == {p: str((v * 3).quantize(Decimal("0.0001"))) for p, v in per.items() if v}
    assert wf.estimate(kind="process", source={"kind": "none"}) == {"items": None, "usd": {}, "note": None}
    statements = wf.estimate(kind="statements", source={"kind": "folder", "folder": str(_statements(db / "erste"))},
                             party_id=party, period_start=MONTH[0], period_end=MONTH[1])
    assert (statements["statements"], statements["pdfs"], statements["usd"]) == (1, 0, {})  # read by code: free
    mail = wf.estimate(kind="emails", source={"kind": "mailbox", "request": {"accounts": ["a@example.com"], "max_items": 10}})
    assert mail["items"] == 10 and mail["usd"] == workflow_advance._times(workflow_advance._per_item("email"), 10)


# --- the service ---------------------------------------------------------------------------------------------------------------


def test_the_service_offers_the_templates_estimates_makes_shows_and_moves_a_workflow(db):
    from fastapi.testclient import TestClient

    from jav.service import api
    from tests.test_api import BASE, HUMAN

    client = TestClient(api.create_app(store_path=db / "s.sqlite"), base_url=BASE)
    party = _party()
    folder = _invoices(db / "inv")
    templates = client.get("/api/workflow-templates").json()
    assert "meta" not in templates and {t["id"] for t in templates["templates"]} >= {"monthly_reconciliation", "documents"}
    est = client.post("/api/workflows/estimate", json={"kind": "documents", "source": {"kind": "folder", "folder": str(folder)}})
    assert est.status_code == 200 and est.json()["items"] == 2
    body = {"template": "monthly_reconciliation", "party_id": party, "period_start": MONTH[0], "period_end": MONTH[1],
            "auto": False, "names": {"invoices": "June · invoices"},
            "steps": {"invoices": {"source": {"kind": "folder", "folder": str(folder)}, "budget": {"jev": "0.5"}},
                      "statements": {"source": {"kind": "folder", "folder": str(db)}},
                      "reconcile": {"source": {"kind": "none"}}}}
    nameless = client.post("/api/workflows", json=body)  # a person must be named
    assert nameless.status_code == 422 and wf.workflows() == []
    bad = client.post("/api/workflows", headers=HUMAN, json=body | {"steps": body["steps"] | {
        "invoices": {"source": {"kind": "folder", "folder": str(db / "nope")}}}})
    assert bad.status_code == 422 and "does not exist" in bad.json()["message"]
    assert client.post("/api/workflows", headers=HUMAN, json=body | {"steps": body["steps"] | {
        "invoices": {"source": {"kind": "folder", "folder": str(folder)}, "budget": {"gpt": "1"}}}}).status_code == 422
    made = client.post("/api/workflows", headers=HUMAN, json=body)
    assert made.status_code == 201, made.text
    wf_id = made.json()["workflow"]["id"]
    assert _steps(made.json())["invoices"]["budget"] == {"jev": "0.5"}
    assert [r["id"] for r in client.get("/api/workflows").json()["workflows"]] == [wf_id]
    started = client.post(f"/api/workflows/{wf_id}/steps/invoices/start", headers=HUMAN,
                          json={"budget": {"jev": "9", "openai": "9", "azure_di": "9"}})
    assert started.status_code == 200 and _steps(started.json())["invoices"]["state"] == "started"
    package = _steps(started.json())["invoices"]["package"]["id"]
    wp_view = client.get(f"/api/workpackages/{package}").json()
    assert wp_view["workflow"] == {"id": wf_id, "name": made.json()["workflow"]["name"], "step": "invoices",
                                   "step_title": "Incoming invoices"}
    assert work.get(package)["name"] == "June · invoices"
    again = client.post(f"/api/workflows/{wf_id}/steps/invoices/start", headers=HUMAN, json={})
    assert again.status_code == 422
    patched = client.patch(f"/api/workflows/{wf_id}", headers=HUMAN, json={"name": "June", "archived": True})
    assert patched.json()["workflow"]["status"] == "archived" and patched.json()["workflow"]["name"] == "June"
    assert client.get("/api/workflows").json()["workflows"] == []
    assert client.get("/api/workflows/wf-000000000000").status_code == 404
    assert client.get("/api/workflows/not-an-id").status_code == 422
