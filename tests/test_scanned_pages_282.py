"""282 (V0): scanned pages behind a text PDF, as the system handles them before page-by-page recognition.

A PDF whose first page has a text layer and whose second page is a scanned picture counts as a text document: the
scan's page is found (`pages_without_text`) and raises a to-do, but its words are not read. The later stages of plan
282 read such pages with the local recognition; these tests pin the starting point and prove that the synthetic scan
(`tests/pdfgen.write_mixed_pdf`) is fair material: the local recognition reads its known words. Synthetic PDFs only; no
model call, no paid call.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from jav.documents import ocr, pdf, pdf_input
from tests.pdfgen import write_mixed_pdf
from tests.test_reader_visual_108 import needs_local_ocr_models

COVER = ["Synthetic Supplier Ltd   Delivery note DN-2026-0042",
         "Issue date 2026-09-12   Customer Example Trading Ltd",
         "The goods below were delivered in full and in good order",
         "Please keep this note with the invoice for your records"]
SCANNED = ["DELIVERY NOTE DN-2026-0042", "Network cabling 120 metres", "Patch panels 4 pieces", "Total weight 18 kg"]


def _mixed(tmp_path: Path) -> Path:
    return write_mixed_pdf(tmp_path / "mixed.pdf", [("text", COVER), ("scan", SCANNED)])


def test_a_text_page_and_a_scan_page_make_a_text_document_with_one_page_without_text(tmp_path):
    read = pdf.read_pdf(_mixed(tmp_path))
    assert read.has_text_layer and read.text_source == "pdf" and read.page_count == 2
    assert read.pages_without_text == [2]
    assert read.page_image_shares[0] == 0.0 and read.page_image_shares[1] == pytest.approx(1.0)
    assert "Synthetic Supplier Ltd" in read.text


def test_today_the_scans_words_are_not_read_and_it_raises_only_a_to_do(tmp_path):
    """The starting point that plan 282 changes: the scan's words are missing from the document's text."""
    read = pdf.read_pdf(_mixed(tmp_path))
    assert not any(word in read.text for word in ("cabling", "Patch", "weight"))
    assert pdf_input.text_layer_coverage_reasons(read.page_count, read.pages_without_text) == ["pdf:pages_without_text:1/2"]


def test_the_helper_refuses_a_page_kind_it_does_not_know(tmp_path):
    with pytest.raises(ValueError, match="text, scan, stamped or logo"):
        write_mixed_pdf(tmp_path / "bad.pdf", [("photo", ["x"])])


@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Measured Windows reader boundary")
@needs_local_ocr_models
def test_the_local_recognition_reads_the_synthetic_scan(tmp_path, monkeypatch):
    """The synthetic scan is fair material: a PDF of only that page, recognised whole as today, gives its known
    words back."""
    monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "cache")
    scan_only = write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED)])
    read = ocr.ocr_pdf(scan_only, use_cache=False)
    assert read.text_source == "ocr"
    found = set(read.text.split())
    expected = {w for line in SCANNED for w in line.split()}
    assert len(found & expected) >= 0.8 * len(expected), sorted(expected - found)


# --- V1: some pages rendered and recognised -----------------------------------------------------------------------

BIG = (2380, 3368)  # four times an A4 page's sides: about 139 MP at 300 dpi, over the 40 MP pixel limit


def _four(tmp_path: Path, *, big_third: bool = False) -> Path:
    third = ("text", COVER, BIG) if big_third else ("text", COVER)
    return write_mixed_pdf(tmp_path / "four.pdf", [("text", COVER), ("scan", SCANNED), third, ("scan", SCANNED)])


class _Page:
    def __init__(self, size: tuple[float, float]) -> None:
        self.size, self.closed = size, False

    def get_size(self) -> tuple[float, float]:
        return self.size

    def render(self, *, scale: float, grayscale: bool):
        from PIL import Image

        picture = Image.new("L", (4, 4), 255)
        return type("Rendered", (), {"to_pil": lambda _self: picture})()

    def close(self) -> None:
        self.closed = True


def _render_some(doc, pages, out_dir: Path, *, max_pages: int = 12) -> dict:
    from jav.documents import isolated_pdf

    return isolated_pdf._render_some(doc, pages, max_pages=max_pages, out_dir=str(out_dir), scale=300 / 72,
                                     grayscale=True, max_megapixels=40.0)


def test_a_page_over_the_pixel_limit_refuses_only_itself(tmp_path):
    doc = [_Page((595.0, 842.0)), _Page((5950.0, 8420.0)), _Page((595.0, 842.0))]
    result = _render_some(doc, [3, 2, 1, 3], tmp_path)
    assert result["numbers"] == [3, 1] and result["too_large"] == [[2, 5950.0, 8420.0]] and result["over_cap"] == []
    assert [Path(p).name for p in result["pages"]] == ["p-3.png", "p-1.png"]
    assert all(page.closed for page in doc)


def test_each_page_counts_once_before_the_cap(tmp_path):
    doc = [_Page((595.0, 842.0)) for _ in range(4)]
    result = _render_some(doc, [2] * 12 + [4, 1], tmp_path, max_pages=2)
    assert result["numbers"] == [2, 4] and result["over_cap"] == [1]


@pytest.mark.parametrize("page", [0, 4, -1])
def test_a_page_outside_the_document_renders_nothing(tmp_path, page):
    doc = [_Page((595.0, 842.0)) for _ in range(3)]
    assert _render_some(doc, [1, page], tmp_path) == {"outside": [page], "page_count": 3}
    assert list(tmp_path.iterdir()) == []


def test_only_the_listed_pages_are_rendered_with_their_own_numbers(tmp_path):
    out = tmp_path / "png"
    out.mkdir()
    rendered = ocr.render_some_pages(_four(tmp_path, big_third=True), out, [4, 3, 2])
    assert {n: p.name for n, p in rendered.images.items()} == {4: "p-4.png", 2: "p-2.png"}
    assert rendered.too_large == [3] and rendered.over_cap == []
    assert sorted(p.name for p in out.iterdir()) == ["p-2.png", "p-4.png"]


@pytest.mark.parametrize("grey", [True, False])
def test_the_listed_pages_are_rendered_at_the_recognitions_resolution_and_colour(tmp_path, monkeypatch, grey):
    """The word boxes are given in points from the recognition's resolution (`parse_tsv`), so the image must have
    exactly that resolution: an A4 page at 300 dpi is 2480 x 3509 pixels (the renderer rounds up)."""
    from PIL import Image

    monkeypatch.setitem(ocr._CFG, "grayscale", grey)
    out = tmp_path / "png"
    out.mkdir()
    rendered = ocr.render_some_pages(_mixed(tmp_path), out, [2])
    with Image.open(rendered.images[2]) as picture:
        assert picture.size == (math.ceil(595 * ocr.DPI / 72), math.ceil(842 * ocr.DPI / 72)) == (2480, 3509)
        assert (picture.mode == "L") is grey


def test_the_page_cap_leaves_the_rest_listed(tmp_path, monkeypatch):
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    out = tmp_path / "png"
    out.mkdir()
    rendered = ocr.render_some_pages(_four(tmp_path), out, [4, 2])
    assert list(rendered.images) == [4] and rendered.over_cap == [2]


@pytest.mark.parametrize("page", [0, 5])
def test_a_page_the_document_does_not_have_is_a_named_error(tmp_path, page):
    with pytest.raises(ocr.PagesOutsideDocument, match=f"\\[{page}\\]"):
        ocr.render_some_pages(_four(tmp_path), tmp_path, [2, page])


def test_a_render_limit_of_a_page_list_becomes_an_ocr_to_do(tmp_path, monkeypatch, local_engine):
    from jav.documents import isolated_pdf

    def over_limit(fn, *, kind, **kwargs):
        raise isolated_pdf.PdfReaderLimit("the PDF reader gave no answer within 1 s", reason="timeout")

    mixed = _mixed(tmp_path)
    monkeypatch.setattr(isolated_pdf, "run", over_limit)
    for call in (lambda: ocr.render_some_pages(mixed, tmp_path, [2]), lambda: ocr.ocr_pages(mixed, [2], page_count=2)):
        with pytest.raises(ocr.PdfRenderLimit) as exc:
            call()
        assert isinstance(exc.value, ocr.OcrUnavailableError)  # the flow gives a to-do ("ocr:unavailable:PdfRenderLimit")


# The page-list recognition with a stand-in for the local engine, so its logic runs on every machine: each page image
# gives the words `PAGE<n>` and `seen`, with a confidence of 90.

_TSV_HEAD = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


class _Recognised(list):
    """The page numbers the stand-in engine recognised, call by call, and the recognition mode (psm) each call got.
    A test may give it the `lines` every page reads (by default `PAGE<n> seen`), their words' confidence (`conf`, 0-100)
    and a vertical offset of every second word in pixels (`jitter`, as on a skewed scan)."""

    def __init__(self) -> None:
        super().__init__()
        self.psms: list[int | None] = []
        self.lines: list[str] | None = None
        self.conf: float = 90
        self.jitter: int = 0


@pytest.fixture()
def local_engine(tmp_path, monkeypatch):
    """A stand-in local engine (the configured engine is the paid one, which fails the test if asked) and a cache of
    the test's own; returns the page numbers recognised, call by call."""
    recognised = _Recognised()

    def fake_tesseract(png: Path, out_base: Path, *, psm=None, eng="native") -> str:
        number = int(png.stem.split("-")[1])
        recognised.append(number)
        recognised.psms.append(psm)
        lines = recognised.lines or [f"PAGE{number} seen"]
        rows = [f"5\t1\t1\t1\t{i + 1}\t{j + 1}\t{300 + 260 * j}\t{300 + 80 * i + recognised.jitter * (j % 2)}\t240\t40"
                f"\t{recognised.conf}\t{word}\n"
                for i, line in enumerate(lines) for j, word in enumerate(line.split())]
        return _TSV_HEAD + "".join(rows)

    monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(ocr, "native_exe", lambda: "tesseract-stand-in")
    # the paid engine's version line as the real one is: the cache key tells the engines apart by it
    monkeypatch.setattr(ocr, "engine_version", lambda eng: "azure_di prebuilt-read" if eng == "azure_di"
                        else "tesseract 0.0 stand-in")
    monkeypatch.setattr(ocr, "_run_tesseract", fake_tesseract)
    monkeypatch.setattr(ocr, "azure_recognise", lambda *a, **k: pytest.fail("the paid engine was asked"))
    monkeypatch.setattr(ocr, "_azure_call", lambda *a, **k: pytest.fail("the paid engine was asked"))
    monkeypatch.setenv(ocr.ENGINE_ENV, "azure_di")
    ocr.engine.cache_clear()
    yield recognised
    ocr.engine.cache_clear()


def _cache_files(tmp_path: Path) -> list[str]:
    folder = tmp_path / "cache"
    return sorted(f.name for f in folder.iterdir()) if folder.exists() else []


def test_a_page_list_needs_a_page(tmp_path, local_engine):
    with pytest.raises(ocr.NoPageListed, match="no page"):
        ocr.ocr_pages(_mixed(tmp_path), [], page_count=2)


def test_the_listed_pages_are_recognised_locally_by_their_numbers_and_cached(tmp_path, local_engine):
    four = _four(tmp_path)
    first = ocr.ocr_pages(four, [4, 2, 2], page_count=4)
    assert local_engine == [2, 4] and first.engine == "native" and not first.cached
    assert {n: [w["text"] for w in words] for n, words in first.pages.items()} == {2: ["PAGE2", "seen"],
                                                                                     4: ["PAGE4", "seen"]}
    assert first.too_large == [] and first.over_cap == []
    assert first.signals["pages_ocr"] == 2 and first.signals["words"] == 4
    assert first.signals["mean_conf"] == 0.9 and first.signals["low_conf_ratio"] == 0.0
    assert first.pages[2][0]["x0"] == pytest.approx(300 * 72 / ocr.DPI)  # pixels at 300 dpi, given in points
    assert first.engine_version == "tesseract 0.0 stand-in" and first.config_hash == ocr.config_hash()
    assert _cache_files(tmp_path) == [f"{ocr.cache_key(four, 'native')}_p2-4.json"]
    again = ocr.ocr_pages(four, [2, 4], page_count=4)
    assert again == first._replace(cached=True) and local_engine == [2, 4]  # every field, the signals among them


def test_without_the_cache_nothing_is_written(tmp_path, local_engine):
    assert not ocr.ocr_pages(_mixed(tmp_path), [2], page_count=2, use_cache=False).cached
    assert _cache_files(tmp_path) == []


