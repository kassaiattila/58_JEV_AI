"""284 (W2): a text PDF's scanned pages that detection read with Azure are taken over by the
native reader, not recognised again by its local OCR.

Detection escalates a text document's weak scanned pages to Azure, those pages only, and keeps the original
recognition. It now names that recognition beside the scanned pages, the worker hands both to the general (native)
extraction, and the native reader maps the recognition's words onto the named pages through the existing take-over
path: the text pages keep their text layer, a named page the recognition does not cover stays unread with its reason,
and no local recognition is mixed in. Synthetic documents and a fake Azure service; no network, no paid call.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from jav.core import store
from jav.documents import ocr
from tests.pdfgen import write_mixed_pdf
from tests.test_azure_native_124 import azure_page, azure_recognition, no_local_ocr  # noqa: F401 - a fixture
from tests.test_scanned_pages_282 import (COVER, SCANNED, _budget, _detect_load, _mixed, flow_store,  # noqa: F401
                                          local_engine, paid_pages, reader_ocr)

A4_INCHES = (595.28 / 72, 841.89 / 72)  # the synthetic PDFs' page size, as Azure states it


def _page(number: int, *texts: str, confidence: float = 0.99) -> dict:
    """An Azure answer's page of an A4 document: one line of `texts`, each word 0.8 inches wide."""
    return azure_page(number, *[(text, 0.5 + 1.0 * i, 1.0, confidence) for i, text in enumerate(texts)],
                      width=A4_INCHES[0], height=A4_INCHES[1])


@pytest.fixture()
def reading_store(tmp_path, no_local_ocr):  # noqa: F811 - the fixture of the take-over tests
    with store.use_store(tmp_path / "native.sqlite"):
        yield


def _prepare(path: Path, **kwargs):
    from jav.documents import native_results

    ref = native_results.prepare_reading(path, original_name=path.name,
                                         expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), **kwargs)
    return ref, native_results.load_reading(ref.reading_id).bundle.results[0]


def _texts(result, page: int) -> list[str]:
    return [e.text for e in result.elements if getattr(e.locator, "page", None) == page and e.text]


def _unread(result) -> dict[int, str]:
    """The pages still unread (their `needs_ocr` issue's message), by page number."""
    pages = {e.element_id: e.locator.page for e in result.elements if getattr(e.locator, "page", None)}
    return {pages[i.element_id]: i.message for i in result.issues if i.code == "needs_ocr"}


def _letterhead(tmp_path: Path) -> Path:
    """A text page, a scan, and a text page with a logo (a visual page, but no scan)."""
    return write_mixed_pdf(tmp_path / "letterhead.pdf", [("text", COVER), ("scan", SCANNED), ("logo", COVER)])


# --- the native reader --------------------------------------------------------------------------------------------

def test_the_named_scanned_page_is_taken_over_from_the_azure_recognition(tmp_path, reading_store):
    letterhead = _letterhead(tmp_path)
    digest = ocr.save_recognition(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))
    ref, result = _prepare(letterhead, ocr_pages=[2], recognition=digest)
    assert _texts(result, 2) == ["DELIVERY NOTE Azure"]
    assert any("Synthetic Supplier" in text for text in _texts(result, 1))  # the text layer stays
    # the logo page is no scan: unread as without a recognition, not "not taken over"
    assert _unread(result) == {3: "PDF visual content requires recognition; native words remain separate"}
    external = result.attempt.external_recognition
    assert (external.provider, external.response_sha256) == ("azure_di", digest)
    assert ref.reading.results[0].recognition.pages == (2,)
    assert "protection_unavailable" not in {i.code for i in result.issues}  # no local recognition ran


def test_a_page_recognition_has_its_own_identity(tmp_path, reading_store):
    letterhead = _letterhead(tmp_path)
    digest = ocr.save_recognition(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))
    named, _ = _prepare(letterhead, ocr_pages=[2], recognition=digest)
    whole, result = _prepare(letterhead, recognition=digest)  # a scan's take-over: every visual page
    assert named.reading_id != whole.reading_id
    assert _unread(result)[3].startswith("Azure recognition was not taken over for page 3")


def test_a_text_pdf_whose_every_scanned_page_is_taken_over_is_read_completely(tmp_path, reading_store):
    """Read by the local OCR, such a reading stays partial (no filesystem or network isolation); taken over from the
    kept recognition it is complete, without a reading to-do."""
    mixed = write_mixed_pdf(tmp_path / "mixed.pdf", [("text", COVER), ("scan", SCANNED)])
    digest = ocr.save_recognition(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))
    ref, result = _prepare(mixed, ocr_pages=[2], recognition=digest)
    assert _texts(result, 2) == ["DELIVERY NOTE Azure"]
    assert ref.reading.status == "complete" and result.issues == ()


def test_a_named_page_the_recognition_does_not_cover_stays_unread_with_the_reason(tmp_path, reading_store):
    two = write_mixed_pdf(tmp_path / "two.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    digest = ocr.save_recognition(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))
    _, result = _prepare(two, ocr_pages=[2, 3], recognition=digest)
    assert _texts(result, 2) == ["DELIVERY NOTE Azure"] and _texts(result, 3) == []
    assert _unread(result) == {3: "Azure recognition was not taken over for page 3: the recognition does not cover this page"}


MISSING_PAGE = "PDF page 9 was named for recognition, but the PDF has 3 pages"


def test_a_named_page_the_pdf_does_not_have_is_an_issue_with_a_recognition_too(tmp_path, reading_store, monkeypatch):
    """The take-over rasterises no page (the reader is asked for none), so the issue is named once, by the take-over."""
    from jav.documents.readers import pipeline

    asked = []
    run = pipeline.run

    def watched(*args, **kwargs):
        asked.append(kwargs.get("recognise_pages"))
        return run(*args, **kwargs)

    monkeypatch.setattr(pipeline, "run", watched)
    letterhead = _letterhead(tmp_path)
    digest = ocr.save_recognition(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))
    _, result = _prepare(letterhead, ocr_pages=[2, 9], recognition=digest)
    assert asked == [()]
    assert _texts(result, 2) == ["DELIVERY NOTE Azure"]
    assert [i.message for i in result.issues].count(MISSING_PAGE) == 1


