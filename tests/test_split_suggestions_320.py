"""320 (batch scan split): a PDF added to a batch gets the code's boundary suggestion in the background, kept by its
content; a sure one splits it by itself only when the owner's switch is on; the worker takes these jobs only when no
run is waiting. Invented PDFs."""

import copy
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from jav.ai import page_boundaries
from jav.app import item_split, split_suggestions, work
from jav.core import queue, store
from jav.runtime import worker
from tests.pdfgen import write_mixed_pdf, write_text_pdf


@pytest.fixture
def db(tmp_path: Path, intake_follow_ups):
    with store.use_store(tmp_path / "suggest.sqlite"):
        yield tmp_path


def _jobs() -> list[dict]:
    with store.connect() as c:
        return [dict(r) for r in c.execute("SELECT id, kind, dedup_key, payload, status FROM jobs WHERE kind=? ORDER BY id",
                                           (split_suggestions.JOB_KIND,))]


def _two_invoices(path: Path) -> Path:
    return write_mixed_pdf(path, [("text", ["Page 1 of 1", "INVOICE", "Number: MINTA-001"]),
                                  ("text", ["Page 1 of 1", "INVOICE", "Number: MINTA-002"])])


def _rules(monkeypatch, **changes):
    conf = copy.deepcopy(page_boundaries.rules())
    conf.update(changes)
    monkeypatch.setattr(split_suggestions, "_rules", lambda: conf)
    return conf


def test_a_pdf_added_to_a_batch_is_queued_for_a_suggestion(db) -> None:
    pdf = _two_invoices(db / "scan.pdf")
    text = db / "note.txt"
    text.write_text("a note", encoding="utf-8")
    wp = work.create_from_files([pdf, text], name="Batch")
    item = next(i for i in wp["items"] if i["source_path"].endswith(".pdf"))
    assert [json.loads(j["payload"]) for j in _jobs()] == [{"workpackage_id": wp["id"], "item_id": item["item_id"]}]
    assert split_suggestions.of(item["item_id"])["state"] == "queued"
    split_suggestions.queue_for(wp["id"], [item])  # the same item of the same batch: not again
    assert len(_jobs()) == 1


def test_the_suggestion_is_kept_by_the_file_s_content_and_read_once(db, monkeypatch) -> None:
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    item = wp["items"][0]
    kept = split_suggestions.process(wp["id"], item["item_id"])
    assert kept["state"] == "done" and kept["page_count"] == 2
    assert kept["suggestion"]["parts"] == [[1], [2]] and kept["suggestion"]["sure"] and kept["suggestion"]["several"]
    assert kept["rules_version"] == page_boundaries.rules()["meta"]["version"]
    assert item_split.active(wp["id"]) == {}  # the owner's switch is off: a sure suggestion only signals
    other = work.create_from_files([_two_invoices(db / "again.pdf")], name="Another batch")
    assert other["items"][0]["item_id"] == item["item_id"]
    assert len(_jobs()) == 2 and split_suggestions.of(item["item_id"]) == kept  # queued, still done

    def no_reading(*_a, **_k):
        raise AssertionError("read again")

    monkeypatch.setattr(split_suggestions, "_read", no_reading)
    assert split_suggestions.process(other["id"], item["item_id"]) == kept


def test_a_single_page_and_a_long_pdf_are_not_read_through(db, monkeypatch) -> None:
    one = work.create_from_files([write_text_pdf(db / "one.pdf", ["INVOICE"])], name="One")
    assert split_suggestions.process(one["id"], one["items"][0]["item_id"])["state"] == "single_page"
    _rules(monkeypatch, max_pages_to_read=1)
    two = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Two")
    kept = split_suggestions.process(two["id"], two["items"][0]["item_id"])
    assert kept["state"] == "too_many_pages" and kept["page_count"] == 2 and kept["suggestion"] is None