def test_without_the_cache_an_entry_is_not_read_and_stays_as_it_was(tmp_path, local_engine):
    """A determinism measurement recognises again (CLAUDE.md section 4): the entry is neither read nor rewritten."""
    mixed = _mixed(tmp_path)
    ocr.ocr_pages(mixed, [2], page_count=2)
    [entry] = (tmp_path / "cache").iterdir()
    kept = entry.read_bytes()
    again = ocr.ocr_pages(mixed, [2], page_count=2, use_cache=False)
    assert not again.cached and local_engine == [2, 2] and entry.read_bytes() == kept


def test_the_recognition_mode_reaches_the_engine_and_has_its_own_entry(tmp_path, local_engine):
    mixed = _mixed(tmp_path)
    assert ocr.ocr_pages(mixed, [2], page_count=2, psm=6).signals["psm"] == 6
    assert ocr.ocr_pages(mixed, [2], page_count=2).signals["psm"] == int(ocr._TESS["psm"])
    assert local_engine.psms == [6, None]  # without one, the engine applies the configured mode
    key = ocr.cache_key(mixed, "native")
    assert _cache_files(tmp_path) == sorted([f"{key}_p2.json", f"{key}_p2_psm6.json"])


def test_an_engine_failure_on_one_page_fails_the_list_and_caches_nothing(tmp_path, monkeypatch, local_engine):
    stand_in = ocr._run_tesseract

    def fails_on_page_four(png: Path, out_base: Path, **kwargs) -> str:
        if png.stem == "p-4":
            raise ocr.OcrEngineFailed("the OCR engine (native) failed on p-4.png: TimeoutExpired")
        return stand_in(png, out_base, **kwargs)

    monkeypatch.setattr(ocr, "_run_tesseract", fails_on_page_four)
    with pytest.raises(ocr.OcrEngineFailed):
        ocr.ocr_pages(_four(tmp_path), [2, 4], page_count=4)
    assert local_engine == [2] and _cache_files(tmp_path) == []


def test_pages_past_the_cap_are_listed_and_logged(tmp_path, monkeypatch, local_engine, caplog):
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    four = _four(tmp_path)
    result = ocr.ocr_pages(four, [4, 2], page_count=4)
    assert list(result.pages) == [2] and result.over_cap == [4] and local_engine == [2]
    assert "pages [4] are past the 1 pages recognised" in caplog.text
    assert _cache_files(tmp_path) == [f"{ocr.cache_key(four, 'native')}_p2.json"]
    assert ocr.ocr_pages(four, [4, 2], page_count=4).over_cap == [4]  # from the cache, still listed


def test_a_page_over_the_pixel_limit_is_listed_logged_and_never_cached(tmp_path, local_engine, caplog):
    four = _four(tmp_path, big_third=True)
    result = ocr.ocr_pages(four, [2, 3], page_count=4)
    assert list(result.pages) == [2] and result.too_large == [3] and local_engine == [2]
    assert "pages [3] are over the pixel limit" in caplog.text
    assert _cache_files(tmp_path) == []  # a refusal depends on the input limits, which the key does not cover
    assert not ocr.ocr_pages(four, [2, 3], page_count=4).cached and local_engine == [2, 2]


def test_no_page_rendered_is_too_large_as_for_a_whole_document(tmp_path, local_engine):
    with pytest.raises(ocr.PageTooLarge) as exc:
        ocr.ocr_pages(_four(tmp_path, big_third=True), [3], page_count=4)
    assert isinstance(exc.value, ocr.OcrUnavailableError) and local_engine == []


@pytest.mark.parametrize("pages", [[0], [5], [1, 9]])
def test_a_page_outside_is_refused_before_anything_even_past_the_cap(tmp_path, monkeypatch, local_engine, pages):
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    with pytest.raises(ocr.PagesOutsideDocument):
        ocr.ocr_pages(_four(tmp_path), pages, page_count=4)
    assert local_engine == [] and _cache_files(tmp_path) == []


_WHOLE_ENTRY = {"pages": {"2": []}, "too_large": [], "signals": {"mean_conf": 0.9, "low_conf_ratio": 0.05, "pages_ocr": 1},
                "engine": "native", "engine_version": "tesseract 0.0 stand-in"}


def _write_entry(tmp_path: Path, mixed: Path, entry: str) -> None:
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / f"{ocr.cache_key(mixed, 'native')}_p2.json").write_text(entry, encoding="utf-8")


def test_a_whole_cache_entry_is_read(tmp_path, local_engine):
    mixed = _mixed(tmp_path)
    _write_entry(tmp_path, mixed, json.dumps(_WHOLE_ENTRY))
    result = ocr.ocr_pages(mixed, [2], page_count=2)
    assert result == ocr.RecognisedPages(pages={2: []}, too_large=[], over_cap=[], signals=_WHOLE_ENTRY["signals"],
                                         engine="native", engine_version="tesseract 0.0 stand-in",
                                         config_hash=ocr.config_hash(), cached=True)
    assert local_engine == []  # the settings' hash is the one loaded now, as a whole document's (none is kept)


# each entry differs from a whole one in one point, so every check of the entry's shape is needed
@pytest.mark.parametrize("entry", [json.dumps({**_WHOLE_ENTRY, "pages": {"x": []}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": [], "4": []}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": "x"}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": [[]]}),
                                   json.dumps({**_WHOLE_ENTRY, "too_large": [3]}),
                                   json.dumps({k: v for k, v in _WHOLE_ENTRY.items() if k != "too_large"}),
                                   json.dumps({k: v for k, v in _WHOLE_ENTRY.items() if k != "signals"}),
                                   json.dumps({**_WHOLE_ENTRY, "engine": 1}),
                                   json.dumps({k: v for k, v in _WHOLE_ENTRY.items() if k != "engine"}),
                                   json.dumps({**_WHOLE_ENTRY, "engine_version": None}),
                                   # 284 (W4): a word or a signal changed outside, the entry still valid JSON
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": [{"text": "A", "x0": 1, "x1": 2, "bottom": 4}]}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": [{"x0": 1, "x1": 2, "top": 3, "bottom": 4}]}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": [{"text": 1, "x0": 1, "x1": 2, "top": 3, "bottom": 4}]}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": [{"text": "A", "x0": "1", "x1": 2, "top": 3, "bottom": 4}]}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": [{"text": "A", "x0": 1, "x1": 2, "top": 3, "bottom": 4,
                                                                               "conf": True}]}}),
                                   json.dumps({**_WHOLE_ENTRY, "pages": {"2": ["A"]}}),
                                   json.dumps({**_WHOLE_ENTRY, "signals": {"low_conf_ratio": 0.05}}),
                                   json.dumps({**_WHOLE_ENTRY, "signals": {"mean_conf": 0.9}}),
                                   json.dumps({**_WHOLE_ENTRY, "signals": {"mean_conf": "high", "low_conf_ratio": 0.05}}),
                                   json.dumps({k: v for k, v in _WHOLE_ENTRY.items() if k != "engine_version"}),
                                   '["not", "an", "entry"]', "{broken"])
def test_an_unusable_cache_entry_is_recognised_again(tmp_path, local_engine, entry, caplog):
    mixed = _mixed(tmp_path)
    _write_entry(tmp_path, mixed, entry)
    result = ocr.ocr_pages(mixed, [2], page_count=2)
    assert not result.cached and local_engine == [2]
    assert ("is recognised again" if entry != "{broken" else "is read again from its source") in caplog.text
    assert ocr.ocr_pages(mixed, [2], page_count=2).cached  # rewritten whole


def test_without_a_local_engine_the_paid_one_is_never_asked(tmp_path, monkeypatch, local_engine):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    with pytest.raises(ocr.NoOcrEngine):
        ocr.ocr_pages(_mixed(tmp_path), [2], page_count=2)


def test_a_callers_mistake_is_named_before_the_engine_is_looked_for(tmp_path, monkeypatch, local_engine):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    mixed = _mixed(tmp_path)
    with pytest.raises(ocr.NoPageListed):
        ocr.ocr_pages(mixed, [], page_count=2)
    with pytest.raises(ocr.PagesOutsideDocument):
        ocr.ocr_pages(mixed, [5], page_count=2)


