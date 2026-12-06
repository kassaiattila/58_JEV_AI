"""320 (batch scan split): a split original is in no run's input and its earlier result counts nowhere - not in the
readiness check, a run's frozen input, the package's result and workbook, its release, a run's open to-dos, a run's
cached records, the reconciliation's input mark, or the quote requests offered - and its parts' files stay where
they were written. Invented PDFs, a fake JEV client, no paid call."""

import json
from pathlib import Path

import pytest

from jav.app import datasets, item_split, package_release, package_result, work, work_readiness, work_runs, work_views
from jav.core import store
from jav.domains.finance import reconcile_package
from jav.domains.quotes import quote_request
from tests import test_flexible_package_160c as fp
from tests.pdfgen import write_mixed_pdf
from tests.test_flexible_package_160c import HUMAN, _assign, _package, _start, _start_pending

env = fp.env  # a store of its own, two invented invoices, a fake JEV client


@pytest.fixture
def split_env(env):
    write_mixed_pdf(env["folder"] / "scan.pdf", [
        ("text", ["Page 1 of 1", "INVOICE", "Number: MINTA-101"]),
        ("text", ["Page 1 of 2", "INVOICE", "Number: MINTA-102"]),
        ("text", ["Page 2 of 2", "items"]),
    ])
    wp = _package(env["client"], env["folder"])
    scan = next(i for i in wp["items"] if i["source_path"].endswith("scan.pdf"))
    return {**env, "wp": wp, "scan": scan["item_id"]}


def _split(e, parts=((1,), (2, 3))) -> dict:
    wp = work.get(e["wp"]["id"])
    return item_split.split_item(wp["id"], e["scan"], parts=[list(p) for p in parts], expected_revision=wp["revision"],
                                 actor="tester")


def _undo(e) -> dict:
    wp = work.get(e["wp"]["id"])
    return item_split.undo_split(wp["id"], e["scan"], expected_revision=wp["revision"], actor="tester", reason="one")


def _part_ids(e) -> set[str]:
    return {p["item_id"] for p in item_split.active(e["wp"]["id"])[e["scan"]]["parts"]}


def _processed(wp_id: str, item_id: str, run_id: str, *, mode: str = "shadow", approved: bool = False,
               doc_type: str = "invoice_hu", todo: bool = False) -> None:
    """A finished run of the package that left a result for the item (as before its split)."""
    at = "2026-12-06T09:00:00+00:00"
    flow = work_runs.flow_run_id(run_id, item_id)
    frozen = next(i for i in work.get(wp_id)["items"] if i["item_id"] == item_id)  # as a run's start freezes it
    with store.connect() as c:
        c.execute("INSERT INTO runs(run_id, workpackage_id, dedup_key, mode, assignment_revision, recipe_id, recipe_version,"
                  " recipe_hash, recipe, params, input, input_hash, status, approval, actor, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, wp_id, run_id, mode, 1, "processing", 1, "h", "{}", "{}",
                   json.dumps({"items": [frozen]}), "h", "done",
                   "approved" if approved else None, "tester", at))
        c.execute("INSERT INTO run_items(run_id, item_id, status, final_status, flow_run_id, updated_at) VALUES (?,?,?,?,?,?)",
                  (run_id, item_id, "done", "done", flow, at))
        c.execute("INSERT INTO jobs(kind, run_id, payload, status, available_at, finished_at, created_at)"
                  " VALUES (?,?,?,?,?,?,?)", ("run_item", run_id, json.dumps({"item_id": item_id}), "done", at, at, at))
    store.insert_datapoints(run_id=flow, doc_id=item_id, doc_type=doc_type, arm="S",
                            datapoints={"invoice_number": "MINTA-101"}, field_conf={}, validation=[], route="auto",
                            review_reasons=[], final_status="done")
    if todo:
        store.review_enqueue(subject_kind="document", subject_id=item_id, run_id=flow, reasons=["needs:look"])


def test_readiness_and_a_run_s_frozen_input_hold_the_parts_not_the_original(split_env) -> None:
    e = split_env
    c, wp_id = e["client"], e["wp"]["id"]
    _assign(c, wp_id)
    assert work_readiness.readiness(wp_id)["counts"]["items"] == 3
    invoice = next(i["item_id"] for i in e["wp"]["items"] if i["source_path"].endswith("invoice_1.pdf"))
    _processed(wp_id, invoice, "run-trial-done")  # a finished trial of one invoice: the others are pending
    _split(e)
    ready = work_readiness.readiness(wp_id)
    assert ready["counts"]["items"] == 4  # two invoices and two parts; the original is not counted
    assert not [w for w in ready["warnings"] if "disappeared" in w["message"]]  # a part's file is kept
    pending = _start_pending(c, wp_id, mode="shadow")
    assert pending.status_code in (200, 201), pending.text
    later = {i["item_id"] for i in work_runs.get_run(pending.json()["run_id"])["input"]["items"]}
    assert e["scan"] not in later and _part_ids(e) <= later and invoice not in later and len(later) == 3
    run = work_runs.get_run(_start(c, wp_id, mode="apply")["run_id"])
    frozen = {i["item_id"] for i in run["input"]["items"]}
    assert e["scan"] not in frozen and _part_ids(e) <= frozen and len(frozen) == 4