def test_a_sure_suggestion_splits_by_itself_only_when_switched_on(db, monkeypatch) -> None:
    _rules(monkeypatch, auto_split=True)
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    item = wp["items"][0]
    split_suggestions.process(wp["id"], item["item_id"])
    split = item_split.active(wp["id"])[item["item_id"]]
    assert [p["pages"] for p in split["parts"]] == [[1], [2]]
    assert split["source"] == "suggestion" and split["rules_version"] == page_boundaries.rules()["meta"]["version"]
    assert split["created_by"] == split_suggestions.MACHINE.name
    assert len(_jobs()) == 1  # the parts the split added are not queued for a suggestion of their own
    split_suggestions.process(wp["id"], item["item_id"])  # a repeated job changes nothing
    assert item_split.active(wp["id"])[item["item_id"]]["version"] == 1


def test_an_unsure_suggestion_is_never_applied(db, monkeypatch) -> None:
    _rules(monkeypatch, auto_split=True)
    pdf = write_mixed_pdf(db / "scan.pdf", [("text", ["INVOICE", "Number: MINTA-001"]), ("text", ["more lines"])])
    wp = work.create_from_files([pdf], name="Batch")
    kept = split_suggestions.process(wp["id"], wp["items"][0]["item_id"])
    assert kept["suggestion"]["sure"] is False and item_split.active(wp["id"]) == {}


def test_a_removed_item_s_job_does_nothing(db) -> None:
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    item = wp["items"][0]
    work.remove_item(wp["id"], item["item_id"], expected_revision=wp["revision"], actor="tester", reason="wrong file")
    assert split_suggestions.process(wp["id"], item["item_id"]) is None


def test_a_refused_reading_is_kept_as_failed_and_the_job_completes(db, monkeypatch) -> None:
    from jav.documents.isolated_pdf import PdfReaderLimit

    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    item = wp["items"][0]

    def refused(*_a, **_k):
        raise PdfReaderLimit("the reader stopped", reason="timeout")

    monkeypatch.setattr(split_suggestions, "_read", refused)
    job = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    assert split_suggestions.process_job(job) == "done"
    kept = split_suggestions.of(item["item_id"])
    assert kept["state"] == "failed" and kept["error"].startswith("PdfReaderLimit:")
    again = work.create_from_files([_two_invoices(db / "again.pdf")], name="Again")
    assert split_suggestions.of(again["items"][0]["item_id"])["state"] == "queued"  # a failed one is tried again


def test_a_failing_follow_up_leaves_the_intake_as_it_is(db, monkeypatch, caplog) -> None:
    def broken(wp_id, items):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(work, "_AFTER_ADD", [broken])
    with caplog.at_level(logging.WARNING, logger="jav.app.work"):
        added = work.create_from_files([write_text_pdf(db / "late.pdf", ["LETTER"])], name="Late")
    assert len(added["items"]) == 1
    assert "queue unavailable" in caplog.text


def test_a_suggestion_made_with_other_rules_counts_as_missing(db, monkeypatch) -> None:
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    sha = wp["items"][0]["item_id"]
    split_suggestions.process(wp["id"], sha)
    conf = _rules(monkeypatch)
    conf["meta"] = {**conf["meta"], "version": "9.9.9"}
    assert split_suggestions.of(sha) is None


def test_the_worker_takes_a_suggestion_only_when_no_other_job_is_waiting(db) -> None:
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    first = _jobs()[0]
    other = queue.enqueue(work.JOB_KIND, run_id="run-x", payload={"run_id": "run-x", "item_id": "i"})
    assert other.id > first["id"]  # queued later, still claimed first
    assert worker.claim_next("w1", None).id == other.id
    taken = worker.claim_next("w1", None)
    assert taken.id == first["id"] and taken.kind == split_suggestions.JOB_KIND
    assert worker.handle(taken) == "done"
    assert split_suggestions.of(wp["items"][0]["item_id"])["state"] == "done"


def test_abandon_keeps_the_reason(db) -> None:
    split_suggestions.abandon(SimpleNamespace(payload={"item_id": "a" * 64}), "unexpected: boom")
    assert split_suggestions.of("a" * 64)["error"] == "unexpected: boom"


def test_the_registrations_queue_the_suggestion_after_an_intake_and_a_restore() -> None:
    from tests import conftest

    assert split_suggestions.queue_for in conftest._REGISTERED["after_add"]
    assert split_suggestions.queue_for in conftest._REGISTERED["after_restore"]