@pytest.fixture()
def real_engine_configured_paid(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setenv(ocr.ENGINE_ENV, "azure_di")
    monkeypatch.setattr(ocr, "azure_recognise", lambda *a, **k: pytest.fail("the paid engine was asked"))
    monkeypatch.setattr(ocr, "_azure_call", lambda *a, **k: pytest.fail("the paid engine was asked"))
    ocr.engine.cache_clear()
    yield
    ocr.engine.cache_clear()


@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Measured Windows reader boundary")
@needs_local_ocr_models
def test_the_scan_page_of_a_text_pdf_is_recognised_by_the_real_local_engine(tmp_path, real_engine_configured_paid):
    """The acceptance test: the real local engine reads the scan page's known words, with page 2's own number, while
    the paid engine is the configured one and is never asked; a second call comes from the page list's cache entry."""
    mixed = _mixed(tmp_path)
    first = ocr.ocr_pages(mixed, [2], page_count=2)
    assert list(first.pages) == [2] and first.engine == "native" and first.signals["pages_ocr"] == 1
    found = {w["text"] for w in first.pages[2]}
    expected = {w for line in SCANNED for w in line.split()}
    assert len(found & expected) >= 0.8 * len(expected), sorted(expected - found)
    assert all(0 <= w["x0"] < w["x1"] <= 595 and 0 <= w["top"] < w["bottom"] <= 842 for w in first.pages[2])
    again = ocr.ocr_pages(mixed, [2], page_count=2)
    assert again.cached and again.pages == first.pages


# --- V2: the scanned pages taken into the document, and the two flows reading them --------------------------------


def _read(path: Path) -> pdf.PdfText:
    return pdf.read_pdf(path)


def test_the_scanned_page_is_taken_into_the_document_by_its_own_number(tmp_path, local_engine):
    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    before = _read(mixed)
    merged = ocr.read_scanned_pages(before, mixed)
    assert merged.recognised_pages == [2] and merged.pages_without_text == [] and local_engine == [2]
    assert merged.text_source == "pdf" and merged.has_text_layer and merged.page_count == 2
    assert [ln.text for ln in merged.layout if ln.page == 1] == [ln.text for ln in before.layout if ln.page == 1]
    assert [ln.text for ln in merged.layout if ln.page == 2] == SCANNED
    assert merged.lines == [ln.text for ln in merged.layout] and merged.text == "\n".join(merged.lines)
    assert [w["text"] for w in merged.words[1]] == [w for line in SCANNED for w in line.split()]
    assert merged.words[0] == before.words[0]
    assert merged.page_recognition == {**ocr.ocr_pages(mixed, [2], page_count=2).signals, "engine": "native",
                                       "engine_version": "tesseract 0.0 stand-in", "config_hash": ocr.config_hash(),
                                       "cached": False}  # without `escalate` (the flows' reading) nothing is decided


def test_the_read_document_is_not_changed(tmp_path, local_engine):
    """The scan comes first, so the text page's lines are numbered after the recognised ones in the result, while the
    reading given keeps its own numbers."""
    local_engine.lines = SCANNED
    scan_first = write_mixed_pdf(tmp_path / "scan-first.pdf", [("scan", SCANNED), ("text", COVER)])
    before = _read(scan_first)
    kept = (before.text, [list(map(dict, page)) for page in before.words], list(before.pages_without_text))
    merged = ocr.read_scanned_pages(before, scan_first)
    assert (before.text, before.words, before.pages_without_text) == kept and before.recognised_pages == []
    assert {w["line_no"] for w in merged.words[1]} == {5, 6, 7, 8} != {w["line_no"] for w in before.words[1]}


def test_a_cached_recognition_is_marked_as_such(tmp_path, local_engine):
    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    ocr.read_scanned_pages(_read(mixed), mixed)
    again = ocr.read_scanned_pages(_read(mixed), mixed)
    assert again.page_recognition["cached"] and local_engine == [2]
    assert not ocr.read_scanned_pages(_read(mixed), mixed, use_cache=False).page_recognition["cached"]
    assert local_engine == [2, 2]


STAMP = "Signed electronically by Example Trading Ltd on 2026-09-12"  # six real words over each scanned page


def test_every_page_of_a_text_layer_of_stamps_is_recognised(tmp_path, local_engine):
    """Before 282 such a document was a text document whose pages were all scans: neither recognised nor a to-do."""
    local_engine.lines = SCANNED
    stamped = write_mixed_pdf(tmp_path / "stamped.pdf", [("stamped", [STAMP, *SCANNED]), ("stamped", [STAMP, *SCANNED])])
    read = _read(stamped)
    assert read.has_text_layer and read.pages_without_text == [1, 2]
    assert pdf_input.text_layer_coverage_reasons(read.page_count, read.pages_without_text) == [
        "pdf:pages_without_text:2/2"]
    merged = ocr.read_scanned_pages(read, stamped)
    assert merged.recognised_pages == [1, 2] and merged.pages_without_text == [] and local_engine == [1, 2]
    assert merged.lines == SCANNED + SCANNED  # the stand-in reads each picture's lines; the real engine the stamp too


@pytest.mark.parametrize("pages", [[("text", COVER), ("text", COVER)], [("scan", SCANNED), ("scan", SCANNED)]],
                         ids=["no scanned page", "every page scanned, no text layer"])
def test_a_document_that_is_not_mixed_comes_back_as_it_is(tmp_path, local_engine, pages):
    path = write_mixed_pdf(tmp_path / "plain.pdf", pages)
    read = _read(path)
    assert ocr.read_scanned_pages(read, path) is read and local_engine == []


def test_a_document_without_a_text_layer_comes_back_as_it_is(tmp_path, local_engine):
    """A stubbed reading that names a scanned page but has no text layer: the whole document goes to `ocr_pdf`."""
    mixed = _mixed(tmp_path)
    read = _read(mixed)
    no_layer = pdf.PdfText(path=read.path, text="", page_count=2, has_text_layer=False, pages_without_text=[2])
    assert ocr.read_scanned_pages(no_layer, mixed) is no_layer and local_engine == []


def _raises(error: BaseException):
    def raising(*_a, **_k):
        raise error
    return raising


@pytest.mark.parametrize("failure, cause", [("no engine", "NoOcrEngine"), ("engine failed", "OcrEngineFailed"),
                                            ("unreadable", "PdfReaderError"), ("fewer pages", "PagesOutsideDocument"),
                                            ("version timeout", "TimeoutExpired"),
                                            ("version missing", "FileNotFoundError")])
def test_a_recognition_that_cannot_run_leaves_the_document_as_read_and_names_why(tmp_path, monkeypatch, local_engine,
                                                                                 caplog, failure, cause):
    from jav.documents import isolated_pdf

    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    read = _read(mixed)  # the text layer is read before the failure is set up
    if failure == "no engine":
        monkeypatch.setattr(ocr, "native_exe", lambda: None)
        ocr.engine.cache_clear()
    elif failure == "engine failed":
        monkeypatch.setattr(ocr, "_run_tesseract", _raises(ocr.OcrEngineFailed("hung")))
    elif failure == "unreadable":
        monkeypatch.setattr(isolated_pdf, "run", _raises(isolated_pdf.PdfReaderError("PdfiumError: Failed to load")))
    elif failure == "fewer pages":  # the renderer counts fewer pages than the text layer's reader
        monkeypatch.setattr(isolated_pdf, "run", lambda *a, **k: {"outside": [2], "page_count": 1})
    elif failure == "version timeout":
        monkeypatch.setattr(ocr, "engine_version", _raises(subprocess.TimeoutExpired(cmd="tesseract", timeout=30)))
    else:  # a local file error before the recognition (here the engine's version command): an OSError
        monkeypatch.setattr(ocr, "engine_version", _raises(FileNotFoundError(2, "No such file", "tesseract")))
    assert ocr.read_scanned_pages(read, mixed) == replace(read, page_recognition_failed=cause)
    assert f"the scanned pages [2] of mixed.pdf were not recognised: {cause}" in caplog.text
    assert "could not stand in" not in caplog.text  # a reader that does not escalate claims no Azure attempt


@pytest.mark.parametrize("failure", ["write", "folder"])
def test_a_cache_that_cannot_be_kept_keeps_the_recognition(tmp_path, monkeypatch, local_engine, caplog, failure):
    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    if failure == "write":
        monkeypatch.setattr(ocr.jsonfile, "write_atomic", _raises(OSError("the disk is full")))
    else:  # the cache folder cannot be made: a file stands where it would be
        (tmp_path / "blocked").write_text("x", encoding="utf-8")
        monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "blocked" / "cache")
    merged = ocr.read_scanned_pages(_read(mixed), mixed)
    assert merged.recognised_pages == [2] and merged.page_recognition_failed is None and "cabling" in merged.text
    assert "the recognition of pages [2] of mixed.pdf was not cached" in caplog.text
    assert ocr.CACHE_DIR.is_relative_to(tmp_path)  # this case's own cache folder, inside the test's folder
    assert list(tmp_path.rglob("*.json")) == []  # no cache entry kept anywhere, neither there nor elsewhere


def test_a_long_page_list_is_named_by_a_digest_within_windows_limits(tmp_path, monkeypatch, local_engine):
    every = list(range(1, 301))  # the input limit's 300 pages, all scans of an every-page reading
    name = f"{ocr.cache_key(_mixed(tmp_path), 'native')}{ocr._page_list_key(every)}_psm13.json.12345.tmp"
    assert len(name) <= 255 and ocr._page_list_key(every).startswith("_p1-300x300-")
    assert ocr._page_list_key(every) != ocr._page_list_key(every[:-1]) and ocr._page_list_key([2, 4]) == "_p2-4"
    monkeypatch.setattr(ocr, "READABLE_PAGE_LIST", 3)  # "2-3-4" is longer: the digest names it
    four = _four(tmp_path)
    first = ocr.ocr_pages(four, [2, 3, 4], page_count=4)
    digest = hashlib.sha256(b"2-3-4").hexdigest()[:16]
    assert _cache_files(tmp_path) == [f"{ocr.cache_key(four, 'native')}_p2-4x3-{digest}.json"]
    assert ocr.ocr_pages(four, [2, 3, 4], page_count=4) == first._replace(cached=True)


def test_a_page_left_out_or_without_usable_text_stays_unread(tmp_path, monkeypatch, local_engine):
    local_engine.lines = SCANNED
    four = write_mixed_pdf(tmp_path / "four.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED, BIG),
                                                   ("scan", SCANNED)])
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    merged = ocr.read_scanned_pages(_read(four), four)
    assert merged.recognised_pages == [2] and merged.pages_without_text == [3, 4]  # too large, past the cap
    local_engine.lines = ["Signed", "12"]  # a recognised page with a stamp, not a text
    monkeypatch.setitem(ocr._CFG, "max_pages", 12)
    mixed = _mixed(tmp_path)
    merged = ocr.read_scanned_pages(_read(mixed), mixed)
    assert merged.recognised_pages == [2] and merged.pages_without_text == [2] and "Signed" in merged.text


def test_a_stubbed_reading_with_fewer_word_pages_is_padded(tmp_path, local_engine):
    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    read = _read(mixed)
    short = pdf.PdfText(path=read.path, text=read.text, lines=read.lines, layout=read.layout, page_count=2,
                        has_text_layer=True, text_source="pdf", words=read.words[:1], page_sizes=read.page_sizes,
                        pages_without_text=[2])
    assert len(ocr.read_scanned_pages(short, mixed).words) == 2


def test_a_recognised_page_keeps_the_recognitions_line_tolerance(tmp_path, local_engine):
    """A skewed scan's words a few points apart are one line, as in a whole scan; the text pages keep 3 points."""
    local_engine.lines = SCANNED
    local_engine.jitter = 16  # 3.84 pt at 300 dpi: over the text layer's 3 pt, under the recognition's (about 4.3 pt)
    mixed = _mixed(tmp_path)
    merged = ocr.read_scanned_pages(_read(mixed), mixed)
    assert [ln.text for ln in merged.layout if ln.page == 2] == SCANNED


def test_the_layout_gives_a_page_its_own_tolerance():
    words = [{"text": "one", "x0": 10.0, "x1": 30.0, "top": 100.0, "bottom": 110.0},
             {"text": "two", "x0": 40.0, "x1": 60.0, "top": 104.0, "bottom": 114.0}]
    assert [ln.text for ln in pdf.build_layout([words])] == ["one", "two"]
    assert [ln.text for ln in pdf.build_layout([[dict(w) for w in words]], page_y_tol={1: 5.0})] == ["one two"]
    assert [ln.text for ln in pdf.build_layout([[dict(w) for w in words]], page_y_tol={2: 5.0})] == ["one", "two"]


def test_the_scanned_page_share_is_read_from_the_recognitions_config(tmp_path, monkeypatch):
    from jav.core import cfg

    real = cfg.load
    monkeypatch.setattr(cfg, "load", lambda name: {**real(name), "scanned_pages": {"min_image_share": 1.5}}
                        if name == "ocr" else real(name))
    assert pdf.min_scan_image_share() == 1.5 and _read(_mixed(tmp_path)).pages_without_text == []


def test_the_documents_reader_takes_the_scanned_pages_in_unless_told_not_to(tmp_path, local_engine):
    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    assert pdf.read_document(mixed).recognised_pages == [2] and "cabling" in pdf.read_document(mixed).text
    assert pdf.read_document(mixed, ocr=False).recognised_pages == [] and local_engine == [2]


# the word layer


def test_the_word_layer_marks_the_recognised_page_and_names_both_engines(tmp_path, local_engine):
    from jav.core import store
    from jav.documents import source_layer

    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    merged = ocr.read_scanned_pages(_read(mixed), mixed)
    with store.use_store(tmp_path / "s.sqlite"):
        layer = source_layer.load(source_layer.save_from_pdftext("doc", merged))
    assert [p.source for p in layer.pages] == [None, "ocr"] and layer.engine == "pdfplumber+native"
    assert [p.model_dump() for p in layer.pages][0] == {"page": 1, "width_pt": 595.0, "height_pt": 842.0}
    assert layer.model_dump()["pages"][1]["source"] == "ocr"
    # V5: the item result hands the page source to the review, which marks the recognised page
    from jav.app import corrections

    view = corrections.source_view(layer)
    assert view["text_source"] == "pdf" and [p.get("source") for p in view["pages"]] == [None, "ocr"]
    assert "source" not in view["pages"][0] and corrections.source_view(None) is None
    assert {w.text for w in layer.words if w.page == 2} >= {"cabling", "Patch"}


def test_a_layer_without_a_recognised_page_keeps_its_identity(tmp_path):
    """The layer id hashes the pages and words as written before 282 (`source` left out when unset)."""
    import hashlib
    import json as json_
    from jav.documents import source_layer

    read = _read(write_mixed_pdf(tmp_path / "plain.pdf", [("text", COVER)]))
    layer = source_layer.build("doc", read.words, read.page_sizes, text_source="pdf", engine="pdfplumber")
    body = json_.dumps({"pages": [{"page": 1, "width_pt": 595.0, "height_pt": 842.0}],
                        "words": [w.model_dump() for w in layer.words]}, sort_keys=True, separators=(",", ":"))
    assert layer.layer_id == hashlib.sha256(f"doc:{body}".encode("utf-8")).hexdigest()[:24]
    assert source_layer.build("doc", read.words, read.page_sizes, text_source="pdf", engine="pdfplumber",
                              recognised_pages=[1]).layer_id != layer.layer_id


# the two flows


@pytest.fixture()
def flow_store(tmp_path):
    from jav.core import store

    with store.use_store(tmp_path / "flow.sqlite"):
        yield


def _declared(step, model, **given):
    """Runs a flow step on the state model its declaration makes (its reads and writes), as Burr does: a field the step
    writes without declaring it fails."""
    from burr.integrations.pydantic import subset_model

    act = step.action_function
    reads, writes = list(act.reads), list(act.writes)
    return step(subset_model(model, reads, [w for w in writes if w not in reads], "declared")(**given))


def _invoice_load(path: Path):
    from jav.ai.models import FlowState
    from jav.flows.flow import load_pdf

    return _declared(load_pdf, FlowState, source_path=str(path), read_path=None, needs_review=False, review_reasons=[])


def test_the_extraction_flow_reads_the_scanned_page_and_raises_nothing_for_a_good_one(tmp_path, local_engine,
                                                                                         flow_store):
    from jav.documents import source_layer

    local_engine.lines = SCANNED
    state = _invoice_load(_mixed(tmp_path))
    assert "Network cabling 120 metres" in state.lines and state.text_source == "pdf"
    assert not state.needs_review and state.review_reasons == []
    assert (state.ocr_conf, state.ocr_low_conf_ratio, state.ocr_engine) == (0.9, 0.0, "native")
    assert [p.source for p in source_layer.load(state.source_layer_id).pages] == [None, "ocr"]