def test_a_part_s_original_file_stays_where_it_was_written(split_env) -> None:
    e = split_env
    after = _split(e)
    parts = [i for i in after["items"] if i["item_id"] in _part_ids(e)]
    assert all(Path(p["source_path"]).is_file() for p in parts)
    assert all(Path(p["source_path"]).parent == item_split.parts_folder(e["wp"]["id"], e["scan"]) for p in parts)
    assert {work.original_state(p) for p in parts} == {"same"}


def test_the_package_s_result_and_its_release_leave_out_an_original_approved_before_its_split(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _processed(wp_id, e["scan"], "run-approved", mode="apply", approved=True)
    assert e["scan"] in package_result.in_use(work.get(wp_id))
    before = package_release.view(wp_id)
    assert {i["item_id"]: i["tier"] for i in before["items"]}[e["scan"]] == "approved"
    assert not any(b["code"] == "nothing_to_release" for b in before["blockers"])
    _split(e)
    assert e["scan"] not in package_result.in_use(work.get(wp_id))
    assert datasets.result_parts({"workpackage_id": wp_id}) == []  # the parts have no result yet; the original none
    after = package_release.view(wp_id)
    assert e["scan"] not in {i["item_id"] for i in after["items"]}
    assert any(b["code"] == "nothing_to_release" for b in after["blockers"])
    _undo(e)
    assert e["scan"] in package_result.in_use(work.get(wp_id))


def test_a_trial_result_before_the_split_leaves_the_package_s_result_table(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _processed(wp_id, e["scan"], "run-trial")
    assert [sorted(keep or ()) for _run, keep in datasets.result_parts({"workpackage_id": wp_id})] == [[e["scan"]]]
    _split(e)
    assert datasets.result_parts({"workpackage_id": wp_id}) == []


def test_a_run_s_open_to_dos_and_cached_records_drop_the_original_and_come_back_after_an_undo(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _processed(wp_id, e["scan"], "run-open", todo=True)

    def open_reasons() -> tuple[int, int, int]:
        """The run's open to-dos, the To-dos tab's and the package list's (incl. earlier runs')."""
        run = next(r["open_reasons"] for r in work_runs.run_rows(wp_id) if r["run_id"] == "run-open")
        tab = work_views.workpackage_reviews(wp_id)["open_reasons"]
        listed = next(r["open_reasons_all"] for r in work_views.workpackage_list() if r["id"] == wp_id)
        return run, tab, listed

    marks = [datasets._run_fingerprint({"run_id": "run-open"})]
    assert open_reasons() == (1, 1, 1)
    _split(e)
    marks.append(datasets._run_fingerprint({"run_id": "run-open"}))
    assert open_reasons() == (0, 0, 0)
    _undo(e)
    marks.append(datasets._run_fingerprint({"run_id": "run-open"}))
    assert open_reasons() == (1, 1, 1)
    assert marks[0] != marks[1] != marks[2]  # the cached records follow the split and its undo (the parts are then
    # removed items of the package)


def test_the_reconciliation_s_input_mark_sees_the_split_mark_alone(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    before = reconcile_package.inputs_mark(keep_seconds=10**9)
    with store.connect() as c:
        work.mark_split(c, wp_id, e["scan"], 99)
    assert reconcile_package.inputs_mark(keep_seconds=10**9) != before


def test_a_split_original_read_as_a_quote_request_is_not_offered(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _processed(wp_id, e["scan"], "run-quote", doc_type=quote_request.TYPE)
    assert (wp_id, e["scan"]) in quote_request.found()
    _split(e)
    assert (wp_id, e["scan"]) not in quote_request.found()
    _undo(e)
    assert (wp_id, e["scan"]) in quote_request.found()


def test_the_service_refuses_a_split_of_something_that_is_not_a_pdf(split_env) -> None:
    e = split_env
    note = e["root"] / "note.txt"
    note.write_text("a note", encoding="utf-8")
    c, wp = e["client"], work.get(e["wp"]["id"])
    r = c.post(f"/api/workpackages/{wp['id']}/items", headers=HUMAN, json={"paths": [str(note)], "expected_revision":
                                                                          wp["revision"]})
    if r.status_code != 200:  # this package kind takes PDFs only: the operation is checked on its own then
        pytest.skip(r.text)
    item = next(i for i in work.get(wp["id"])["items"] if i["source_path"].endswith("note.txt"))
    answer = c.get(f"/api/workpackages/{wp['id']}/items/{item['item_id']}/split")
    assert answer.status_code == 422 and "only a PDF" in answer.text


def test_two_originals_of_the_same_name_keep_their_own_parts(split_env) -> None:
    e = split_env
    other = e["root"] / "other" / "scan.pdf"
    other.parent.mkdir()
    write_mixed_pdf(other, [("text", ["Page 1 of 1", "INVOICE", "Number: MINTA-201"]),
                            ("text", ["Page 1 of 1", "LETTER", "Dear Customer"])])
    c, wp = e["client"], work.get(e["wp"]["id"])
    r = c.post(f"/api/workpackages/{wp['id']}/items", headers=HUMAN,
               json={"paths": [str(other)], "expected_revision": wp["revision"]})
    assert r.status_code == 200, r.text
    second = next(i["item_id"] for i in work.get(wp["id"])["items"] if i["source_path"] == str(other.resolve()))
    _split(e, parts=((1,), (2, 3)))
    wp = work.get(wp["id"])
    item_split.split_item(wp["id"], second, parts=[[1], [2]], expected_revision=wp["revision"], actor="tester")
    parts = [i for i in work.get(wp["id"])["items"] if i["item_id"] in set(item_split.parts_of(wp["id"]))]
    assert len(parts) == 4 and len({p["source_path"] for p in parts}) == 4
    assert {work.original_state(p) for p in parts} == {"same"}  # the second split overwrote nothing


def test_a_release_after_the_split_holds_the_parts_not_the_original_approved_before_it(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _processed(wp_id, e["scan"], "run-approved", mode="apply", approved=True)
    _split(e)
    for n, part in enumerate(sorted(_part_ids(e))):
        _processed(wp_id, part, f"run-part-{n}", mode="apply")  # the parts' live runs, not approved yet
    view = package_release.view(wp_id)
    assert package_release.result_mark(wp_id) == view["mark"]
    version = package_release.release(wp_id, actor="tester", expected_mark=view["mark"])
    released = dict(version["items"])
    assert set(released) == _part_ids(e) and e["scan"] not in released


def test_the_backfill_of_a_first_version_leaves_out_an_original_approved_before_its_split(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _processed(wp_id, e["scan"], "run-approved", mode="apply", approved=True)
    assert [b["workpackage_id"] for b in package_release.backfill(dry_run=True)] == [wp_id]
    _split(e)
    assert package_release.backfill(dry_run=True) == []  # nothing approved is left to release: the parts are new


@pytest.mark.parametrize("how", ["undone", "made again"])
def test_a_part_of_a_split_no_longer_in_force_is_never_restored_or_added_again(split_env, how) -> None:
    e = split_env
    c, wp_id = e["client"], e["wp"]["id"]
    first = _split(e)
    old = next(i for i in first["items"] if i["item_id"] in _part_ids(e) and i["source_path"].endswith("(2-3).pdf"))
    if how == "undone":
        _undo(e)
    else:
        _split(e, parts=((1,), (2,), (3,)))
    wp = work.get(wp_id)
    with pytest.raises(ValueError, match="part of a split no longer in force"):
        work.restore_item(wp_id, old["item_id"], expected_revision=wp["revision"], actor="tester")
    r = c.post(f"/api/workpackages/{wp_id}/items/{old['item_id']}/restore", headers=HUMAN,
               json={"expected_revision": wp["revision"]})
    assert r.status_code == 422 and "split the original again" in r.text
    with pytest.raises(ValueError, match="part of a split no longer in force"):  # its file added again by an intake
        work.add_items(wp_id, [Path(old["source_path"])], kind="document", expected_revision=wp["revision"])
    assert work.get(wp_id)["revision"] == wp["revision"]  # nothing changed
    assert old["item_id"] not in {i["item_id"] for i in item_split.runnable(work.get(wp_id))["items"]}


def test_a_part_a_person_removed_from_a_split_in_force_can_be_restored(split_env) -> None:
    e = split_env
    wp_id = e["wp"]["id"]
    _split(e)
    _split(e, parts=((1,), (2,), (3,)))  # page 1's part is in the replaced split too: it is still in force
    part = next(p["item_id"] for p in item_split.active(wp_id)[e["scan"]]["parts"] if p["pages"] == [1])
    wp = work.remove_item(wp_id, part, expected_revision=work.get(wp_id)["revision"], actor="tester", reason="look")
    work.restore_item(wp_id, part, expected_revision=wp["revision"], actor="tester")
    assert part in {i["item_id"] for i in item_split.runnable(work.get(wp_id))["items"]}


def test_the_same_plan_again_after_an_undo_brings_its_parts_back(split_env) -> None:
    e = split_env
    _split(e)
    parts = _part_ids(e)
    _undo(e)
    _split(e)  # the split's own intake: not refused
    assert _part_ids(e) == parts