def test_a_pdf_whose_reading_failed_is_queued_again_when_added_again_to_the_same_batch(db, monkeypatch) -> None:
    from jav.documents.isolated_pdf import PdfReaderLimit

    pdf = _two_invoices(db / "scan.pdf")
    wp = work.create_from_files([pdf], name="Batch")
    sha = wp["items"][0]["item_id"]

    def refused(*_a, **_k):
        raise PdfReaderLimit("the reader stopped", reason="timeout")

    monkeypatch.setattr(split_suggestions, "_read", refused)
    split_suggestions.process_job(queue.claim("w1", kinds=(split_suggestions.JOB_KIND,)))
    assert split_suggestions.of(sha)["state"] == "failed"
    work.remove_item(wp["id"], sha, expected_revision=work.get(wp["id"])["revision"], actor="t", reason="again")
    work.add_items(wp["id"], [pdf], kind="document", expected_revision=work.get(wp["id"])["revision"])
    assert split_suggestions.of(sha)["state"] == "queued" and len(_jobs()) == 2  # a job of its own, not the old one


def test_a_removed_item_s_job_settles_its_wait_and_a_restore_queues_it_again(db) -> None:
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    sha = wp["items"][0]["item_id"]
    work.remove_item(wp["id"], sha, expected_revision=wp["revision"], actor="t", reason="wrong file")
    job = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    assert split_suggestions.process(job.payload["workpackage_id"], sha) is None
    queue.complete(job.id)
    assert split_suggestions.of(sha) is None  # not waiting for good
    work.restore_item(wp["id"], sha, expected_revision=work.get(wp["id"])["revision"], actor="t")
    assert split_suggestions.of(sha)["state"] == "queued" and len(_jobs()) == 2


def test_a_deleted_batch_s_job_never_takes_another_batch_s_suggestion_away(db) -> None:
    one = work.create_from_files([_two_invoices(db / "one.pdf")], name="One")
    two = work.create_from_files([_two_invoices(db / "two.pdf")], name="Two")
    sha = one["items"][0]["item_id"]
    split_suggestions.process(one["id"], sha)
    assert split_suggestions.process("wp-gone", sha) is None  # the batch was deleted while its job waited
    assert split_suggestions.of(sha)["state"] == "done"
    split_suggestions.abandon(SimpleNamespace(id=7, payload={"item_id": sha}), "unexpected: KeyError")
    assert split_suggestions.of(sha)["state"] == "done"  # a failure in one batch keeps the kept suggestion
    assert two["items"][0]["item_id"] == sha


def test_a_sure_split_that_meets_a_changed_batch_keeps_the_signal(db, monkeypatch, caplog) -> None:
    _rules(monkeypatch, auto_split=True)
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")

    def changed(*_a, **_k):
        raise work.RevisionConflict("the batch changed")

    monkeypatch.setattr(item_split, "split_item", changed)
    with caplog.at_level(logging.WARNING, logger="jav.app.split_suggestions"):
        kept = split_suggestions.process(wp["id"], wp["items"][0]["item_id"])
    assert kept["suggestion"]["sure"] and item_split.active(wp["id"]) == {}
    assert "was not applied" in caplog.text


def test_a_file_that_changes_while_it_is_read_is_kept_as_failed(db, monkeypatch) -> None:
    from jav.documents import page_text

    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    real = page_text.read_pages

    def other(path, *a, **k):
        pages = real(path, *a, **k)
        return SimpleNamespace(**{**vars(pages), "sha256": "0" * 64}) if hasattr(pages, "__dict__") else pages

    monkeypatch.setattr(page_text, "read_pages", other)
    job = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    assert split_suggestions.process_job(job) == "done"
    kept = split_suggestions.of(wp["items"][0]["item_id"])
    assert kept["state"] == "failed" and "RevisionConflict" in kept["error"]


def test_a_split_a_person_undid_is_never_made_again_by_itself(db, monkeypatch) -> None:
    _rules(monkeypatch, auto_split=True)
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    sha = wp["items"][0]["item_id"]
    split_suggestions.process(wp["id"], sha)
    assert sha in item_split.active(wp["id"])
    item_split.undo_split(wp["id"], sha, expected_revision=work.get(wp["id"])["revision"], actor="t", reason="one")
    split_suggestions.process(wp["id"], sha)  # a later job (a restore, the same file added again)
    assert item_split.active(wp["id"]) == {}


