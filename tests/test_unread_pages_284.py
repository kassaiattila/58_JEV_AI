"""284 (W4): a text PDF's scanned pages still unread are named where the document is used, not only in the log.

The every-page reading (`page_text.read_pages`) gives a rule proposal and a condition import a document's pages. When
a page stays unread (a text document's scanned page: no local engine, a recognition that failed, a page over the pixel
limit; of a document without a text layer, a page that gave no text after its recognition, and every page without text
of its own when the recognition failed), the page has no text, or only a stamp's; before 284 a rule proposal run ended
"done" with that page empty and the import saw no problem, the cause only in the log. Now the reading names the pages still unread and
why the recognition did not run, a run keeps and shows them (a run that recorded nothing shows None), and the import
names them as a problem. Synthetic documents; no AI call.
"""

from __future__ import annotations

import pytest

from jav.app import condition_import, product_sets, rule_proposal_runs
from jav.core import queue, store
from jav.documents import ocr, page_text
from tests.pdfgen import write_mixed_pdf
from tests.test_scanned_pages_282 import (  # noqa: F401 - fixtures
    _TSV_HEAD, BIG, COVER, SCANNED, _mixed, flow_store, local_engine)

SET = product_sets.load()


# --- the every-page reading ---------------------------------------------------------------------------------------

def test_a_scanned_page_without_a_local_engine_is_named_unread_with_the_cause(tmp_path, monkeypatch, flow_store):  # noqa: F811
    monkeypatch.setattr(ocr, "native_exe", lambda: None)  # no local engine, and no Azure: nothing is read
    ocr.engine.cache_clear()
    pages = page_text.read_pages(_mixed(tmp_path))
    assert pages.source == "pdf" and pages.pages.get(2, "") == ""
    assert pages.unread == frozenset({2}) and pages.unread_reason == "NoOcrEngine"


def test_a_recognised_scanned_page_is_not_unread(tmp_path, local_engine, flow_store):  # noqa: F811
    local_engine.lines = SCANNED
    pages = page_text.read_pages(_mixed(tmp_path))
    assert pages.ocr_pages == frozenset({2}) and pages.unread == frozenset() and pages.unread_reason is None


def test_a_scanned_page_over_the_pixel_limit_is_unread_without_a_failure(tmp_path, local_engine, flow_store):  # noqa: F811
    """The every-page reading has no page cap, but a page over the pixel limit is not recognised; the others are."""
    local_engine.lines = SCANNED
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED, BIG)])
    pages = page_text.read_pages(three)
    assert pages.ocr_pages == frozenset({2}) and pages.unread == frozenset({3}) and pages.unread_reason is None


def test_a_scanned_page_a_marking_keeps_out_is_not_unread(tmp_path, local_engine, flow_store):  # noqa: F811
    """A left-out page is named by its marking (`skipped`), not as unread, even when it is a scan still without text:
    the stand-in's few words give the page no text of its own, but they carry the marking."""
    local_engine.lines = None  # the stand-in reads "PAGE2 seen": no usable text
    pages = page_text.read_pages(_mixed(tmp_path), skip_markers=["PAGE2"])
    assert pages.skipped == {2: "PAGE2"} and pages.unread == frozenset() and pages.unread_reason is None
    assert page_text.read_pages(_mixed(tmp_path)).unread == frozenset({2})  # unmarked, the same page is unread


def test_a_whole_scan_whose_recognition_failed_names_every_page_unread(tmp_path, monkeypatch, flow_store):  # noqa: F811
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    scan = write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED), ("scan", SCANNED)])
    pages = page_text.read_pages(scan)
    assert pages.source is None and pages.unread == frozenset({1, 2}) and pages.unread_reason == "NoOcrEngine"


def test_a_page_without_text_or_pictures_is_unread_when_nothing_was_recognised(tmp_path, monkeypatch,
                                                                               flow_store):  # noqa: F811
    """Its pictures' share aside: a page of text drawn as lines, or a small picture on a large page, is no scan by its
    pictures, but with the recognition failed nothing read it either."""
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    blank_and_scan = write_mixed_pdf(tmp_path / "two.pdf", [("text", []), ("scan", SCANNED)])
    pages = page_text.read_pages(blank_and_scan)
    assert pages.unread == frozenset({1, 2}) and pages.unread_reason == "NoOcrEngine"


def test_stamped_scans_nothing_recognised_are_unread_though_their_stamp_gave_text(tmp_path, monkeypatch,
                                                                                 flow_store):  # noqa: F811
    """A document of stamped scans (a signature's few words over each) has no text layer of its own; with the
    recognition failed, each scan stays unread though its stamp gave a few words."""
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    stamped = write_mixed_pdf(tmp_path / "stamped.pdf", [("stamped", ["Signed", *SCANNED]), ("stamped", ["Signed", *SCANNED])])
    pages = page_text.read_pages(stamped)
    assert all(text.strip() for text in pages.pages.values())
    assert pages.unread == frozenset({1, 2}) and pages.unread_reason == "NoOcrEngine"