def test_a_weak_recognition_of_a_scanned_page_raises_the_scanned_documents_to_dos(tmp_path, local_engine, flow_store):
    local_engine.lines, local_engine.conf = SCANNED, 40
    state = _invoice_load(_mixed(tmp_path))
    assert state.needs_review and state.review_reasons == ["ocr:low_confidence:0.40", "ocr:low_conf_words:1.00"]


def test_a_recognised_page_without_usable_text_raises_only_the_unread_pages_to_do(tmp_path, local_engine, flow_store):
    local_engine.conf = 40  # the default `PAGE2 seen`: weak, and not a text
    state = _invoice_load(_mixed(tmp_path))
    assert state.review_reasons == ["pdf:pages_without_text:1/2"] and state.ocr_conf == 0.4


def test_without_a_scanned_page_the_flow_state_has_no_recognition(tmp_path, local_engine, flow_store):
    state = _invoice_load(write_mixed_pdf(tmp_path / "plain.pdf", [("text", COVER), ("text", COVER)]))
    assert (state.ocr_conf, state.ocr_low_conf_ratio, state.ocr_engine) == (None, None, None) and local_engine == []


def test_the_detection_flow_reads_the_scanned_page(tmp_path, local_engine, flow_store):
    from jav.flows.flow_detect import DetectState, load_pdf

    local_engine.lines = SCANNED
    state = _declared(load_pdf, DetectState, source_path=str(_mixed(tmp_path)), read_path=None, review_reasons=[])
    assert "Patch panels 4 pieces" in state.lines and state.review_reasons == []
    local_engine.lines = None  # a page without usable text stays the to-do
    other = write_mixed_pdf(tmp_path / "other.pdf", [("text", COVER), ("scan", ["x"])])
    state = _declared(load_pdf, DetectState, source_path=str(other), read_path=None, review_reasons=[])
    assert state.review_reasons == ["pdf:pages_without_text:1/2"]


def test_a_recognition_that_cannot_run_is_a_to_do_of_both_flows_and_detection_keeps_it(tmp_path, monkeypatch,
                                                                                         local_engine, flow_store):
    from jav.ai.detect import DetectResult
    from jav.core import store
    from jav.flows.flow_detect import DetectState, load_pdf, save

    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    mixed = _mixed(tmp_path)
    reasons = ["pdf:pages_without_text:1/2", "ocr:unavailable:NoOcrEngine"]
    assert _invoice_load(mixed).review_reasons == reasons
    state = load_pdf(DetectState(source_path=str(mixed)))
    assert state.review_reasons == reasons
    result = DetectResult.model_construct(doc_type="invoice_hu", confidence=0.99, issuer_hu=0.9, probabilities={},
                                          language="hu", parent=None, parent_prob=None)
    save(state.model_copy(update={"doc_id": "d9", "run_id": "r1", "text_source": "pdf", "result": result,
                                  "uncertain": False}))
    assert [r["reason"] for r in store.review_open_reasons("document", "d9")] == reasons


def test_the_flows_recognise_the_scans_of_the_frozen_copy_they_read(tmp_path, local_engine, flow_store):
    """The worker reads an item from its frozen copy (`read_path`); the original may have changed or be gone."""
    from jav.ai.models import FlowState
    from jav.flows.flow import load_pdf
    from jav.flows.flow_detect import DetectState, load_pdf as detect_load

    local_engine.lines = SCANNED
    frozen = _mixed(tmp_path)
    gone = tmp_path / "moved-away.pdf"
    state = _declared(load_pdf, FlowState, source_path=str(gone), read_path=str(frozen), needs_review=False,
                      review_reasons=[])
    assert "Network cabling 120 metres" in state.lines and state.review_reasons == []
    detected = _declared(detect_load, DetectState, source_path=str(gone), read_path=str(frozen), review_reasons=[])
    assert "Patch panels 4 pieces" in detected.lines
    assert _cache_files(tmp_path) == [f"{ocr.cache_key(frozen, 'native')}_p2.json"]


def test_the_flows_keep_the_page_cap(tmp_path, monkeypatch, local_engine, flow_store):
    local_engine.lines = SCANNED
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    assert _invoice_load(three).review_reasons == ["pdf:pages_without_text:1/3"] and local_engine == [2]


def test_a_weak_recognised_page_keeps_its_to_dos_beside_a_page_left_out(tmp_path, local_engine, flow_store):
    local_engine.lines, local_engine.conf = SCANNED, 40
    mixed = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED, BIG)])
    assert _invoice_load(mixed).review_reasons == ["pdf:pages_without_text:1/3", "ocr:low_confidence:0.40",
                                                   "ocr:low_conf_words:1.00"]


def test_the_text_pages_keep_the_text_layers_line_tolerance(tmp_path, local_engine):
    """Two words of a text page 3.5 points apart stay two lines (the text layer's 3 points), while the recognised page
    gets the recognition's tolerance (about 4.3 points here)."""
    local_engine.lines = SCANNED
    mixed = _mixed(tmp_path)
    read = _read(mixed)
    words = [{"text": "alpha", "x0": 50.0, "x1": 80.0, "top": 100.0, "bottom": 110.0},
             {"text": "beta", "x0": 90.0, "x1": 120.0, "top": 103.5, "bottom": 113.5}]
    stub = replace(read, words=[words, []], pages_without_text=[2])
    merged = ocr.read_scanned_pages(stub, mixed)
    assert [ln.text for ln in merged.layout if ln.page == 1] == ["alpha", "beta"]
    assert [ln.text for ln in merged.layout if ln.page == 2] == SCANNED


def test_every_page_reading_recognises_every_scanned_page(tmp_path, monkeypatch, local_engine):
    """The every-page reading (`page_text.read_pages`, a condition document's later pages) lifts the page cap for a text
    document's scans too; the flows keep it."""
    local_engine.lines = SCANNED
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    capped = pdf.read_document(three)
    assert capped.recognised_pages == [2] and capped.pages_without_text == [3]
    every = pdf.read_document(three, every_page=True)
    assert every.recognised_pages == [2, 3] and every.pages_without_text == []


def test_the_page_texts_name_the_recognised_scans_of_a_text_document(tmp_path, local_engine):
    """So a rule check asks a person to confirm a number only text recognition read (`rule_checks`, `ocr_pages`)."""
    from jav.documents import page_text

    local_engine.lines = SCANNED
    pages = page_text.read_pages(_mixed(tmp_path))
    assert pages.source == "pdf" and pages.ocr_pages == frozenset({2})
    assert "Network cabling 120 metres" in pages.pages[2] and "Synthetic Supplier Ltd" in pages.pages[1]
    plain = page_text.read_pages(write_mixed_pdf(tmp_path / "plain.pdf", [("text", COVER)]))
    assert plain.ocr_pages == frozenset()
    marked = page_text.read_pages(_mixed(tmp_path), [r"Network cabling"])  # the recognised scan carries the marking
    assert 2 in marked.skipped and 2 not in marked.pages and marked.ocr_pages == frozenset()


@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Measured Windows reader boundary")
@needs_local_ocr_models
def test_the_extraction_flow_reads_a_scanned_page_with_the_real_local_engine(tmp_path, real_engine_configured_paid,
                                                                             flow_store):
    """The acceptance test of V2: the real local engine, the paid one configured and never asked."""
    state = _invoice_load(_mixed(tmp_path))
    found = set(state.text.split())
    expected = {w for line in SCANNED for w in line.split()}
    assert len(found & expected) >= 0.8 * len(expected), sorted(expected - found)
    assert "Synthetic Supplier Ltd" in state.text and state.ocr_engine == "native"


# --- V3: a weak recognition of the scanned pages asked of Azure for those pages only (a fake service, no network) ------

_REAL_AZURE_CALL = ocr._azure_call
# the lines the fake service reads on every page it answers, unlike the local stand-in's
AZURE_LINES = ["DELIVERY NOTE DN-2026-0042 read by Azure", "Network cabling 120 metres checked",
               "Patch panels 4 pieces checked", "Total weight 18 kg checked"]
AZURE_LINE = AZURE_LINES[1]


def _azure_lines(page: int) -> list[str]:
    """What the fake service reads on `page`: `AZURE_LINES` and a line naming the page."""
    return [*AZURE_LINES, f"Azure read page {page} in full"]


def _azure_page_words(page: int, confidence: float = 0.99) -> list[dict]:
    """The fake service's words of `_azure_lines(page)`, in inches, by default with a high confidence."""
    return [{"content": word, "polygon": [0.5 + 1.2 * j, 1.0 + 0.4 * i, 1.6 + 1.2 * j, 1.0 + 0.4 * i,
                                          1.6 + 1.2 * j, 1.2 + 0.4 * i, 0.5 + 1.2 * j, 1.2 + 0.4 * i],
             "confidence": confidence, "span": {"offset": 0, "length": len(word)}}
            for i, line in enumerate(_azure_lines(page)) for j, word in enumerate(line.split())]


def _page_list(query: str) -> list[int]:
    out: list[int] = []
    for part in query.split(","):
        first, _, last = part.partition("-")
        out += list(range(int(first), int(last or first) + 1))
    return out


class _PagedAzure:
    """The fake service (`tests/azure_fake.py`) answering the pages each analysis asks for, by their own numbers (in
    reverse order, so the answer is matched by number); `drop` leaves pages out of the answer, `extra` adds answered
    pages with these numbers (None: a page without a number), `confidence` is its words' confidence."""

    def __init__(self) -> None:
        from tests.azure_fake import FakeAzure

        self.fake = FakeAzure(polls=[])
        self.asked: list[list[int]] = []
        self.drop: set[int] = set()
        self.extra: list = []
        self.confidence = 0.99
        self.extra_confidence = 0.2  # the extra pages' words: weak, so they would show in the mean if counted
        self.no_confidence = False  # True: the first word of every page comes without a confidence

    def _words(self, n) -> list[dict]:
        words = _azure_page_words(n if isinstance(n, int) else 0,
                                  self.extra_confidence if n in self.extra else self.confidence)
        if self.no_confidence:
            words[0] = {k: v for k, v in words[0].items() if k != "confidence"}
        return words

    def __call__(self, request, timeout=None):
        import urllib.parse

        if request.get_method() == "POST":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
            pages = _page_list(query["pages"][0])
            self.asked.append(pages)
            self.fake.polls[:] = [{"status": "running"}, {"status": "succeeded", "analyzeResult": {
                "apiVersion": "2024-11-30", "modelId": "prebuilt-read", "content": " ".join(AZURE_LINES),
                "pages": [{"pageNumber": n, "angle": 0, "width": 8.27, "height": 11.69, "unit": "inch",
                           "words": self._words(n),
                           "lines": [{"content": line} for line in _azure_lines(n if isinstance(n, int) else 0)]}
                          for n in [*reversed(pages), *self.extra] if n not in self.drop]}}]
        return self.fake(request, timeout)


@pytest.fixture()
def paid_pages(tmp_path, monkeypatch, local_engine, flow_store):
    """The stand-in local engine with weak words (40), the escalation on and no engine forced, this installation's Azure
    endpoint and key, and the fake service; returns it."""
    from unittest.mock import patch

    from jav.documents import azure_di
    from tests.azure_fake import ENDPOINT

    local_engine.lines, local_engine.conf = SCANNED, 40
    monkeypatch.delenv(ocr.ENGINE_ENV)
    monkeypatch.setattr(ocr, "ESCALATION", {"enabled": True, "engine": "azure_di"})
    monkeypatch.setattr(ocr, "_azure_call", _REAL_AZURE_CALL)
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, "test-key-not-real")
    service = _PagedAzure()
    with patch("jav.documents.azure_di._urlopen", service), patch.object(azure_di.time, "sleep"):
        yield service


def _flows_read(path: Path, **kwargs) -> pdf.PdfText:
    """The flows' reading of a text document's scanned pages (`pdf_input.read_source`): with the escalation."""
    return ocr.read_scanned_pages(pdf.read_pdf(path), path, escalate=True, **kwargs)


def _budget(scope: str, usd: str = "0.05"):
    from decimal import Decimal

    from jav.core import calls

    calls.set_budget(scope, "azure_di", Decimal(usd))
    return calls.use_run(budget_scope=scope)


def _rows(sql: str) -> list:
    from jav.core import store

    with store.connect() as c:
        return [tuple(r) for r in c.execute(sql).fetchall()]


