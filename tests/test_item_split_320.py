"""320 (batch scan split): a batch's PDF item is split into parts that become items of the batch; the original stays,
marked, out of the runs; the split can be made again or undone. Invented PDFs only."""

import json
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from jav.app import item_split, work, work_runs
from jav.core import store
from tests.pdfgen import write_mixed_pdf


@pytest.fixture
def batch(tmp_path: Path):
    with store.use_store(tmp_path / "split.sqlite"):
        pdf = write_mixed_pdf(tmp_path / "scan.pdf", [
            ("text", ["Page 1 of 2", "INVOICE", "Number: MINTA-001"]),
            ("text", ["Page 2 of 2", "items"]),
            ("text", ["."]),
            ("scan", ["INVOICE", "Number: MINTA-002"]),
        ])
        wp = work.create_from_files([pdf], name="Batch scan")
        yield wp, wp["items"][0]


def _pages(item: dict) -> int:
    doc = pdfium.PdfDocument(str(work.source_file(item)))
    try:
        return len(doc)
    finally:
        doc.close()


def _events(wp_id: str) -> list[str]:
    return [e["action"] for e in work.workpackage_events(wp_id)]


def test_a_split_adds_the_parts_and_keeps_the_original_out_of_the_runs(batch) -> None:
    wp, original = batch
    after = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [4]], left_out={3: "blank page"},
                                  expected_revision=wp["revision"], actor="tester")
    assert after["revision"] == wp["revision"] + 1  # one revision step
    by_id = {i["item_id"]: i for i in after["items"]}
    assert original["item_id"] in by_id  # the original stays, visible
    split = item_split.active(wp["id"])[original["item_id"]]
    assert [p["pages"] for p in split["parts"]] == [[1, 2], [4]]
    assert split["left_out"] == {3: "blank page"} and split["source"] == "person" and split["version"] == 1
    parts = [by_id[p["item_id"]] for p in split["parts"]]
    assert [_pages(p) for p in parts] == [2, 1]
    assert [Path(p["source_path"]).name for p in parts] == ["scan (1-2).pdf", "scan (4).pdf"]
    assert item_split._part_name("C:/in/long.pdf", [9, 10], 12) == "long (09-10).pdf"  # sorts in page order
    assert all("parent_item_id" not in p for p in parts)  # not an email's attachment
    assert item_split.parts_of(wp["id"])[parts[1]["item_id"]] == {"original": original["item_id"], "pages": [4]}
    runnable = {i["item_id"] for i in item_split.runnable(work.get(wp["id"]))["items"]}
    assert runnable == {p["item_id"] for p in parts}
    assert set(work_runs.pending_items(wp["id"], "shadow")) == runnable
    assert _events(wp["id"])[-1] == "item_split"
    with store.connect() as c:
        row = c.execute("SELECT action, value, actor FROM decision_journal WHERE kind=? AND key=?",
                        (item_split.DECISION_KIND, f"{wp['id']}#{original['item_id']}")).fetchone()
    assert row["action"] == "split" and row["actor"] == "tester"
    assert json.loads(row["value"]) == {"parts": [[1, 2], [4]], "left_out": {"3": "blank page"}, "source": "person"}


def test_the_same_split_again_changes_nothing(batch) -> None:
    wp, original = batch
    once = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [4]], left_out={3: "blank page"},
                                 expected_revision=wp["revision"], actor="tester")
    again = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [4]], left_out={3: "blank page"},
                                  expected_revision=once["revision"], actor="tester")
    assert again["revision"] == once["revision"]
    assert item_split.active(wp["id"])[original["item_id"]]["version"] == 1


def test_a_split_made_again_removes_the_parts_no_longer_in_use(batch) -> None:
    wp, original = batch
    first = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [4]], left_out={3: "blank page"},
                                  expected_revision=wp["revision"], actor="tester")
    old = {p["item_id"]: p["pages"] for p in item_split.active(wp["id"])[original["item_id"]]["parts"]}
    second = item_split.split_item(wp["id"], original["item_id"], parts=[[1], [2], [3, 4]],
                                   expected_revision=first["revision"], actor="tester")
    split = item_split.active(wp["id"])[original["item_id"]]
    assert split["version"] == 2 and split["left_out"] == {}
    in_use = {i["item_id"] for i in second["items"]}
    gone = [i for i, pages in old.items() if pages == [1, 2]]
    assert gone and gone[0] not in in_use
    removed = {r["item_id"]: r for r in work.removed_items(wp["id"])}
    assert removed[gone[0]]["removed_reason"] == item_split.AGAIN_REASON
    assert {p["item_id"] for p in split["parts"]} <= in_use
    with store.connect() as c:
        states = [r["state"] for r in c.execute("SELECT state FROM item_splits ORDER BY version")]
    assert states == ["replaced", "active"]