def test_short_pages_nothing_recognised_are_unread_with_the_cause(tmp_path, monkeypatch, flow_store):  # noqa: F811
    """A document without a text layer, its pages a few words each and no picture (text drawn as lines, a broken font
    map): with the recognition failed, its few words come from the layer the whole document's test turned down."""
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    pages = page_text.read_pages(write_mixed_pdf(tmp_path / "short.pdf", [("text", ["Terms"]), ("text", ["1. Subject"])]))
    assert pages.pages == {1: "Terms", 2: "1. Subject"} and pages.source is None
    assert pages.unread == frozenset({1, 2}) and pages.unread_reason == "NoOcrEngine"


def test_a_page_with_text_of_its_own_in_a_document_nothing_recognised_is_read(tmp_path, monkeypatch,
                                                                              flow_store):  # noqa: F811
    """The whole document fails the text layer's test (another page's symbols pull its share of letters down), but a
    page that passes it on its own was read: only the other page is unread."""
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    symbols = ["* " * 26] * 14
    pages = page_text.read_pages(write_mixed_pdf(tmp_path / "mixed.pdf", [("text", COVER), ("text", symbols)]))
    assert pages.source is None and pages.unread == frozenset({2}) and pages.unread_reason == "NoOcrEngine"


def test_a_marked_page_of_a_document_nothing_recognised_is_not_unread(tmp_path, monkeypatch, flow_store):  # noqa: F811
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    stamped = write_mixed_pdf(tmp_path / "stamped.pdf", [("stamped", ["Internal", *SCANNED]), ("stamped", ["Signed", *SCANNED])])
    pages = page_text.read_pages(stamped, skip_markers=["Internal"])
    assert pages.skipped == {1: "Internal"} and pages.unread == frozenset({2}) and pages.unread_reason == "NoOcrEngine"


def test_the_command_line_names_a_runs_unread_pages(capsys) -> None:
    from jav.cli import maintenance_cli

    assert maintenance_cli._unread_note({"pages": [3, 4], "reason": "NoOcrEngine"}) == "; pages not read: 3, 4 (NoOcrEngine)"
    assert maintenance_cli._unread_note({"pages": [3], "reason": None}) == "; pages not read: 3"
    assert maintenance_cli._unread_note({"pages": [], "reason": None}) == maintenance_cli._unread_note(None) == ""
    run = {"run_id": "r1", "state": "done", "document_ref": "inv_general_conditions@1", "file": "terms.pdf",
           "proposer": "stand_in:golden_products", "skipped": {}, "error": None,
           "unread": {"pages": [3], "reason": "NoOcrEngine"}}
    maintenance_cli._print_run(run)
    assert capsys.readouterr().out.splitlines()[0] == (
        "run r1 (done): inv_general_conditions@1 from terms.pdf, stand_in:golden_products; pages not read: 3 (NoOcrEngine)")
    maintenance_cli._print_run({**run, "unread": None})  # a run that recorded nothing says nothing of it
    assert "not read" not in capsys.readouterr().out


def test_a_failed_recognitions_cause_is_not_named_when_a_marking_keeps_its_page_out(tmp_path, monkeypatch,
                                                                                  flow_store):  # noqa: F811
    """A stamped scan (a signature's few words over it) is a page without text of its own; nothing recognised it, but
    its marking keeps it out, so no page is unread and no cause is named."""
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    stamped = write_mixed_pdf(tmp_path / "stamped.pdf", [("text", COVER), ("stamped", ["Internal", *SCANNED])])
    assert page_text.read_pages(stamped).unread_reason == "NoOcrEngine"  # unmarked: unread, with the cause
    pages = page_text.read_pages(stamped, skip_markers=["Internal"])
    assert pages.skipped == {2: "Internal"} and pages.unread == frozenset() and pages.unread_reason is None


def test_a_recognised_whole_scans_page_that_gave_no_text_is_unread(tmp_path, monkeypatch,
                                                                   local_engine, flow_store):  # noqa: F811
    """The recognition ran, but the page gave no text at all (a page that gave a few words was read, see below)."""
    monkeypatch.setenv(ocr.ENGINE_ENV, "native")
    local_engine.lines = SCANNED
    stand_in = ocr._run_tesseract
    monkeypatch.setattr(ocr, "_run_tesseract", lambda png, base, **kwargs: _TSV_HEAD if png.stem.endswith("-2")
                        else stand_in(png, base, **kwargs))
    pages = page_text.read_pages(write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED), ("scan", SCANNED)]))
    assert pages.source == "ocr" and pages.unread == frozenset({2}) and pages.unread_reason is None