_PROBE = """
import json
from jav.app import work
from jav.app import registrations
registrations.load_all()
names = lambda hooks: sorted(f"{h.__module__}.{h.__name__}" for h in hooks)
print(json.dumps({"add": names(work._AFTER_ADD), "restore": names(work._AFTER_RESTORE),
                  "guards": names(work._RESTORE_GUARDS), "deleted": names(work._AFTER_DELETE)}))
"""


def test_a_fresh_process_s_registrations_queue_the_suggestion() -> None:
    import subprocess
    import sys

    from jav.core.config import PROJECT_ROOT

    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True,
                         encoding="utf-8")
    seen = json.loads(out.stdout.strip().splitlines()[-1])
    assert "jav.app.split_suggestions.queue_for" in seen["add"]
    assert "jav.app.split_suggestions.queue_for" in seen["restore"]
    assert seen["guards"] == ["jav.app.item_split._no_stale_part"]  # the split's check of a restored part
    assert seen["deleted"] == ["jav.app.item_split._remove_parts"]  # a deleted batch's parts' folder goes too


def test_a_removed_item_s_job_never_deletes_a_finished_suggestion(db) -> None:
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")
    sha = wp["items"][0]["item_id"]
    job = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    assert split_suggestions.process_job(job) == "done"  # read: no job waits for the content any more
    work.remove_item(wp["id"], sha, expected_revision=work.get(wp["id"])["revision"], actor="t", reason="wrong")
    assert split_suggestions.process(wp["id"], sha) is None  # a late job of the removed item
    assert split_suggestions.of(sha)["state"] == "done"  # what is read stays read


def test_adding_a_pdf_again_while_its_job_is_processed_queues_another(db) -> None:
    pdf = _two_invoices(db / "scan.pdf")
    wp = work.create_from_files([pdf], name="Batch")
    claimed = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    work.add_items(wp["id"], [pdf], kind="document", expected_revision=work.get(wp["id"])["revision"])
    assert len(_jobs()) == 2  # the job being processed may have found the item gone; the next reuses what it read
    assert claimed is not None


@pytest.mark.parametrize("error", [OSError("disk full"), ValueError("a part outside the original"),
                                   KeyError("the item is gone")])
def test_a_sure_split_that_fails_keeps_the_signal(db, monkeypatch, caplog, error) -> None:
    _rules(monkeypatch, auto_split=True)
    wp = work.create_from_files([_two_invoices(db / "scan.pdf")], name="Batch")

    def failing(*_a, **_k):
        raise error

    monkeypatch.setattr(item_split, "split_item", failing)
    with caplog.at_level(logging.WARNING, logger="jav.app.split_suggestions"):
        kept = split_suggestions.process(wp["id"], wp["items"][0]["item_id"])
    assert kept["state"] == "done" and item_split.active(wp["id"]) == {}
    assert "was not applied" in caplog.text


def test_a_removed_item_s_job_keeps_the_wait_while_another_batch_s_job_waits(db) -> None:
    pdf = _two_invoices(db / "scan.pdf")
    one = work.create_from_files([pdf], name="One")
    work.create_from_files([pdf], name="Two")
    sha = one["items"][0]["item_id"]
    assert len(_jobs()) == 2 and split_suggestions.of(sha)["state"] == "queued"
    work.remove_item(one["id"], sha, expected_revision=work.get(one["id"])["revision"], actor="t", reason="wrong")
    job = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    assert job.payload["workpackage_id"] == one["id"]
    assert split_suggestions.process_job(job) == "done"
    assert split_suggestions.of(sha)["state"] == "queued"  # the other batch's job still reads it


def test_a_broken_pdf_is_kept_as_failed_by_name(db, caplog) -> None:
    broken = db / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nthis is not a PDF body\n%%EOF\n")
    wp = work.create_from_files([broken], name="Batch")
    job = queue.claim("w1", kinds=(split_suggestions.JOB_KIND,))
    with caplog.at_level(logging.WARNING, logger="jav.app.split_suggestions"):
        assert split_suggestions.process_job(job) == "done"
    kept = split_suggestions.of(wp["items"][0]["item_id"])
    assert kept["state"] == "failed" and kept["error"].startswith("PdfReaderError")
    assert "no boundary suggestion" in caplog.text
