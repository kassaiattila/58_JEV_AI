"""A PDF's way into a flow, shared by the type recognition and the data extraction (194, plan G-tidy R3).

Plain-language summary: both flows start a PDF the same way. They read its text layer from the frozen source copy
when there is one, know the document by the digest of its bytes, and note the pages that have no text layer of their
own. A PDF without text goes through OCR, escalated to Azure when the local result is weak. The two flows used to
write these steps out each; now each flow's step calls this module and keeps only what it does differently: the
extraction saves the source layer and judges the OCR quality, the recognition remembers the Azure reading's
fingerprint.

Layer: a flow's step → **this** → `jav.documents.pdf`, `jav.documents.ocr` (227, plan R3c: the pages-without-text
rule is this module's, until then the AI layer's decision rules).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from jav.core.digest import file_sha256
from jav.documents.pdf import PdfText

log = logging.getLogger("jav.documents.pdf_input")


@dataclass(frozen=True)
class Recognised:
    """The OCR of a PDF without text: its text (None when OCR could not run), whether it was escalated, its quality
    signals, and the to-do to raise when OCR could not run (`ocr:unavailable:<reason>`)."""

    pdf: PdfText | None
    escalated: bool = False
    signals: dict[str, Any] = field(default_factory=dict)
    unavailable: str | None = None


def text_layer_coverage_reasons(page_count: int | None, pages_without_text: list[int] | None) -> list[str]:
    """167 (review AI-3): in a document with a text layer, pages that are scans without text of their own, e.g. behind
    an electronically signed cover page (`pdf.pages_without_text`: no text and an image over most of the page), and
    282: still unread after their recognition (`ocr.read_scanned_pages`). This is always a visible to-do, like partial
    OCR. 282: every page counts too: a text layer of stamps alone over scans is a text document (the whole document
    goes to OCR only without a text layer), so before 282 such a document's pages went unread without a to-do."""
    n = len(pages_without_text or [])
    if not page_count or n == 0:
        return []
    return [f"pdf:pages_without_text:{n}/{page_count}"]


def read_source(source_path: str, read_path: str | None) -> tuple[PdfText, str, list[str]]:
    """The PDF's text layer (from the frozen copy `read_path` when given), its identity (the digest of the file read)
    and the to-dos of its pages without a text layer of their own (167, AI-3; none for a PDF without any text layer,
    which goes to OCR whole). 282: such pages are recognised locally first (`ocr.read_scanned_pages`), so the to-do
    names only the pages still unread."""
    from jav.documents.ocr import read_scanned_pages
    from jav.documents.pdf import read_pdf

    path = read_path or source_path
    pdf = read_scanned_pages(read_pdf(path), path, escalate=True)  # 282 (V3): weak scanned pages to Azure within the run's budget
    coverage = text_layer_coverage_reasons(pdf.page_count, pdf.pages_without_text) if pdf.has_text_layer else []
    if pdf.has_text_layer and pdf.page_recognition_failed:  # 282: why the pages stayed unread, as a whole scan says it
        coverage.append(f"ocr:unavailable:{pdf.page_recognition_failed}")
    return pdf, file_sha256(path), coverage


def recognise(source_path: str, read_path: str | None, doc_id: str, page_count: int | None) -> Recognised:
    """OCR of a PDF without text (`jav.documents.ocr`, cached), escalated to Azure on a weak local result within the run's
    budget; the frozen copy is what is read and sent (279: the legacy sidecar route, which could only see the
    original, is gone). No engine: no text and an `ocr:unavailable:<reason>` to-do; the flow goes on."""
    from jav.documents.ocr import OcrUnavailableError, ocr_with_escalation

    try:
        pdf, escalated = ocr_with_escalation(read_path or source_path, page_count=page_count)
    except OcrUnavailableError as exc:
        # 278: the to-do keeps the kind; the reason (for example the language packs a fresh installation lacks) goes
        # into the log, where it was lost before
        log.warning("OCR could not run on document %s: %s", doc_id, exc)
        return Recognised(pdf=None, unavailable=f"ocr:unavailable:{type(exc).__name__}")
    return Recognised(pdf=pdf, escalated=escalated, signals=pdf.ocr or {})


__all__ = ["Recognised", "read_source", "recognise"]