def _detect_load(path: Path):
    from jav.flows.flow_detect import DetectState, load_pdf

    return _declared(load_pdf, DetectState, source_path=str(path), read_path=None, review_reasons=[])


@pytest.mark.parametrize("pages, sent", [([3], "3"), ([2, 4, 5, 6], "2,4-6"), ([1, 2, 3], "1-3"), ([2, 4], "2,4")])
def test_a_page_list_is_sent_as_the_services_page_range(pages, sent):
    assert ocr.page_range(pages) == sent


def test_a_weak_scanned_page_is_read_by_azure_for_that_page_only(tmp_path, paid_pages):
    from jav.core.config import AZURE_USD_PER_PAGE

    mixed = _mixed(tmp_path)
    with _budget("run-on"):
        state = _invoice_load(mixed)
    assert paid_pages.asked == [[2]]
    assert [ln.text for ln in state.layout if ln.page == 2] == _azure_lines(2)
    assert [ln.text for ln in state.layout if ln.page == 1] == [ln.text for ln in _read(mixed).layout if ln.page == 1]
    assert state.ocr_engine == "azure_di" and state.ocr_escalated and state.review_reasons == []
    assert state.ocr_escalation["pages"] == [2] and state.ocr_escalation["attempt"]["read"] is True
    assert ocr.escalation_rule(state.ocr_escalation) == {"attempt": True, "text": "escalated", "reasons": []}
    sha = ocr._sha256(mixed)
    (step, request, status, max_cost, cost), = _rows("SELECT step_id, request_hash, status, max_cost_usd, cost_usd"
                                                     " FROM invocations")
    assert step == f"azure_di:ocr:{sha[:16]}_p2" and status == "succeeded"
    assert request == hashlib.sha256(f"{sha}:2".encode("ascii")).hexdigest()  # the request names its pages
    assert Decimal(max_cost) == Decimal(cost) == AZURE_USD_PER_PAGE  # one page reserved and paid
    assert _rows("SELECT provider, cost_usd FROM ledger WHERE provider='azure_di'") == [("azure_di", float(AZURE_USD_PER_PAGE))]
    assert f"{ocr.cache_key(mixed, 'azure_di')}_p2.json" in _cache_files(tmp_path)


def test_the_detection_flow_reuses_the_paid_pages_at_no_cost(tmp_path, paid_pages):
    from jav.core import calls

    mixed = _mixed(tmp_path)
    with _budget("run-on"):
        _invoice_load(mixed)
        state = _detect_load(mixed)
    assert paid_pages.asked == [[2]] and AZURE_LINE in state.lines and state.review_reasons == []
    assert sorted(_rows("SELECT cost_usd, cached FROM ledger WHERE provider='azure_di'")) == [
        (0.0, 1), (float(ocr.AZURE_USD_PER_PAGE), 0)]
    with calls.use_run(budget_scope=None):  # outside a budgeted run the cached pages are read, and nothing is written
        again = _flows_read(mixed)
    assert again.page_recognition["engine"] == "azure_di" and again.page_recognition["cached"]
    assert paid_pages.asked == [[2]]
    assert sorted(_rows("SELECT cost_usd, cached FROM ledger WHERE provider='azure_di'")) == [
        (0.0, 1), (float(ocr.AZURE_USD_PER_PAGE), 0)]


def test_the_answer_is_matched_to_the_pages_by_their_own_numbers(tmp_path, paid_pages):
    five = write_mixed_pdf(tmp_path / "five.pdf", [("text", COVER), ("scan", SCANNED), ("text", COVER),
                                                   ("scan", SCANNED), ("scan", SCANNED)])
    with _budget("run-on"):
        merged = _flows_read(five)
    assert paid_pages.asked == [[2, 4, 5]] and merged.recognised_pages == [2, 4, 5]
    (max_cost, cost, note), = _rows("SELECT max_cost_usd, cost_usd, note FROM invocations")
    assert Decimal(max_cost) == Decimal(cost) == 3 * ocr.AZURE_USD_PER_PAGE and note is None  # three reserved, three paid
    for page in (2, 4, 5):  # each page gets its own page's answer, though the service answered in reverse order
        assert [ln.text for ln in merged.layout if ln.page == page] == _azure_lines(page)
    assert [ln.text for ln in merged.layout if ln.page == 3] == [ln.text for ln in merged.layout if ln.page == 1]


def test_an_answer_missing_a_page_keeps_the_local_words(tmp_path, paid_pages, caplog):
    paid_pages.drop = {3}
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    with _budget("run-on"):
        merged = _flows_read(three)
    assert paid_pages.asked == [[2, 3]] and merged.page_recognition["engine"] == "native"
    assert merged.page_recognition["escalation"]["attempt"] == {"blocked": "unavailable"}
    assert ocr.escalation_review_reasons(merged.page_recognition) == ["ocr:escalation_blocked:unavailable"]
    assert "escalated_from" not in merged.page_recognition and AZURE_LINE not in merged.text
    assert "Azure did not answer pages [3] of three.pdf" in caplog.text
    assert not [f for f in _cache_files(tmp_path) if f.startswith(ocr.cache_key(three, "azure_di"))]


@pytest.mark.parametrize("setup, reason, todo", [
    ("switch off", "off", False), ("small budget", "budget_exceeded", True), ("outside a run", "no_budget", True),
    ("not configured", "not_configured", True), ("service fails", "unavailable", True),
    ("provider off", "switched_off", False)])
def test_a_blocked_escalation_keeps_the_local_words_and_its_reason(tmp_path, monkeypatch, paid_pages, setup, reason,
                                                                   todo):
    from contextlib import nullcontext

    from jav.core import calls, providers
    from jav.documents import azure_di
    from tests.azure_fake import http_error

    run = _budget("run-on")
    if setup == "switch off":  # a run without an Azure budget: the recipe switch is off
        run = calls.use_run(budget_scope="run-off")
    elif setup == "small budget":
        run = _budget("run-small", "0.000001")
    elif setup == "outside a run":
        run = nullcontext()
    elif setup == "not configured":
        monkeypatch.delenv(azure_di.KEY_ENV)
    elif setup == "service fails":
        paid_pages.fake.post = [http_error(400)]
    else:
        monkeypatch.setattr(providers, "enabled", lambda name: name != "azure_di")
    mixed = _mixed(tmp_path)
    with run:
        state = _invoice_load(mixed)
    assert paid_pages.asked == ([[2]] if setup == "service fails" else [])  # only a refused start reached it
    assert "Network cabling 120 metres" in state.lines and state.ocr_engine == "native" and not state.ocr_escalated
    assert state.ocr_escalation["attempt"] == {"blocked": reason}
    weak = ["ocr:low_confidence:0.40", "ocr:low_conf_words:1.00"]
    assert state.review_reasons == weak + ([f"ocr:escalation_blocked:{reason}"] if todo else [])


def test_detection_raises_and_keeps_a_blocked_escalation(tmp_path, paid_pages):
    from jav.ai.detect import DetectResult
    from jav.core import store
    from jav.flows.flow_detect import save

    mixed = _mixed(tmp_path)
    with _budget("run-small", "0.000001"):
        state = _detect_load(mixed)
    assert state.review_reasons == ["ocr:escalation_blocked:budget_exceeded"]
    assert state.ocr_escalation["attempt"] == {"blocked": "budget_exceeded"}
    result = DetectResult.model_construct(doc_type="invoice_hu", confidence=0.99, issuer_hu=0.9, probabilities={},
                                          language="hu", parent=None, parent_prob=None)
    from jav.flows.flow_detect import DetectState

    full = DetectState(source_path=str(mixed), **state.model_dump(exclude={"source_path"}))
    save(full.model_copy(update={"doc_id": "d3", "run_id": "r1", "text_source": "pdf", "result": result,
                                 "uncertain": False}))
    assert [r["reason"] for r in store.review_open_reasons("document", "d3")] == ["ocr:escalation_blocked:budget_exceeded"]


@pytest.mark.parametrize("change", ["strong local words", "escalation off", "engine forced"])
def test_azure_is_not_asked_when_the_rule_does_not_ask_it(tmp_path, monkeypatch, paid_pages, local_engine, change):
    if change == "strong local words":
        local_engine.conf = 96  # mean 0.96, no weak word: over the escalation's thresholds
    elif change == "escalation off":
        monkeypatch.setattr(ocr, "ESCALATION", {"enabled": False, "engine": "azure_di"})
    elif change == "engine forced":  # a measurement's engine
        monkeypatch.setenv(ocr.ENGINE_ENV, "native")
    mixed = _mixed(tmp_path)
    with _budget("run-on"):
        merged = _flows_read(mixed)
    assert not paid_pages.fake.post_requests and merged.page_recognition["engine"] == "native"
    assert merged.page_recognition["escalation"]["attempt"] is None


@pytest.mark.parametrize("every_page", [False, True])
def test_the_documents_reader_never_escalates(tmp_path, paid_pages, every_page):
    """The evals' and the every-page reading's reader stays local, as for a whole scan, even in a budgeted run."""
    with _budget("run-on"):
        merged = pdf.read_document(_mixed(tmp_path), every_page=every_page)
    assert not paid_pages.fake.post_requests and merged.page_recognition["engine"] == "native"
    assert "escalation" not in merged.page_recognition and merged.recognised_pages == [2]


@pytest.mark.parametrize("cap", [300, 12, 1])
def test_an_escalation_with_a_page_cap_of_its_own_is_refused(tmp_path, paid_pages, cap):
    """Larger, equal to or smaller than the regular cap (12): the escalation reads within the regular cap only."""
    with pytest.raises(ocr.EscalationOverPageCap, match="within the regular page cap"):
        ocr.read_scanned_pages(_read(_mixed(tmp_path)), _mixed(tmp_path), max_pages=cap, escalate=True)
    assert not paid_pages.asked


def test_without_a_local_engine_azure_reads_the_scanned_pages(tmp_path, monkeypatch, paid_pages):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    mixed = _mixed(tmp_path)
    with _budget("run-on"):
        state = _invoice_load(mixed)
    assert paid_pages.asked == [[2]] and state.ocr_engine == "azure_di" and state.ocr_escalated
    assert AZURE_LINE in state.lines and state.review_reasons == []
    assert state.ocr_escalation["first"] == {"engine": None, "mean_conf": None, "low_conf_ratio": None}
    from jav.core import calls

    other = write_mixed_pdf(tmp_path / "other.pdf", [("text", COVER[:3]), ("scan", SCANNED)])  # nothing cached for it
    with calls.use_run(budget_scope="run-off"):  # no Azure budget: the missing engine stands, as before V3
        blocked = _invoice_load(other)
    assert blocked.review_reasons == ["pdf:pages_without_text:1/2", "ocr:unavailable:NoOcrEngine"]


def test_a_paid_recognition_that_cannot_be_cached_stands(tmp_path, monkeypatch, paid_pages, caplog):
    real_write = ocr.jsonfile.write_atomic

    def write(path, data):
        if ocr.cache_key(Path(mixed), "azure_di") in Path(path).name:
            raise OSError("the disk is full")
        return real_write(path, data)

    mixed = _mixed(tmp_path)
    monkeypatch.setattr(ocr.jsonfile, "write_atomic", write)
    with _budget("run-on"):
        merged = _flows_read(mixed)
    assert merged.page_recognition["engine"] == "azure_di" and AZURE_LINE in merged.text
    assert "the Azure recognition of pages [2] of mixed.pdf was not cached" in caplog.text


def test_a_page_left_out_stays_unread_beside_the_paid_pages(tmp_path, paid_pages):
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED, BIG)])
    with _budget("run-on"):
        state = _invoice_load(three)
    assert paid_pages.asked == [[2]] and state.ocr_engine == "azure_di"  # the page over the pixel limit is not sent
    assert state.review_reasons == ["pdf:pages_without_text:1/3"]


def test_a_page_without_usable_text_keeps_both_to_dos_when_the_escalation_is_blocked(tmp_path, paid_pages,
                                                                                      local_engine):
    local_engine.lines = None  # the stand-in reads "PAGE2 seen": no usable text
    with _budget("run-small", "0.000001"):
        state = _invoice_load(_mixed(tmp_path))
    assert state.review_reasons == ["pdf:pages_without_text:1/2", "ocr:escalation_blocked:budget_exceeded"]


