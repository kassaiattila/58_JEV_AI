"""282 (V0): scanned pages behind a text PDF, as the system handles them before page-by-page recognition.

A PDF whose first page has a text layer and whose second page is a scanned picture counts as a text document: the
scan's page is found (`pages_without_text`) and raises a to-do, but its words are not read. The later stages of plan
282 read such pages with the local recognition; these tests pin the starting point and prove that the synthetic scan
(`tests/pdfgen.write_mixed_pdf`) is fair material: the local recognition reads its known words. Synthetic PDFs only; no
model call, no paid call.
"""

from __future__ import annotations

import json
import math
import os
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
    with pytest.raises(ValueError, match="text or scan"):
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
    """The page numbers the stand-in engine recognised, call by call, and the recognition mode (psm) each call got."""

    def __init__(self) -> None:
        super().__init__()
        self.psms: list[int | None] = []


@pytest.fixture()
def local_engine(tmp_path, monkeypatch):
    """A stand-in local engine (the configured engine is the paid one, which fails the test if asked) and a cache of
    the test's own; returns the page numbers recognised, call by call."""
    recognised = _Recognised()

    def fake_tesseract(png: Path, out_base: Path, *, psm=None, eng="native") -> str:
        number = int(png.stem.split("-")[1])
        recognised.append(number)
        recognised.psms.append(psm)
        return (_TSV_HEAD + f"5\t1\t1\t1\t1\t1\t300\t300\t200\t40\t90\tPAGE{number}\n"
                f"5\t1\t1\t1\t1\t2\t600\t300\t200\t40\t90\tseen\n")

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
