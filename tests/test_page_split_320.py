"""320 (batch scan split): a part is a new PDF of some of the original's pages, copied unchanged, whose bytes depend
only on the original and the page numbers. Invented PDFs only (tests/pdfgen.py)."""

import hashlib
import io
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image

from jav.documents import isolated_pdf, page_split
from tests.pdfgen import write_mixed_pdf


@pytest.fixture()
def original(tmp_path: Path) -> tuple[bytes, str]:
    path = write_mixed_pdf(tmp_path / "batch.pdf", [
        ("text", ["SZAMLA", "Sorszam: MINTA-1", "Osszesen: 12 700 Ft"]),
        ("scan", ["SZAMLA", "Sorszam: MINTA-2"]),
        ("text", ["LEVEL", "Tisztelt Ugyfelunk"]),
        ("scan", ["MELLEKLET"]),
    ])
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def _pages(pdf: bytes) -> list[str]:
    doc = pdfium.PdfDocument(pdf)
    try:
        return [doc[i].get_textpage().get_text_range() for i in range(len(doc))]
    finally:
        doc.close()


def _pixels(source: bytes, page: int) -> bytes:
    png = isolated_pdf.run(isolated_pdf.render_page_png, kind="page_image", source=source, page=page, dpi=72,
                           max_megapixels=40)["png"]
    return Image.open(io.BytesIO(png)).convert("RGB").tobytes()


def test_a_part_holds_the_listed_pages_unchanged(original) -> None:
    data, sha = original
    part = page_split.write_part(data, source_sha256=sha, pages=[2, 3])
    texts = _pages(part)
    assert len(texts) == 2
    assert texts[0].strip() == ""  # the scan: a picture, no text layer, as in the original
    assert "LEVEL" in texts[1] and "Tisztelt" in texts[1]  # the text layer copied, not drawn again
    assert _pixels(part, 1) == _pixels(data, 2) and _pixels(part, 2) == _pixels(data, 3)


def test_the_same_pages_give_the_same_bytes(original) -> None:
    data, sha = original
    once = page_split.write_part(data, source_sha256=sha, pages=[1, 2])
    again = page_split.write_part(data, source_sha256=sha, pages=[1, 2])
    assert once == again
    assert page_split.PART_DATE in once
    assert page_split.part_identifier(sha, [1, 2]) in once
    assert page_split.write_part(data, source_sha256=sha, pages=[1]) != once
    assert page_split.part_identifier(sha, [1, 2]) != page_split.part_identifier("0" * 64, [1, 2])
    assert page_split.part_identifier(sha, [1, 2]) != page_split.part_identifier(sha, [1, 3])


def test_a_page_outside_the_original_is_refused(original) -> None:
    data, sha = original
    with pytest.raises(page_split.PartError, match=r"^pages \[5\] are outside the original's 4 pages$"):
        page_split.write_part(data, source_sha256=sha, pages=[4, 5])


@pytest.mark.parametrize("pages", [[], [0], [2, 1], [1, 1], [True], [1.0]])
def test_page_numbers_are_whole_numbers_from_one_each_once_in_order(original, pages) -> None:
    data, sha = original
    with pytest.raises(ValueError):
        page_split.write_part(data, source_sha256=sha, pages=pages)


def test_a_file_of_another_shape_is_refused_not_stored_with_a_changing_fingerprint(original) -> None:
    data, sha = original
    raw = isolated_pdf.run(isolated_pdf.copy_pages, kind="render", source=data, pages=[1])["pdf"]
    assert page_split.settle(raw, source_sha256=sha, pages=[1]) != raw
    without_id = raw.replace(b"/ID[", b"/XX[", 1)
    with pytest.raises(page_split.PartError, match="unexpected shape"):
        page_split.settle(without_id, source_sha256=sha, pages=[1])
    without_date = raw.replace(b"/CreationDate(", b"/CreationDatX(", 1)
    with pytest.raises(page_split.PartError, match="unexpected shape"):
        page_split.settle(without_date, source_sha256=sha, pages=[1])