def test_a_cache_entry_of_another_engine_is_not_taken_for_the_paid_pages(tmp_path, paid_pages, caplog):
    """The key names the engine by its version line; an entry another engine wrote under it is refused all the same."""
    mixed = _mixed(tmp_path)
    (tmp_path / "cache").mkdir()
    entry = {"pages": {"2": []}, "too_large": [], "signals": {"mean_conf": 0.4, "low_conf_ratio": 0.5}, "engine": "native",
             "engine_version": "azure_di prebuilt-read"}  # usable but for its engine
    (tmp_path / "cache" / f"{ocr.cache_key(mixed, 'azure_di')}_p2.json").write_text(json.dumps(entry), encoding="utf-8")
    with _budget("run-on"):
        got = ocr.azure_recognise_pages(mixed, [2])
    assert paid_pages.asked == [[2]] and got.engine == "azure_di" and not got.cached
    assert "an unusable cache entry is recognised again" in caplog.text


def test_without_a_local_engine_azure_reads_no_more_pages_than_the_cap(tmp_path, monkeypatch, paid_pages, caplog):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    ocr.engine.cache_clear()
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    with _budget("run-on"):
        state = _invoice_load(three)
    assert paid_pages.asked == [[2]] and state.ocr_engine == "azure_di"
    assert state.review_reasons == ["pdf:pages_without_text:1/3"]  # page 3, past the cap, stays unread
    assert "three.pdf: pages [3] are past the 1 pages recognised" in caplog.text


def test_a_reading_without_the_cache_neither_reads_nor_writes_the_paid_pages_entry(tmp_path, paid_pages):
    mixed = _mixed(tmp_path)
    with _budget("run-a"):
        _flows_read(mixed, use_cache=False)
    assert paid_pages.asked == [[2]] and _cache_files(tmp_path) == []  # nothing kept, the local pages' entry neither
    with _budget("run-b"):
        _flows_read(mixed)  # writes the entries
    with _budget("run-c"):
        again = _flows_read(mixed, use_cache=False)
    assert paid_pages.asked == [[2], [2], [2]] and not again.page_recognition["cached"]  # the entry was not read


def test_a_paid_answer_weaker_than_the_local_words_does_not_replace_them(tmp_path, paid_pages, local_engine):
    """The local words are weak by the escalation's threshold (0.80 < 0.93), yet better than the paid answer (0.50)."""
    local_engine.conf, paid_pages.confidence = 80, 0.5
    with _budget("run-on"):
        state = _invoice_load(_mixed(tmp_path))
    assert paid_pages.asked == [[2]] and "Network cabling 120 metres" in state.lines
    assert state.ocr_engine == "native" and not state.ocr_escalated and state.review_reasons == []
    assert state.ocr_escalation["attempt"] == {"read": True, "mean_conf": 0.5}
    assert ocr.escalation_rule(state.ocr_escalation)["text"] == "local"
    assert _rows("SELECT cost_usd FROM ledger WHERE provider='azure_di'") == [(float(ocr.AZURE_USD_PER_PAGE),)]  # paid


def test_a_local_file_error_of_the_paid_pages_keeps_the_local_words(tmp_path, monkeypatch, paid_pages, caplog):
    def vanished(path):
        raise FileNotFoundError(2, "No such file", str(path))

    monkeypatch.setattr(ocr, "azure_ready", vanished)
    with _budget("run-on"):
        state = _invoice_load(_mixed(tmp_path))
    assert not paid_pages.asked and "Network cabling 120 metres" in state.lines
    assert state.ocr_escalation["attempt"] == {"blocked": "unavailable"}
    assert state.review_reasons == ["ocr:low_confidence:0.40", "ocr:low_conf_words:1.00",
                                    "ocr:escalation_blocked:unavailable"]
    assert "OCR escalation of pages [2] of mixed.pdf unavailable: FileNotFoundError" in caplog.text


def test_an_empty_page_list_is_a_named_error_before_anything_is_sent(tmp_path, paid_pages):
    with _budget("run-on"), pytest.raises(ocr.NoPageListed):
        ocr.azure_recognise_pages(_mixed(tmp_path), [])
    assert not paid_pages.asked and _rows("SELECT COUNT(*) FROM invocations") == [(0,)]


@pytest.mark.parametrize("extra", [[9], [None]])
def test_an_answered_page_not_asked_or_without_a_number_is_ignored(tmp_path, paid_pages, extra):
    paid_pages.extra = extra
    with _budget("run-on"):
        merged = _flows_read(_mixed(tmp_path))
    assert merged.recognised_pages == [2] and merged.page_recognition["engine"] == "azure_di"
    assert merged.page_recognition["mean_conf"] == 0.99  # the asked page's words only
    assert [ln.text for ln in merged.layout if ln.page == 2] == _azure_lines(2)
    assert not any(ln.text == _azure_lines(0)[-1] or ln.page > 2 for ln in merged.layout)


@pytest.mark.parametrize("number", ["two", 0, -1, True, 2.0])
def test_an_answered_page_number_that_is_no_number_is_an_uncertain_outcome(tmp_path, paid_pages, caplog, number):
    """`True` would be page 1 to a plain number check, so its document's scan is page 1."""
    paid_pages.extra = [number]
    first_scan = write_mixed_pdf(tmp_path / "first.pdf", [("scan", SCANNED), ("text", COVER)])
    with _budget("run-on"):
        state = _invoice_load(first_scan if number is True else _mixed(tmp_path))
    assert state.ocr_escalation["attempt"] == {"blocked": "unavailable"} and state.ocr_engine == "native"
    assert "ocr:escalation_blocked:unavailable" in state.review_reasons
    assert "after the analysis was accepted" in caplog.text  # billed, its outcome unknown: never sent again by itself


@pytest.mark.parametrize("block, reason", [("small budget", "budget_exceeded"), ("not configured", "not_configured")])
def test_without_a_local_engine_a_blocked_escalation_names_its_reason_and_the_engines_error(
        tmp_path, monkeypatch, paid_pages, caplog, block, reason):
    from jav.documents import azure_di

    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    if block == "not configured":
        monkeypatch.delenv(azure_di.KEY_ENV)
    with _budget("run-small" if block == "small budget" else "run-on", "0.000001" if block == "small budget" else "0.05"):
        state = _invoice_load(_mixed(tmp_path))
    assert state.review_reasons == ["pdf:pages_without_text:1/2", "ocr:unavailable:NoOcrEngine"]
    assert f"Azure could not stand in for pages [2] of mixed.pdf: {{'blocked': '{reason}'}}" in caplog.text
    assert "the native tesseract is not installed" in caplog.text  # the engine's own error, with its install hint


def test_without_a_local_engine_the_pages_azure_answered_go_on(tmp_path, monkeypatch, paid_pages):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    paid_pages.drop = {3}
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    with _budget("run-on"):
        state = _invoice_load(three)
    assert paid_pages.asked == [[2, 3]] and state.ocr_engine == "azure_di" and state.ocr_escalated
    assert [ln.text for ln in state.layout if ln.page == 2] == _azure_lines(2)
    assert state.review_reasons == ["pdf:pages_without_text:1/3"]  # page 3, not answered, stays unread
    assert ocr.escalation_rule(state.ocr_escalation)["text"] == "escalated"


def test_without_a_local_engine_an_answer_with_no_page_asked_leaves_the_engines_to_do(tmp_path, monkeypatch, paid_pages,
                                                                                       caplog):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    ocr.engine.cache_clear()
    paid_pages.drop, paid_pages.extra = {2}, [9]  # an answer with pages, none of them asked (an empty one is uncertain)
    with _budget("run-on"):
        state = _invoice_load(_mixed(tmp_path))
    assert paid_pages.asked == [[2]] and state.ocr_engine is None and not state.ocr_escalated
    assert state.review_reasons == ["pdf:pages_without_text:1/2", "ocr:unavailable:NoOcrEngine"]
    assert "Azure could not stand in for pages [2] of mixed.pdf: {'read': False" in caplog.text


def test_a_partial_paid_answer_beside_local_words_is_a_to_do_of_the_flow(tmp_path, paid_pages, local_engine):
    """The local words are weak only by the escalation's threshold (0.85), so without the block nothing would say it."""
    local_engine.conf = 85
    paid_pages.drop = {3}
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    with _budget("run-on"):
        state = _invoice_load(three)
    assert state.ocr_engine == "native" and state.review_reasons == ["ocr:escalation_blocked:unavailable"]
    # billed for the page it answered, as a whole document is
    assert _rows("SELECT cost_usd FROM ledger WHERE provider='azure_di'") == [(float(ocr.AZURE_USD_PER_PAGE),)]


@pytest.mark.parametrize("later", ["a run without an Azure budget", "outside a run"])
def test_paid_pages_read_before_count_where_azure_may_not_be_asked(tmp_path, paid_pages, later):
    """An earlier paid answer of the same page list is read from the cache before the checks that would block a new
    call: a run whose recipe switch is off, or a reading outside any run, still takes it, at no cost."""
    from contextlib import nullcontext

    from jav.core import calls

    mixed = _mixed(tmp_path)
    with _budget("run-on"):
        _flows_read(mixed)
    with calls.use_run(budget_scope="run-off") if later == "a run without an Azure budget" else nullcontext():
        again = _flows_read(mixed)
    assert paid_pages.asked == [[2]] and again.page_recognition["engine"] == "azure_di"
    assert again.page_recognition["cached"] and "escalation_blocked" not in again.page_recognition
    assert [ln.text for ln in again.layout if ln.page == 2] == _azure_lines(2)


def test_a_paid_word_without_a_confidence_stays_out_of_the_mean(tmp_path, paid_pages):
    paid_pages.no_confidence = True  # the first word of every answered page comes without a confidence
    with _budget("run-on"):
        merged = _flows_read(_mixed(tmp_path))
    assert merged.page_recognition["engine"] == "azure_di" and merged.page_recognition["mean_conf"] == 0.99
    assert [ln.text for ln in merged.layout if ln.page == 2] == _azure_lines(2)  # the word itself is kept


def test_the_paid_page_list_counts_each_page_once_in_order(tmp_path, paid_pages):
    with _budget("run-on"):
        got = ocr.azure_recognise_pages(_mixed(tmp_path), [2, 2])
    assert paid_pages.asked == [[2]] and list(got.pages) == [2]
    (max_cost,), = _rows("SELECT max_cost_usd FROM invocations")
    assert Decimal(max_cost) == ocr.AZURE_USD_PER_PAGE  # one page reserved
    five = write_mixed_pdf(tmp_path / "five.pdf", [("text", COVER), ("scan", SCANNED), ("text", COVER),
                                                   ("scan", SCANNED), ("scan", SCANNED)])
    with _budget("run-two"):
        ocr.azure_recognise_pages(five, [5, 2, 4, 2])
    assert paid_pages.asked[-1] == [2, 4, 5]  # sent as "2,4-5"


# --- V4: the document recipe's native reader reads the scanned pages detection named ------------------------------

_FAKE_TSV = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
             "5\t1\t1\t1\t1\t1\t40\t60\t220\t42\t95\tSYNTHETIC\n")


class _ReaderOCR:
    """The native reader's local engine, a stand-in: every raster reads "SYNTHETIC"; counts the rasters recognised."""
    fingerprint = "a" * 64

    def __init__(self):
        self.calls = 0

    def recognise(self, png, limits, *, timeout):
        self.calls += 1
        return _FAKE_TSV


@pytest.fixture()
def reader_ocr(tmp_path, monkeypatch):
    from jav.core import store
    from jav.documents.readers import visual_ocr

    engine = _ReaderOCR()
    monkeypatch.setattr(visual_ocr.LocalOCR, "discover", lambda: engine)
    with store.use_store(tmp_path / "native.sqlite"):
        yield engine


def _letterhead(tmp_path: Path) -> Path:
    """A text page, a scan, and a text page with a logo (words and a small picture: not a scan)."""
    return write_mixed_pdf(tmp_path / "letterhead.pdf", [("text", COVER), ("scan", SCANNED), ("logo", COVER)])


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prepare(path: Path, **kwargs):
    from jav.documents import native_results

    ref = native_results.prepare_reading(path, original_name=path.name, expected_sha256=_sha(path), **kwargs)
    return ref, native_results.load_reading(ref.reading_id).bundle.results[0]


def _page_elements(result, page: int) -> list:
    return [e for e in result.elements if getattr(e.locator, "page", None) == page]


def test_the_letterhead_page_is_no_scan_by_the_pdf_readers_rule(tmp_path):
    """The test material: only page 2 is a scan; page 3's logo covers far less than a scan's share."""
    read = _read(_letterhead(tmp_path))
    assert read.has_text_layer and read.pages_without_text == [2]
    assert 0 < read.page_image_shares[2] < pdf.min_scan_image_share()


