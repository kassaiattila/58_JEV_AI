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
    with pytest.raises(ValueError, match="text, scan or stamped"):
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
    monkeypatch.setattr(ocr, "engine_version", lambda eng: "tesseract 0.0 stand-in")
    monkeypatch.setattr(ocr, "_run_tesseract", fake_tesseract)
    monkeypatch.setattr(ocr, "azure_recognise", lambda *a, **k: pytest.fail("the paid engine was asked"))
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


_WHOLE_ENTRY = {"pages": {"2": []}, "too_large": [], "signals": {"mean_conf": 0.9, "pages_ocr": 1},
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
                                       "cached": False}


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
