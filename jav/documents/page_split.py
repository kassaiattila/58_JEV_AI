"""Batch scan split (320, the owner's decisions of 2026-12-06): the parts of a PDF in which several documents were
scanned one after another.

Plain-language summary: a part is a new PDF of some of the original's pages, copied unchanged: a scan's picture and a
text layer stay exactly as they were, nothing is drawn again (after the legacy project's `crop_documents` in
`sidecar/app/segment/service.py`, which copies whole pages with pypdf; here PDFium, already installed, does it in the
isolated PDF reader). The same pages of the same original always give the same bytes, so a part's fingerprint, its
identity in a document batch, does not change when a split is made again.

- `write_part` asks the isolated reader to copy the pages (`isolated_pdf.copy_pages`) and settles the two values
  PDFium writes differently at every save: the file identifier (random) becomes one made of the original's fingerprint
  and the page numbers, and the time of saving a fixed date. Both are replaced by values of the same length, so the
  file's table of byte offsets stays valid; a file of another shape (a PDFium version that writes them otherwise) is
  refused (`PartError`), never stored with a changing fingerprint.
- Page numbers are 1-based, as a person sees them; a part's pages are listed once each, in the original's order.
"""

from __future__ import annotations

import hashlib
import re

from jav.documents import isolated_pdf

# the time of saving, fixed: the same length as PDFium's "D:YYYYMMDDHHMMSS+00'00'"
PART_DATE = b"D:20000101000000+00'00'"
_FILE_ID = re.compile(rb"/ID\[<[0-9A-Fa-f]{32}><[0-9A-Fa-f]{32}>\]")
_SAVED_AT = re.compile(rb"/CreationDate\((D:\d{14}\+00'00')\)")


class PartError(ValueError):
    """A part cannot be written: a page outside the original, or a file PDFium wrote in an unexpected shape."""


def check_pages(pages: list[int]) -> list[int]:
    """The part's page numbers as given, if they are whole numbers from 1, each once, in ascending order; otherwise
    ValueError (a caller's mistake, never a fault of the file)."""
    if not pages:
        raise ValueError("a part has at least one page")
    if any(not isinstance(p, int) or isinstance(p, bool) or p < 1 for p in pages):
        raise ValueError(f"page numbers are whole numbers from 1: {pages!r}")
    if any(b <= a for a, b in zip(pages, pages[1:])):
        raise ValueError(f"a part's pages are listed once each, in the original's order: {pages!r}")
    return pages


def part_identifier(source_sha256: str, pages: list[int]) -> bytes:
    """The part's file identifier: 32 hexadecimal digits made of the original's fingerprint and the page numbers."""
    return hashlib.sha256(f"{source_sha256}:{','.join(map(str, pages))}".encode("ascii")).hexdigest()[:32].upper().encode("ascii")


def settle(pdf: bytes, *, source_sha256: str, pages: list[int]) -> bytes:
    """`pdf` (a part as PDFium saved it) with its file identifier and its time of saving made fixed, each replaced by a
    value of the same length; PartError if either is not there exactly once."""
    ident = part_identifier(source_sha256, pages)
    if len(_FILE_ID.findall(pdf)) != 1 or len(_SAVED_AT.findall(pdf)) != 1:
        raise PartError("the part was written in an unexpected shape (its file identifier or its time of saving), so its "
                        "fingerprint would change from one split to the next")
    out = _FILE_ID.sub(b"/ID[<" + ident + b"><" + ident + b">]", pdf)
    out = _SAVED_AT.sub(b"/CreationDate(" + PART_DATE + b")", out)
    if len(out) != len(pdf):  # the offsets table points into the file by byte positions
        raise PartError("the part's settled form changed its length")
    return out


def write_part(source: bytes, *, source_sha256: str, pages: list[int]) -> bytes:
    """The part of `source` (the original's verified bytes, whose fingerprint is `source_sha256`) made of `pages`: a
    PDF whose bytes depend only on the original and the page numbers. PartError for a page outside the original."""
    check_pages(pages)
    result = isolated_pdf.run(isolated_pdf.copy_pages, kind="render", source=source, pages=pages)
    if "outside" in result:
        raise PartError(f"pages {result['outside']} are outside the original's {result['page_count']} pages")
    return settle(result["pdf"], source_sha256=source_sha256, pages=pages)


__all__ = ["PART_DATE", "PartError", "check_pages", "part_identifier", "settle", "write_part"]