def test_the_native_reader_rasterises_only_the_named_visual_pages(tmp_path):
    from jav.documents.readers import native
    from jav.documents.readers.limits import DEFAULT_LIMITS

    data = _letterhead(tmp_path).read_bytes()

    def rastered(**kwargs) -> list[int]:
        return sorted(r["page"] for r in native.read(data, "letterhead.pdf", DEFAULT_LIMITS, **kwargs).get("rasters", []))

    assert rastered() == []
    assert rastered(recognise=True) == [2, 3]  # a whole document's OCR: every visual page, the logo page too
    assert rastered(recognise_pages=(2,)) == [2]
    assert rastered(recognise_pages=(1, 2)) == [2]  # a page with words and no picture is no visual page
    unread = native.read(data, "letterhead.pdf", DEFAULT_LIMITS, recognise_pages=(2,))
    needs = {i["element_id"] for i in unread["issues"] if i["code"] == "needs_ocr"}
    assert len(needs) == 2  # both visual pages stay unread elements until the recognition reads one


def test_a_mixed_pdfs_scanned_page_is_read_by_the_readers_local_ocr(tmp_path, reader_ocr):
    ref, result = _prepare(_letterhead(tmp_path), ocr_pages=[2])
    assert reader_ocr.calls == 1  # page 2 only: the logo page is not recognised
    assert result.attempt.models_sha256 == reader_ocr.fingerprint
    assert any(e.text == "SYNTHETIC" for e in _page_elements(result, 2))
    assert not any(e.text == "SYNTHETIC" for e in _page_elements(result, 3))
    assert any(e.text and "Synthetic Supplier" in e.text for e in _page_elements(result, 1))  # the text layer stays
    needs = [i for i in result.issues if i.code == "needs_ocr"]
    assert [next(e for e in result.elements if e.element_id == i.element_id).locator.page for i in needs] == [3]
    # the recognition has no filesystem or network isolation, so the reading stays partial, as a whole scan's (120)
    assert ref.reading.status == "partial" and "protection_unavailable" in {i.code for i in result.issues}


def test_without_a_local_engine_the_named_page_stays_unread_with_the_reason(tmp_path, monkeypatch, caplog):
    from jav.core import store
    from jav.documents.readers import visual_ocr
    from jav.documents.readers.limits import ReadFailure
    from jav.documents.readers.pipeline import digest

    def missing():
        raise ReadFailure("unsupported", "unsupported", "Local OCR is not installed")

    monkeypatch.setattr(visual_ocr.LocalOCR, "discover", missing)
    with store.use_store(tmp_path / "native.sqlite"):
        _, result = _prepare(_letterhead(tmp_path), ocr_pages=[2])
    page_two = {e.element_id for e in _page_elements(result, 2)}
    reasons = [i.message for i in result.issues if i.code == "needs_ocr" and i.element_id in page_two]
    assert "Local OCR is not installed" in reasons
    assert not any(e.text == "SYNTHETIC" for e in result.elements)
    assert result.attempt.models_sha256 == digest(b"ocr-unavailable")
    assert "the reader's local OCR is unavailable (ReadFailure: Local OCR is not installed)" in caplog.text


def test_a_page_reading_has_its_own_identity_and_a_plain_reading_keeps_its_old_one(tmp_path, reader_ocr):
    from jav.documents.readers import pipeline
    from jav.documents.readers.limits import DEFAULT_LIMITS
    from jav.documents.readers.pipeline import digest, json_bytes

    letterhead = _letterhead(tmp_path)
    plain, _ = _prepare(letterhead)
    empty, _ = _prepare(letterhead, ocr_pages=[])
    old_key = digest(json_bytes({"source": _sha(letterhead), "name": "letterhead.pdf",
                                 "reader": pipeline.implementation_version(),
                                 "limits": DEFAULT_LIMITS.model_dump(mode="json")}))
    assert plain.reading_id == empty.reading_id == "reading:" + old_key
    paged, _ = _prepare(letterhead, ocr_pages=[2])
    again, _ = _prepare(letterhead, ocr_pages=[2, 2])
    other, _ = _prepare(letterhead, ocr_pages=[2, 3])
    turned, _ = _prepare(letterhead, ocr_pages=[3, 2])
    assert paged.reading_id == again.reading_id and turned.reading_id == other.reading_id
    assert len({plain.reading_id, paged.reading_id, other.reading_id}) == 3
    assert reader_ocr.calls == 1 + 2  # the same pages are read once; the logo page is a visual page when named


def test_the_page_list_is_part_of_the_readers_configuration(tmp_path, reader_ocr):
    from jav.documents.readers import pipeline

    letterhead = _letterhead(tmp_path)

    def config(**kwargs) -> str:
        return pipeline.read_files([letterhead], **kwargs).bundle.results[0].attempt.config_sha256

    assert len({config(), config(ocr=True), config(ocr_pages=(2,)), config(ocr_pages=(2, 3))}) == 4


def test_a_page_list_excludes_a_whole_documents_ocr(tmp_path, reader_ocr):
    """284 (W2): a taken-over recognition no longer excludes a page list: it reads the named pages
    (`tests/test_native_azure_pages_284.py`)."""
    from jav.documents.readers import pipeline

    letterhead = _letterhead(tmp_path)
    with pytest.raises(pipeline.PageListError, match="scanned pages are read without"):
        _prepare(letterhead, ocr_pages=[2], ocr=True)
    with pytest.raises(pipeline.PageListError, match="page list excludes"):
        pipeline.read_files([letterhead], ocr_pages=(2,), ocr=True)
    assert reader_ocr.calls == 0


def _named(path: Path) -> list[int]:
    from jav.flows.flow_detect import DetectState, load_pdf

    return _declared(load_pdf, DetectState, source_path=str(path), read_path=None, review_reasons=[]).scanned_pages


def test_detection_names_a_text_documents_scanned_pages(tmp_path, local_engine, flow_store):
    local_engine.lines = SCANNED
    assert _named(_letterhead(tmp_path)) == [2]  # recognised; the logo page is no scan
    two_scans = write_mixed_pdf(tmp_path / "two.pdf", [("scan", ["x"]), ("text", COVER), ("stamped", ["SIGNED", *SCANNED])])
    assert _named(two_scans) == [1, 3]  # a stamped scan too
    assert _named(write_mixed_pdf(tmp_path / "text.pdf", [("text", COVER)])) == []
    assert _named(write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED)])) == []  # a whole scan: `native_ocr`


def test_detection_names_a_recognised_scan_and_one_past_the_cap_together(tmp_path, monkeypatch, local_engine,
                                                                           flow_store):
    local_engine.lines = SCANNED
    monkeypatch.setitem(ocr._CFG, "max_pages", 1)
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", SCANNED)])
    read = ocr.read_scanned_pages(_read(three), three)
    assert read.recognised_pages == [2] and read.pages_without_text == [3] and _named(three) == [2, 3]


def test_detection_names_the_scanned_pages_it_could_not_read_too(tmp_path, monkeypatch, local_engine, flow_store):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)  # no local engine, and no Azure budget: nothing is read
    ocr.engine.cache_clear()
    mixed = _mixed(tmp_path)
    assert _read(mixed).pages_without_text == [2] and _named(mixed) == [2]


def test_detection_names_the_scanned_pages_in_page_order(tmp_path, local_engine, flow_store):
    """Pages 2 and 9: a set of them iterates 9 before 2, so only a sort gives the page order."""
    pages = [("text", COVER)] * 10
    pages[1], pages[8] = ("scan", SCANNED), ("scan", SCANNED)
    assert list({2, 9}) == [9, 2] and _named(write_mixed_pdf(tmp_path / "ten.pdf", pages)) == [2, 9]


@pytest.mark.parametrize("text_source, pages, expected", [
    ("pdf", [3, 2], [2, 3]), ("pdf", [], None), ("ocr", [2], None),
])
def test_the_handover_names_a_text_documents_scanned_pages_only(text_source, pages, expected):
    from jav.runtime import worker

    detect = {"final_status": "done", "text_source": text_source, "result": {"doc_type": "unknown"}, "detail": None,
              "detail_reasons": [], "scanned_pages": pages}
    params = worker.native_fallback({"unknown_documents": "facts", "jev": "on", "arm": "S"},
                                    {"kind": "document", "source_path": "C:/synthetic/letterhead.pdf"}, detect)
    assert params.get("native_ocr_pages") == expected
    assert params["native_ocr"] is (text_source == "ocr")


@pytest.mark.parametrize("given, expected", [({"native_ocr_pages": [2, 3]}, [2, 3]), ({}, [])])
def test_the_continuing_stage_hands_the_pages_to_the_native_graph(monkeypatch, given, expected):
    from jav.flows import flow_native
    from jav.runtime import worker

    seen = {}

    def build_app(**kwargs):
        seen.update(kwargs)
        return "app"

    monkeypatch.setattr(flow_native, "build_app", build_app)
    worker._build({"flow": "native"}, {"arm": "G", "jev": "on", **given}, "C:/synthetic/letterhead.pdf", "graph-1", None,
                  run_id="run-1", item={"item_id": "a" * 64, "sha256": "a" * 64}, recipe_hash="b" * 16)
    assert seen["ocr_pages"] == expected and seen["ocr"] is False


def test_the_native_graph_reads_the_named_pages(tmp_path, monkeypatch):
    from jav.core import store
    from jav.documents import native_results
    from jav.flows import flow_native

    asked = []

    def prepare(read_path, **kwargs):
        asked.append((kwargs.get("ocr"), kwargs.get("ocr_pages")))
        raise RuntimeError("stop after the reading request")

    monkeypatch.setattr(native_results, "prepare_reading", prepare)
    with store.use_store(tmp_path / "native.sqlite"):
        for n, pages in enumerate((None, [2, 3])):
            app = flow_native.build_app(work_run_id="r", item_id="i", graph_id=f"g{n}", source_path="C:/s/letterhead.pdf",
                                        read_path="C:/s/letterhead.pdf", original_name="letterhead.pdf",
                                        expected_sha256="a" * 64, recipe_hash="b" * 16, engine="gpt", ocr_pages=pages)
            with pytest.raises(RuntimeError):
                app.run(halt_after=flow_native.TERMINALS)
    assert asked == [(False, []), (False, [2, 3])]


def test_a_page_list_names_the_pages_of_one_document(tmp_path, reader_ocr):
    from jav.documents.readers import pipeline

    folder = tmp_path / "two"
    folder.mkdir()
    first, second = _letterhead(folder), write_mixed_pdf(folder / "other.pdf", [("scan", SCANNED), ("text", COVER)])
    for given in ([first, second], [folder]):
        with pytest.raises(pipeline.PageListError, match="pages of one document"):
            pipeline.read_files(given, ocr_pages=(2,))
    assert reader_ocr.calls == 0


def test_an_email_with_an_attached_pdf_takes_no_page_list(tmp_path, reader_ocr):
    """A page list names a PDF's pages: an email's attached PDF is not read by it (the root's list), and the email is
    refused one; without a list the attachment's visual pages stay unread."""
    from email.message import EmailMessage

    from jav.documents.readers import pipeline

    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = "a@example.invalid", "b@example.invalid", "Synthetic"
    message.set_content("The delivery note is attached.")
    message.add_attachment(_letterhead(tmp_path).read_bytes(), maintype="application", subtype="pdf",
                           filename="letterhead.pdf")
    mail = tmp_path / "message.eml"
    mail.write_bytes(message.as_bytes())
    with pytest.raises(pipeline.PageListError, match="names a PDF's pages"):
        pipeline.read_files([mail], ocr_pages=(2,))
    results = pipeline.read_files([mail]).bundle.results
    assert reader_ocr.calls == 0 and not any(e.text == "SYNTHETIC" for r in results for e in r.elements)
    attached = next(r for r in results if r.attempt.parser_name == "native-pdf")
    assert len([i for i in attached.issues if i.code == "needs_ocr"]) == 2  # both visual pages stay unread


def test_three_named_a4_pages_are_each_within_the_readers_pixel_limit(tmp_path, reader_ocr):
    """284 (W3): three scanned A4 pages are 26 MP at 300 dpi, over the reading's 20 MP together but each within it on
    its own, so all three are recognised (before 284 the third stayed unread)."""
    three = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", ["SECOND SCAN"]),
                                                     ("scan", ["THIRD SCAN"])])
    ref, result = _prepare(three, ocr_pages=[2, 3, 4])
    assert reader_ocr.calls == 3 and ref.reading.status == "partial"  # partial: the local OCR's isolation (120)
    assert any(e.text and "Synthetic Supplier" in e.text for e in _page_elements(result, 1))
    assert [p for p in (2, 3, 4) if any(e.text == "SYNTHETIC" for e in _page_elements(result, p))] == [2, 3, 4]
    assert "resource_limit" not in {i.code for i in result.issues}