def test_a_recognised_whole_scans_short_pages_were_read(tmp_path, monkeypatch, local_engine, flow_store):  # noqa: F811
    """A page that gave a few words is read, however short: no page of it is named unread."""
    monkeypatch.setenv(ocr.ENGINE_ENV, "native")
    local_engine.lines = None  # the stand-in reads "PAGE1 seen", "PAGE2 seen"
    pages = page_text.read_pages(write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED), ("scan", SCANNED)]))
    assert pages.pages == {1: "PAGE1 seen", 2: "PAGE2 seen"} and pages.unread == frozenset()


def test_a_recognised_whole_scan_has_no_unread_page(tmp_path, monkeypatch, local_engine, flow_store):  # noqa: F811
    monkeypatch.setenv(ocr.ENGINE_ENV, "native")  # a whole scan is read by the configured engine: here the stand-in
    local_engine.lines = SCANNED
    pages = page_text.read_pages(write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED), ("scan", SCANNED)]))
    assert pages.source == "ocr" and pages.unread == frozenset() and pages.unread_reason is None


# --- a rule proposal run and a condition import -------------------------------------------------------------------

@pytest.fixture()
def env(tmp_path):
    written = product_sets.write_documents(SET, tmp_path / "documents")
    with store.use_store(tmp_path / "runs.sqlite"):
        product_sets.install(SET, maker="Minta Anna")
        yield written


def _with_unread(monkeypatch, module, unread: frozenset[int], reason: str | None) -> None:
    """The file's real pages, with these pages named unread (as a failed recognition leaves them)."""
    read = page_text.read_pages

    def reading(path, *args, **kwargs):
        pages = read(path, *args, **kwargs)
        return page_text.DocumentPages({n: t for n, t in pages.pages.items() if n not in unread}, pages.page_count,
                                       pages.source, pages.ocr_pages, pages.skipped, pages.sha256, unread, reason)

    monkeypatch.setattr(module.page_text, "read_pages", reading)


def test_a_run_keeps_and_shows_the_pages_it_could_not_read(env, monkeypatch) -> None:
    _with_unread(monkeypatch, rule_proposal_runs, frozenset({3}), "NoOcrEngine")
    started = rule_proposal_runs.start("inv_general_conditions@1", env["inv_general_conditions"], catalogue="property",
                                       actor="Minta Anna", proposer="stand_in:golden_products")
    rule_proposal_runs.process_job(queue.claim("test", kinds=(rule_proposal_runs.JOB_KIND,)))
    run = rule_proposal_runs.run(started["run_id"])
    assert run["state"] == "done" and run["unread"] == {"pages": [3], "reason": "NoOcrEngine"}
    assert rule_proposal_runs.runs()[0]["unread"] == {"pages": [3], "reason": "NoOcrEngine"}


def test_a_run_that_read_every_page_shows_none_unread_and_one_not_done_shows_nothing_recorded(env) -> None:
    """A run not done yet (and a failed one, or one from before 284) recorded nothing: None, which is no "none unread"."""
    started = rule_proposal_runs.start("inv_general_conditions@1", env["inv_general_conditions"], catalogue="property",
                                       actor="Minta Anna", proposer="stand_in:golden_products")
    assert rule_proposal_runs.run(started["run_id"])["unread"] is None
    assert rule_proposal_runs.runs()[0]["unread"] is None
    rule_proposal_runs.process_job(queue.claim("test", kinds=(rule_proposal_runs.JOB_KIND,)))
    assert rule_proposal_runs.run(started["run_id"])["unread"] == {"pages": [], "reason": None}


def test_the_import_names_the_pages_it_could_not_read(tmp_path, monkeypatch) -> None:
    path = product_sets.write_documents(SET, tmp_path)["inv_general_conditions"]
    entry = SET.documents["inv_general_conditions"].content
    _with_unread(monkeypatch, condition_import, frozenset({4}), "OcrUnavailableError")
    got = condition_import.read(path, kind=entry.kind, title=entry.title, valid_from=entry.valid_from)
    assert "page 4 is a scan that could not be read (OcrUnavailableError): its clauses are missing" in got.problems
    _with_unread(monkeypatch, condition_import, frozenset({3, 4}), None)  # past the page cap: no failure to name
    got = condition_import.read(path, kind=entry.kind, title=entry.title, valid_from=entry.valid_from)
    assert "pages 3, 4 are scans that could not be read: their clauses are missing" in got.problems