def test_undoing_a_split_removes_its_parts_and_brings_the_original_back_into_the_runs(batch) -> None:
    wp, original = batch
    split = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]],
                                  expected_revision=wp["revision"], actor="tester")
    with pytest.raises(ValueError, match="reason"):
        item_split.undo_split(wp["id"], original["item_id"], expected_revision=split["revision"], actor="t", reason=" ")
    undone = item_split.undo_split(wp["id"], original["item_id"], expected_revision=split["revision"], actor="tester",
                                   reason="one document after all")
    assert undone["revision"] == split["revision"] + 1
    assert [i["item_id"] for i in undone["items"]] == [original["item_id"]]
    assert item_split.active(wp["id"]) == {}
    assert work_runs.pending_items(wp["id"], "shadow") == [original["item_id"]]
    assert {r["removed_reason"] for r in work.removed_items(wp["id"])} == {"one document after all"}
    assert _events(wp["id"])[-1] == "item_split_undo"
    with pytest.raises(ValueError, match="not split"):
        item_split.undo_split(wp["id"], original["item_id"], expected_revision=undone["revision"], actor="t", reason="x")
    # split again after the undo: the same pages give the same parts, restored
    again = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]],
                                  expected_revision=undone["revision"], actor="tester")
    assert len(again["items"]) == 3 and item_split.active(wp["id"])[original["item_id"]]["version"] == 2


@pytest.mark.parametrize("parts, left_out, message", [
    ([[1, 2], [4]], {}, r"missing: \[3\]"),
    ([[1, 2], [2, 3, 4]], {}, "page order"),
    ([[1, 3], [2, 4]], {}, "follow one another"),
    ([[3, 4], [1, 2]], {}, "page order"),
    ([[1, 2, 3, 4]], {}, "nothing to split"),
    ([[1, 2], [4]], {3: " "}, "reason"),
    ([[1, 2], [3, 4, 5]], {}, r"outside: \[5\]"),
    ([], {}, "at least one part"),
    ([[1, 2], [3]], {3: "x", 4: "blank"}, r"twice: \[3\]"),
])
def test_a_plan_that_does_not_account_for_every_page_once_is_refused(batch, parts, left_out, message) -> None:
    wp, original = batch
    with pytest.raises(ValueError, match=message):
        item_split.split_item(wp["id"], original["item_id"], parts=parts, left_out=left_out,
                              expected_revision=wp["revision"], actor="tester")
    assert len(work.get(wp["id"])["items"]) == 1 and item_split.active(wp["id"]) == {}


def test_a_stale_page_and_a_part_are_refused_without_a_change(batch) -> None:
    wp, original = batch
    with pytest.raises(work.RevisionConflict):
        item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]],
                              expected_revision=wp["revision"] - 1, actor="tester")
    assert len(work.get(wp["id"])["items"]) == 1 and item_split.active(wp["id"]) == {}
    after = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]],
                                  expected_revision=wp["revision"], actor="tester")
    part = item_split.active(wp["id"])[original["item_id"]]["parts"][0]["item_id"]
    with pytest.raises(ValueError, match="part of a split"):
        item_split.split_item(wp["id"], part, parts=[[1], [2]], expected_revision=after["revision"], actor="tester")
    with pytest.raises(KeyError):
        item_split.split_item(wp["id"], "0" * 64, parts=[[1]], expected_revision=after["revision"], actor="tester")
    assert item_split.page_count(wp["id"], original["item_id"]) == 4