def test_a_page_list_naming_only_pages_the_pdf_does_not_have_takes_nothing_over(tmp_path, reading_store):
    letterhead = _letterhead(tmp_path)
    digest = ocr.save_recognition(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))
    _, result = _prepare(letterhead, ocr_pages=[9], recognition=digest)
    assert [i.message for i in result.issues].count(MISSING_PAGE) == 1
    assert result.attempt.external_recognition is None and _texts(result, 2) == []
    assert set(_unread(result)) == {2, 3}  # both visual pages stay unread as without a recognition


def test_a_page_recognition_is_part_of_the_readers_configuration(tmp_path, reader_ocr):  # noqa: F811
    """The take-over of named pages has a configuration of its own, apart from the local OCR of the same pages, from a
    scan's take-over and from another page list's take-over."""
    from jav.documents.readers import pipeline

    letterhead = _letterhead(tmp_path)
    recognition = pipeline.json_bytes(azure_recognition(_page(2, "DELIVERY", "NOTE", "Azure")))

    def config(**kwargs) -> str:
        return pipeline.read_files([letterhead], **kwargs).bundle.results[0].attempt.config_sha256

    named = config(ocr_pages=(2,), recognition=recognition)
    assert reader_ocr.calls == 0  # the take-over recognised nothing locally
    # a scan's take-over keeps the plain configuration (its recognition is named by the attempt's external recognition)
    assert config(recognition=recognition) == config()
    others = {config(ocr_pages=(2,)), config(), config(ocr_pages=(3,), recognition=recognition)}
    assert named not in others and len(others) == 3


# --- detection, the handover and the native graph -----------------------------------------------------------------

def test_detection_names_the_azure_recognition_of_its_scanned_pages(tmp_path, paid_pages):  # noqa: F811
    mixed = _mixed(tmp_path)
    with _budget("run-on"):
        state = _detect_load(mixed)
        again = _detect_load(mixed)  # from the cache, at no cost: the same recognition
    assert paid_pages.asked == [[2]] and state.scanned_pages == [2]
    digest = state.scanned_pages_recognition
    assert digest is not None and again.scanned_pages_recognition == digest
    assert [page["page_number"] for page in ocr.load_recognition(digest)["pages"]] == [2]


def test_detection_names_no_page_recognition_when_the_local_words_went_on(tmp_path, local_engine,  # noqa: F811
                                                                           flow_store):  # noqa: F811
    local_engine.lines = SCANNED  # good local words: no escalation
    state = _detect_load(_mixed(tmp_path))
    assert state.scanned_pages == [2] and state.scanned_pages_recognition is None


@pytest.mark.parametrize("detected, pages, recognition", [
    ({"text_source": "pdf", "scanned_pages": [2], "scanned_pages_recognition": "c" * 64}, [2], "c" * 64),
    ({"text_source": "pdf", "scanned_pages": [2]}, [2], None),
    ({"text_source": "ocr", "ocr_recognition": "d" * 64, "scanned_pages_recognition": "c" * 64}, None, "d" * 64),
])
def test_the_handover_gives_the_native_reader_the_pages_recognition(detected, pages, recognition):
    from jav.runtime import worker

    detect = {"final_status": "done", "result": {"doc_type": "unknown"}, "detail": None, "detail_reasons": [],
              **detected}
    params = worker.native_fallback({"unknown_documents": "facts", "jev": "on", "arm": "S"},
                                    {"kind": "document", "source_path": "C:/synthetic/letterhead.pdf"}, detect)
    assert params.get("native_ocr_pages") == pages and params.get("native_recognition") == recognition


def test_the_native_graph_takes_the_pages_recognition_over(tmp_path, monkeypatch):
    from jav.ai import native_processing
    from jav.documents import native_results
    from jav.flows import flow_native

    asked = []

    def prepare(read_path, **kwargs):
        asked.append((kwargs.get("ocr"), kwargs.get("recognition"), kwargs.get("ocr_pages")))
        raise RuntimeError("stop after the reading request")

    monkeypatch.setattr(native_results, "prepare_reading", prepare)
    monkeypatch.setattr(native_processing, "azure_recognition",
                        lambda *a, **k: pytest.fail("a text document's pages never ask Azure in the native step"))
    with store.use_store(tmp_path / "native.sqlite"):
        app = flow_native.build_app(work_run_id="r", item_id="i", graph_id="g", source_path="C:/s/letterhead.pdf",
                                    read_path="C:/s/letterhead.pdf", original_name="letterhead.pdf",
                                    expected_sha256="a" * 64, recipe_hash="b" * 16, engine="gpt",
                                    recognition="c" * 64, ocr_pages=[2])
        with pytest.raises(RuntimeError):
            app.run(halt_after=flow_native.TERMINALS)
    assert asked == [(False, "c" * 64, [2])]