def test_a_named_page_too_large_for_the_reader_alone_leaves_the_text_read(tmp_path, reader_ocr):
    big = write_mixed_pdf(tmp_path / "big.pdf", [("text", COVER), ("scan", SCANNED, BIG)])
    ref, result = _prepare(big, ocr_pages=[2])
    assert reader_ocr.calls == 0 and ref.reading.status == "partial"
    assert any(e.text and "Synthetic Supplier" in e.text for e in _page_elements(result, 1))
    assert "PDF page 2 was not recognised: PDF raster pixel limit exceeded" in {i.message for i in result.issues}


def test_a_whole_scan_with_a_page_over_the_readers_pixel_limit_still_fails_its_reading(tmp_path, reader_ocr):
    """284 (W3): a whole scan of three A4 pages is rasterised page by page; one page over the pixel limit on its own
    still fails a whole scan's reading (it has nothing else to read)."""
    from jav.documents.readers import native
    from jav.documents.readers.limits import DEFAULT_LIMITS, ReadFailure

    data = write_mixed_pdf(tmp_path / "scans.pdf", [("scan", SCANNED), ("scan", ["B"]), ("scan", ["C"])]).read_bytes()
    assert [r["page"] for r in native.read(data, "scans.pdf", DEFAULT_LIMITS, recognise=True)["rasters"]] == [1, 2, 3]
    big = write_mixed_pdf(tmp_path / "big.pdf", [("scan", SCANNED), ("scan", ["B"], BIG)]).read_bytes()
    with pytest.raises(ReadFailure, match="PDF raster pixel limit exceeded"):
        native.read(big, "big.pdf", DEFAULT_LIMITS, recognise=True)


def test_a_reading_made_without_the_local_engine_is_read_again_once_it_is_there(tmp_path, monkeypatch):
    from jav.core import store
    from jav.documents.readers import visual_ocr
    from jav.documents.readers.limits import ReadFailure

    engine = _ReaderOCR()

    def missing():
        raise ReadFailure("unsupported", "needs_ocr", "Local Tesseract is not installed")

    letterhead = _letterhead(tmp_path)
    with store.use_store(tmp_path / "native.sqlite"):
        monkeypatch.setattr(visual_ocr.LocalOCR, "discover", missing)
        without, first = _prepare(letterhead, ocr_pages=[2])
        monkeypatch.setattr(visual_ocr.LocalOCR, "discover", lambda: engine)
        found, second = _prepare(letterhead, ocr_pages=[2])
        again, _ = _prepare(letterhead, ocr_pages=[2])
    assert without.reading_id != found.reading_id == again.reading_id and engine.calls == 1
    assert not any(e.text == "SYNTHETIC" for e in first.elements)
    assert any(e.text == "SYNTHETIC" for e in _page_elements(second, 2))


def test_a_whole_scans_ocr_reading_names_its_engine_too(tmp_path, monkeypatch):
    from jav.core import store
    from jav.documents.readers import visual_ocr

    scan = write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED)])
    first, other = _ReaderOCR(), _ReaderOCR()
    other.fingerprint = "c" * 64
    with store.use_store(tmp_path / "native.sqlite"):
        monkeypatch.setattr(visual_ocr.LocalOCR, "discover", lambda: first)
        one, _ = _prepare(scan, ocr=True)
        monkeypatch.setattr(visual_ocr.LocalOCR, "discover", lambda: other)
        two, _ = _prepare(scan, ocr=True)
    assert one.reading_id != two.reading_id and (first.calls, other.calls) == (1, 1)


@pytest.mark.parametrize("pages", [[0, 2], [-1]])
def test_a_page_number_below_one_is_refused(tmp_path, reader_ocr, pages):
    from jav.documents.readers import pipeline

    letterhead = _letterhead(tmp_path)
    with pytest.raises(pipeline.PageListError, match="starts at 1"):
        _prepare(letterhead, ocr_pages=pages)
    with pytest.raises(pipeline.PageListError, match="starts at 1"):
        pipeline.read_files([letterhead], ocr_pages=tuple(pages))
    assert reader_ocr.calls == 0


def test_a_named_page_the_pdf_does_not_have_is_an_issue_of_the_reading(tmp_path, reader_ocr):
    ref, result = _prepare(_letterhead(tmp_path), ocr_pages=[2, 7])
    assert reader_ocr.calls == 1 and any(e.text == "SYNTHETIC" for e in _page_elements(result, 2))
    assert "PDF page 7 was named for recognition, but the PDF has 3 pages" in {i.message for i in result.issues}


def test_a_named_pages_raster_leaves_room_for_the_pdfs_own_bytes_in_the_delivery_bound(tmp_path, reader_ocr):
    """The raster fits the reading's byte limit alone, but not with the PDF's own bytes, which the delivery counts:
    the page stays unread, and the text PDF is read."""
    from jav.documents.readers import native, pipeline
    from jav.documents.readers.limits import DEFAULT_LIMITS

    letterhead = _letterhead(tmp_path)
    source = letterhead.read_bytes()
    alone = native.read(source, "letterhead.pdf", DEFAULT_LIMITS, recognise_pages=(2,))["rasters"]
    raster_bytes = sum(r["byte_size"] for r in alone)
    tight = DEFAULT_LIMITS.model_copy(update={"expanded_bytes": raster_bytes + len(source) - 1})
    assert raster_bytes <= tight.expanded_bytes < raster_bytes + len(source)
    result = pipeline.read_files([letterhead], limits=tight, ocr_pages=(2,)).bundle.results[0]
    assert reader_ocr.calls == 0 and result.status == "partial"
    assert any(e.text and "Synthetic Supplier" in e.text for e in _page_elements(result, 1))
    assert "PDF page 2 was not recognised: Combined raster byte limit exceeded" in {i.message for i in result.issues}


@pytest.mark.parametrize("pages", [[True], [2.5], ["2"], [2, None]])
def test_a_page_list_holds_whole_page_numbers_only(tmp_path, reader_ocr, pages):
    from jav.documents.readers import pipeline

    with pytest.raises(pipeline.PageListError, match="whole page numbers only"):
        _prepare(_letterhead(tmp_path), ocr_pages=pages)
    assert reader_ocr.calls == 0


def test_a_reading_discovers_the_local_engine_once_for_its_identity_and_its_reading(tmp_path, monkeypatch):
    """A second discovery could fail where the first found the engine, and save an unread page under the engine's key."""
    from jav.core import store
    from jav.documents.readers import visual_ocr

    engine, found = _ReaderOCR(), []

    def discover():
        found.append(1)
        if len(found) > 1:
            raise OSError("a second discovery fails")
        return engine

    monkeypatch.setattr(visual_ocr.LocalOCR, "discover", discover)
    with store.use_store(tmp_path / "native.sqlite"):
        _, result = _prepare(_letterhead(tmp_path), ocr_pages=[2])
    assert len(found) == 1 and engine.calls == 1 and result.attempt.models_sha256 == engine.fingerprint


def test_local_ocr_files_that_cannot_be_read_leave_the_named_page_unread_with_the_reason(tmp_path, monkeypatch, caplog):
    from jav.core import store
    from jav.documents.readers import pipeline, visual_ocr
    from jav.documents.readers.limits import DEFAULT_LIMITS

    def unreadable():
        raise OSError("the language model cannot be opened")

    monkeypatch.setattr(visual_ocr.LocalOCR, "discover", unreadable)
    letterhead = _letterhead(tmp_path)
    with store.use_store(tmp_path / "native.sqlite"):
        ref, result = _prepare(letterhead, ocr_pages=[2])
    key = pipeline.digest(pipeline.json_bytes({"source": _sha(letterhead), "name": "letterhead.pdf",
                                               "reader": pipeline.implementation_version(),
                                               "limits": DEFAULT_LIMITS.model_dump(mode="json"),
                                               "ocr_pages": [2], "engine": "unavailable"}))
    assert ref.reading_id == "reading:" + key
    page_two = {e.element_id for e in _page_elements(result, 2)}
    assert "Local OCR files are unavailable" in {i.message for i in result.issues if i.element_id in page_two}
    assert "the reader's local OCR is unavailable (OSError: the language model cannot be opened)" in caplog.text


def test_a_page_list_names_a_pdfs_pages(tmp_path, reader_ocr):
    from jav.documents import native_results
    from jav.documents.readers import pipeline

    note = tmp_path / "note.txt"
    note.write_text("Synthetic note\n", encoding="utf-8")
    with pytest.raises(pipeline.PageListError, match="names a PDF's pages"):
        native_results.prepare_reading(note, original_name="note.txt", expected_sha256=_sha(note), ocr_pages=[1])
    with pytest.raises(pipeline.PageListError, match="names a PDF's pages"):
        pipeline.read_files([note], ocr_pages=(1,))
    letterhead = _letterhead(tmp_path)  # a PDF's bytes whose original name is not a PDF's: the original name decides
    with pytest.raises(pipeline.PageListError, match="names a PDF's pages"):
        native_results.prepare_reading(letterhead, original_name="letterhead.docx", expected_sha256=_sha(letterhead),
                                       ocr_pages=[2])
    assert reader_ocr.calls == 0


def test_an_upper_case_pdf_name_takes_a_page_list(tmp_path, reader_ocr):
    """A PDF is told by its name's suffix in any case (as the worker admits `.PDF`): both checks lower it."""
    from jav.documents import native_results

    path = write_mixed_pdf(tmp_path / "LETTERHEAD.PDF", [("text", COVER), ("scan", SCANNED), ("logo", COVER)])
    ref = native_results.prepare_reading(path, original_name="LETTERHEAD.PDF", expected_sha256=_sha(path), ocr_pages=[2])
    result = native_results.load_reading(ref.reading_id).bundle.results[0]
    assert reader_ocr.calls == 1
    assert [e.text for e in _page_elements(result, 2) if e.text] == ["SYNTHETIC"]


def _published_letterhead(tmp_path: Path, **kwargs):
    """A native publication of the letterhead's reading (V5), as `tests/native_fixtures_109.py` makes one: a frozen run
    for the document, then a synthetic interpretation citing the first text line."""
    from tests.native_fixtures_109 import insert_native_run, publish_runtime

    letterhead = _letterhead(tmp_path)
    insert_native_run(letterhead, _sha(letterhead))
    ref, _ = _prepare(letterhead, **kwargs)
    return ref, publish_runtime(ref, value="Synthetic Supplier Ltd", quote="Synthetic Supplier Ltd")


def test_the_native_source_page_names_the_recognised_word_layers(tmp_path, reader_ocr):
    from jav.documents import native_results

    ref, publication = _published_letterhead(tmp_path, ocr_pages=[2])
    page = native_results.source_elements(publication)
    layers = native_results.recognised_layers(native_results.load_reading(ref.reading_id))
    assert len(layers) == 1 and page.recognised_layers == layers
    on_layer = [e for e in page.elements if getattr(e.locator, "source_layer_id", None) == layers[0]]
    assert [e.text for e in on_layer] == ["SYNTHETIC"] and on_layer[0].locator.page == 2
    assert page.model_dump(mode="json")["recognised_layers"] == list(layers)


def test_a_whole_scans_reading_names_its_word_layer_as_recognised(tmp_path, reader_ocr):
    from jav.documents import native_results

    scan = write_mixed_pdf(tmp_path / "scan.pdf", [("scan", SCANNED), ("scan", SCANNED)])
    ref, result = _prepare(scan, ocr=True)
    layers = native_results.recognised_layers(native_results.load_reading(ref.reading_id))
    # each recognised page is a word layer of its own; the PDF's own (empty) text layer is not a recognised one
    read = [e for e in result.elements if e.locator.kind == "pdf" and e.text]
    assert len(layers) == 2 and {e.locator.source_layer_id for e in read} == set(layers)
    assert list(layers) == sorted(layers)  # in order, whatever the set's iteration order in this process
    assert sorted(e.locator.page for e in read) == [1, 2]
    assert all(e.locator.source_layer_id not in layers for e in result.elements if e.locator.kind == "pdf" and not e.text)


def test_a_reading_without_recognition_names_no_recognised_layer(tmp_path, reader_ocr):
    from jav.documents import native_results

    _, publication = _published_letterhead(tmp_path)
    assert native_results.source_elements(publication).recognised_layers == ()