def _processed(wp_id: str, item_id: str, run_id: str = "run-before") -> None:
    """A finished trial run of the package that left a result for the item (as before its split)."""
    from jav.core import store as st

    at = "2026-12-06T09:00:00+00:00"
    flow = work_runs.flow_run_id(run_id, item_id)
    with st.connect() as c:
        c.execute("INSERT INTO runs(run_id, workpackage_id, dedup_key, mode, assignment_revision, recipe_id, recipe_version,"
                  " recipe_hash, recipe, params, input, input_hash, status, approval, actor, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, wp_id, run_id, "shadow", 1, "processing", 1, "h", "{}", "{}",
                   json.dumps({"items": [{"item_id": item_id, "kind": "document"}]}), "h", "done", None, "tester", at))
        c.execute("INSERT INTO run_items(run_id, item_id, status, final_status, flow_run_id, updated_at) VALUES (?,?,?,?,?,?)",
                  (run_id, item_id, "done", "done", flow, at))
    st.insert_datapoints(run_id=flow, doc_id=item_id, doc_type="invoice_hu", arm="S",
                         datapoints={"invoice_number": "MINTA-001"}, field_conf={}, validation=[], route="auto",
                         review_reasons=[], final_status="done")


def test_a_result_made_before_the_split_no_longer_counts_and_counts_again_after_an_undo(batch) -> None:
    from jav.app import package_result
    from jav.domains.finance import reconcile_package

    wp, original = batch
    _processed(wp["id"], original["item_id"])

    def counted() -> set[str]:
        with store.connect() as c:
            return set(package_result.counted_documents(c))

    def run() -> dict:
        return {"workpackage_id": wp["id"], "approval": None, "input": {"items": [{"item_id": original["item_id"]}]}}

    assert original["item_id"] in counted() and work_runs.excluded_items(run()) == []
    marks = [reconcile_package.inputs_mark(keep_seconds=10**9)]
    split = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]],
                                  expected_revision=wp["revision"], actor="tester")
    marked = next(i for i in split["items"] if i["item_id"] == original["item_id"])
    assert marked["split_revision"] == split["revision"]
    assert original["item_id"] not in counted()  # the parts stand for it now
    assert work_runs.excluded_items(run()) == [original["item_id"]]  # an unapproved run does not release it
    marks.append(reconcile_package.inputs_mark(keep_seconds=10**9))
    undone = item_split.undo_split(wp["id"], original["item_id"], expected_revision=split["revision"], actor="tester",
                                   reason="one document after all")
    assert "split_revision" not in undone["items"][0]
    assert original["item_id"] in counted() and work_runs.excluded_items(run()) == []
    marks.append(reconcile_package.inputs_mark(keep_seconds=10**9))
    assert len(set(marks)) == 3


def test_an_unknown_source_an_undo_racing_a_new_split_and_a_too_large_pdf_are_refused(batch, monkeypatch) -> None:
    wp, original = batch
    with pytest.raises(ValueError, match="unknown source"):
        item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                              actor="tester", source="x")
    split = item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]],
                                  expected_revision=wp["revision"], actor="tester")
    stale = {original["item_id"]: {**item_split.active(wp["id"])[original["item_id"]], "version": 99}}
    monkeypatch.setattr(item_split, "active", lambda _wp: stale)  # another person split it again meanwhile
    with pytest.raises(work.RevisionConflict, match="changed while it was being undone"):
        item_split.undo_split(wp["id"], original["item_id"], expected_revision=split["revision"], actor="t", reason="x")
    monkeypatch.undo()
    assert item_split.active(wp["id"])[original["item_id"]]["version"] == 1  # nothing changed
    monkeypatch.setattr(work, "max_source_bytes", lambda: 10)
    with pytest.raises(ValueError, match="larger than the input limit"):
        item_split.view(wp["id"], original["item_id"])


def test_a_deleted_batch_takes_its_split_records_and_parts_folder_with_it(batch) -> None:
    wp, original = batch
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                          actor="tester")
    folder = store.current_path().parent / "split-parts" / wp["id"]
    assert any(folder.rglob("*.pdf"))
    work.delete_workpackage(wp["id"], actor="tester")
    assert not folder.exists()
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM item_splits WHERE workpackage_id=?", (wp["id"],)).fetchone()[0] == 0


def test_a_guard_registered_twice_is_asked_once(monkeypatch) -> None:
    monkeypatch.setattr(work, "_RESTORE_GUARDS", [])
    monkeypatch.setattr(work, "_AFTER_DELETE", [])
    for _ in range(2):
        work.register_restore_guard(item_split._no_stale_part)
        work.after_delete(item_split._remove_parts)
    assert work._RESTORE_GUARDS == [item_split._no_stale_part]
    assert work._AFTER_DELETE == [item_split._remove_parts]


