"""284 (W3, F-nativ-pixelkeret-282): the native reader bounds a PDF page's raster by its pixel limit on its own.

Before, the limit (20 megapixels) held for all of a reading's rasters together, so at 300 DPI only about two A4 pages
were recognised in one reading: a third named scanned page stayed unread, and a whole scan of three A4 pages failed.
A PDF page is now bounded alone, as detection's recognition bounds each page; the pages together stay bounded by the
reading's raster bytes, its page count (12) and its deadline. An image's frames stay bounded together. Synthetic
documents and pictures; no network, no paid call.
"""

from __future__ import annotations

import pytest
from PIL import Image

from jav.documents.readers import visual
from jav.documents.readers.limits import DEFAULT_LIMITS, ReadFailure
from jav.documents.readers.native import Reading
from tests.pdfgen import write_mixed_pdf
from tests.test_scanned_pages_282 import COVER, SCANNED


def test_a_pdf_pages_raster_is_bounded_alone_and_an_images_frames_together():
    limits = DEFAULT_LIMITS.model_copy(update={"image_pixels": 150})
    picture = Image.new("RGB", (10, 10))  # 100 pixels
    pages = Reading("t", "application/pdf", limits)
    visual.raster(pages, picture, element_id="a", kind="pdf", page=1, per_page=True)
    visual.raster(pages, picture, element_id="b", kind="pdf", page=2, per_page=True)  # 200 together, 100 each
    with pytest.raises(ReadFailure, match="PDF raster pixel limit exceeded"):
        visual.raster(pages, Image.new("RGB", (13, 12)), element_id="c", kind="pdf", page=3, per_page=True)  # 156 alone
    assert [r["page"] for r in pages.rasters] == [1, 2]
    frames = Reading("t", "image/gif", limits)
    visual.raster(frames, picture, element_id="f1", kind="image", page=1)
    with pytest.raises(ReadFailure, match="Combined raster pixel limit exceeded"):
        visual.raster(frames, picture, element_id="f2", kind="image", page=2)


def test_the_pages_together_stay_bounded_by_the_readings_raster_bytes(tmp_path):
    """A named page whose raster would pass the reading's raster bytes stays unread with its reason; the pages before
    it are rasterised (the bound that holds the pages together now)."""
    from jav.documents.readers import native

    data = write_mixed_pdf(tmp_path / "three.pdf", [("text", COVER), ("scan", SCANNED), ("scan", ["B"]),
                                                    ("scan", ["C"])]).read_bytes()
    sizes = [r["byte_size"] for r in native.read(data, "three.pdf", DEFAULT_LIMITS, recognise_pages=(2, 3, 4))["rasters"]]
    room = len(data) + sum(sizes) - 1  # the PDF's own bytes and all three rasters but one byte
    read = native.read(data, "three.pdf", DEFAULT_LIMITS.model_copy(update={"expanded_bytes": room}),
                       recognise_pages=(2, 3, 4))
    assert [r["page"] for r in read["rasters"]] == [2, 3]
    assert "PDF page 4 was not recognised: Combined raster byte limit exceeded" in {i["message"] for i in read["issues"]}


def test_twelve_a4_pages_of_a_whole_scan_are_rasterised_in_one_reading(tmp_path):
    """The reader's page bound (12) is the bound of a whole scan's pages now, not the pixels of two A4 pages."""
    from jav.documents.readers import native

    data = write_mixed_pdf(tmp_path / "twelve.pdf", [("scan", [f"PAGE {n}"]) for n in range(1, 13)]).read_bytes()
    assert [r["page"] for r in native.read(data, "twelve.pdf", DEFAULT_LIMITS, recognise=True)["rasters"]] == list(range(1, 13))
    thirteen = write_mixed_pdf(tmp_path / "thirteen.pdf", [("scan", [f"PAGE {n}"]) for n in range(1, 14)]).read_bytes()
    with pytest.raises(ReadFailure, match="PDF page limit exceeded"):
        native.read(thirteen, "thirteen.pdf", DEFAULT_LIMITS, recognise=True)
