"""282 (V0): scanned pages behind a text PDF, as the system handles them before page-by-page recognition.

A PDF whose first page has a text layer and whose second page is a scanned picture counts as a text document: the
scan's page is found (`pages_without_text`) and raises a to-do, but its words are not read. The later stages of plan
282 read such pages with the local recognition; these tests pin the starting point and prove that the synthetic scan
(`tests/pdfgen.write_mixed_pdf`) is fair material: the local recognition reads its known words. Synthetic PDFs only; no
model call, no paid call.
"""

from __future__ import annotations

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


def test_a_page_over_the_pixel_limit_refuses_only_itself(tmp_path):
    from jav.documents import isolated_pdf

    doc = [_Page((595.0, 842.0)), _Page((5950.0, 8420.0)), _Page((595.0, 842.0))]
    result = isolated_pdf._render_some(doc, [3, 2, 1, 3], out_dir=str(tmp_path), scale=300 / 72, grayscale=True,
                                       max_megapixels=40.0)
    assert result["numbers"] == [3, 1] and result["too_large"] == [[2, 5950.0, 8420.0]]
    assert [Path(p).name for p in result["pages"]] == ["p-3.png", "p-1.png"]
    assert all(page.closed for page in doc)
    with pytest.raises(ValueError, match="outside"):
        isolated_pdf._render_some(doc, [4], out_dir=str(tmp_path), scale=1.0, grayscale=True, max_megapixels=40.0)


def test_only_the_listed_pages_are_rendered_with_their_own_numbers(tmp_path):
    mixed = write_mixed_pdf(tmp_path / "four.pdf", [("text", COVER), ("scan", SCANNED), ("text", COVER), ("scan", SCANNED)])
    out = tmp_path / "png"
    out.mkdir()
    pngs, too_large = ocr.render_some_pages(mixed, out, [4, 2])
    assert sorted(pngs) == [2, 4] and too_large == []
    assert sorted(p.name for p in out.iterdir()) == ["p-2.png", "p-4.png"]


def test_a_page_list_needs_a_page(tmp_path):
    with pytest.raises(ValueError, match="no page"):
        ocr.ocr_pages(_mixed(tmp_path), [])


@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Measured Windows reader boundary")
@needs_local_ocr_models
def test_the_scan_pages_of_a_text_pdf_are_recognised_locally_with_their_numbers(tmp_path, monkeypatch):
    """Only the listed page is recognised, with its own number; the paid engine is never asked, even when it is the
    configured one; a second call comes from the page list's own cache entry."""
    monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setenv(ocr.ENGINE_ENV, "azure_di")
    monkeypatch.setattr(ocr, "azure_recognise", lambda *a, **k: pytest.fail("the paid engine was asked"))
    mixed = _mixed(tmp_path)
    first = ocr.ocr_pages(mixed, [2])
    assert sorted(first["pages"]) == [2] and first["too_large"] == [] and not first["cached"]
    assert first["engine"] == "native" and first["signals"]["pages_ocr"] == 1
    found = {w["text"] for w in first["pages"][2]}
    expected = {w for line in SCANNED for w in line.split()}
    assert len(found & expected) >= 0.8 * len(expected), sorted(expected - found)
    assert all(0 <= w["x0"] < w["x1"] <= 595 and 0 <= w["top"] < w["bottom"] <= 842 for w in first["pages"][2])
    again = ocr.ocr_pages(mixed, [2])
    assert again["cached"] and again["pages"] == first["pages"]
    assert [f.name for f in (tmp_path / "cache").iterdir()] == [f"{ocr.cache_key(mixed, 'native')}_p2.json"]