def test_a_deleted_batch_leaves_another_batch_s_split_alone(batch, tmp_path, caplog) -> None:
    import logging

    wp, original = batch
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                          actor="tester")
    wp = work.get(wp["id"])
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3], [4]], expected_revision=wp["revision"],
                          actor="tester")  # a replaced record too
    other = work.create_from_files([write_mixed_pdf(tmp_path / "other.pdf", [("text", ["Page 1 of 1", "INVOICE"]),
                                                                              ("text", ["Page 1 of 1", "LETTER"])])],
                                   name="Other")
    item_split.split_item(other["id"], other["items"][0]["item_id"], parts=[[1], [2]],
                          expected_revision=other["revision"], actor="tester")
    plain = work.create_from_files([write_mixed_pdf(tmp_path / "plain.pdf", [("text", ["one page"])])], name="Plain")
    with caplog.at_level(logging.WARNING, logger="jav.app.work"):
        work.delete_workpackage(wp["id"], actor="tester")
        work.delete_workpackage(plain["id"], actor="tester")  # never split: nothing to remove, nothing to warn
    assert "failed" not in caplog.text
    root = store.current_path().parent / "split-parts"
    assert not (root / wp["id"]).exists() and any((root / other["id"]).rglob("*.pdf"))
    with store.connect() as c:
        counts = dict(c.execute("SELECT workpackage_id, COUNT(*) FROM item_splits GROUP BY workpackage_id").fetchall())
    assert counts == {other["id"]: 1}


def test_a_failing_clean_up_leaves_the_deletion_done(batch, monkeypatch, caplog) -> None:
    import logging

    wp, original = batch
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                          actor="tester")
    seen: list[tuple[str, list]] = []

    def failing(wp_id, items):
        seen.append((wp_id, items))
        raise OSError("a part's file is held open")

    monkeypatch.setattr(work, "_AFTER_DELETE", [failing])
    with caplog.at_level(logging.WARNING, logger="jav.app.work"):
        work.delete_workpackage(wp["id"], actor="tester")
    assert "failed" in caplog.text and "held open" in caplog.text
    with pytest.raises(KeyError):
        work.get(wp["id"])
    [(wp_id, items)] = seen
    assert wp_id == wp["id"] and {i["kind"] for i in items} == {"document"} and len(items) == 3  # the original, 2 parts
    assert all(set(i) == {"item_id", "kind", "source_path"} for i in items)


def test_the_clean_up_runs_when_releasing_the_copies_fails(batch, monkeypatch) -> None:
    from jav.documents import source_instances

    wp, original = batch
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                          actor="tester")

    def locked(_instances):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(source_instances, "release", locked)
    with pytest.raises(RuntimeError):
        work.delete_workpackage(wp["id"], actor="tester")
    assert not (store.current_path().parent / "split-parts" / wp["id"]).exists()


def test_a_refused_deletion_keeps_the_batch_s_parts_and_records(batch) -> None:
    import json as _json

    wp, original = batch
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                          actor="tester")
    with store.connect() as c:  # a run of the batch: it can only be hidden
        c.execute("INSERT INTO runs(run_id, workpackage_id, dedup_key, mode, assignment_revision, recipe_id, recipe_version,"
                  " recipe_hash, recipe, params, input, input_hash, status, approval, actor, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("run-x", wp["id"], "run-x", "shadow", 1, "processing", 1, "h", "{}", "{}", _json.dumps({"items": []}),
                   "h", "done", None, "tester", "2026-12-06T09:00:00+00:00"))
    with pytest.raises(work.NotReady):
        work.delete_workpackage(wp["id"], actor="tester")
    folder = store.current_path().parent / "split-parts" / wp["id"]
    assert any(folder.rglob("*.pdf"))  # the parts are its items' originals
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM item_splits WHERE workpackage_id=?", (wp["id"],)).fetchone()[0] == 1


def test_the_clean_up_never_leaves_the_parts_root(batch) -> None:
    wp, original = batch
    item_split.split_item(wp["id"], original["item_id"], parts=[[1, 2], [3, 4]], expected_revision=wp["revision"],
                          actor="tester")
    root = store.current_path().parent / "split-parts"
    for odd in ("", ".", ".."):
        item_split._remove_parts(odd, [])
    assert any((root / wp["id"]).rglob("*.pdf")) and store.current_path().is_file()
