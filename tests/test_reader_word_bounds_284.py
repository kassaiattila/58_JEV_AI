"""284 (W6): a recognised page whose words go over the reading's bounds stays wholly unread; the recognised layers in order.

The native reader adds a recognised page's lines one by one. When they went over the reading's element bound part
way, the lines added so far stayed (35 of 38 in the measurement) while the page was named unread for the bound: a
reading that said a page was unread yet held most of it, the rest lost without a word. The reader's description said
such a bound failed the whole reading, which it never did. Now the page stays wholly unread with its reason, as a page
over the raster limits does, and the text layer and the other pages are read; a page over the recognised word bound
does the same. A reading's recognised layers are named in order, tested here with a dozen of them. Synthetic documents
and a stand-in engine; no network, no paid call.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jav.documents import native_results
from jav.documents.readers import pipeline, visual_ocr
from jav.documents.readers.limits import DEFAULT_LIMITS
from tests.pdfgen import write_mixed_pdf
from tests.test_scanned_pages_282 import COVER, SCANNED

HEAD = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
TIGHT = DEFAULT_LIMITS.model_copy(update={"visited_cells": 40})  # room for the cover's words and a few dozen elements


class _Lines:
    """A stand-in local engine that reads `count` lines of one word each, far enough apart to stay lines."""
    fingerprint = "c" * 64

    def __init__(self, count: int):
        self.count = count

    def recognise(self, png, limits, *, timeout):
        return HEAD + "".join(f"5\t1\t1\t1\t{i + 1}\t1\t40\t{20 + 40 * i}\t200\t10\t95\tLINE{i}\n" for i in range(self.count))


def _read(tmp_path, monkeypatch, lines: int):
    monkeypatch.setattr(visual_ocr.LocalOCR, "discover", lambda: _Lines(lines))
    mixed = write_mixed_pdf(tmp_path / "mixed.pdf", [("text", COVER), ("scan", SCANNED)])
    delivery = pipeline.read_files([mixed], ocr_pages=(2,), limits=TIGHT)
    return delivery, delivery.bundle.results[0]


def _recognised(result) -> list[str]:
    return [e.text for e in result.elements if e.text and e.text.startswith("LINE")]


def test_a_page_within_the_bounds_reads_every_line(tmp_path, monkeypatch) -> None:
    delivery, result = _read(tmp_path, monkeypatch, 5)
    assert _recognised(result) == [f"LINE{i}" for i in range(5)]
    assert len(native_results.recognised_layers(delivery)) == 1
    assert not any("limit exceeded" in issue.message for issue in result.issues)


@pytest.mark.parametrize("lines,bound", [(38, "Element count limit exceeded"), (60, "Recognised word limit exceeded")],
                         ids=["element-bound", "word-bound"])
def test_a_page_over_a_bound_stays_wholly_unread_and_the_text_layer_is_read(tmp_path, monkeypatch, lines, bound) -> None:
    delivery, result = _read(tmp_path, monkeypatch, lines)
    assert result.status == "partial" and _recognised(result) == []  # none of its lines kept
    assert native_results.recognised_layers(delivery) == ()  # nor its recognised layer
    page = [e for e in result.elements if getattr(e.locator, "page", None) == 2]
    assert len(page) == 1 and page[0].availability == "unreadable"
    assert [i.message for i in result.issues if i.element_id == page[0].element_id and "limit" in i.message] == [bound]
    assert any(e.text and e.text.startswith("Synthetic Supplier Ltd") for e in result.elements)  # the text layer


class _PerPage:
    """A stand-in engine that reads, page after page, the given number of lines (each page's own words)."""
    fingerprint = "d" * 64

    def __init__(self, counts: list[int]):
        self.counts, self.page = list(counts), 0

    def recognise(self, png, limits, *, timeout):
        self.page += 1
        n = self.counts.pop(0)
        return HEAD + "".join(f"5\t1\t1\t1\t{i + 1}\t1\t40\t{20 + 40 * i}\t200\t10\t95\tP{self.page}L{i}\n"
                              for i in range(n))


@pytest.mark.parametrize("counts", [[38, 5], [5, 38]], ids=["over-then-within", "within-then-over"])
def test_only_the_page_over_the_bound_is_unread_the_other_keeps_its_lines(tmp_path, monkeypatch, counts) -> None:
    """The bound counts the whole reading: a page taken back leaves room for the next, and a page read before keeps
    its lines when a later one is taken back."""
    monkeypatch.setattr(visual_ocr.LocalOCR, "discover", lambda: _PerPage(counts))
    two = write_mixed_pdf(tmp_path / "two.pdf", [("text", COVER), ("scan", SCANNED), ("scan", ["OTHER PAGE", "MORE"])])
    delivery = pipeline.read_files([two], ocr_pages=(2, 3), limits=TIGHT)
    result = delivery.bundle.results[0]
    within = 1 + counts.index(5)  # the page (1st or 2nd recognised) that stays within the bound
    lines = [e.text for e in result.elements if e.text and e.text.startswith(("P1L", "P2L"))]
    assert lines == [f"P{within}L{i}" for i in range(5)] and len(native_results.recognised_layers(delivery)) == 1
    over = [e for e in result.elements if getattr(e.locator, "page", None) == 1 + counts.index(38) + 1
            and e.availability == "unreadable"]
    assert len(over) == 1 and any(i.element_id == over[0].element_id and i.message == "Element count limit exceeded"
                                  for i in result.issues)


def test_the_recognised_layers_are_named_in_order() -> None:
    """A dozen recognised layers and two of the text layer's: set order would almost never be sorted order."""
    ids = [f"{n:02d}" + "f" * 22 for n in (7, 3, 11, 0, 9, 5, 1, 10, 4, 8, 2, 6)]
    layers = {i: {"text_source": "ocr"} for i in ids} | {"text-a": {"text_source": "pdf"}, "text-b": {}}
    evidence = {"e1": json.dumps({"source_layers": layers})}
    result = SimpleNamespace(raw_evidence=SimpleNamespace(sha256="e1"))
    delivery = SimpleNamespace(bundle=SimpleNamespace(results=[result, SimpleNamespace(raw_evidence=None)]), evidence=evidence)
    assert native_results.recognised_layers(delivery) == tuple(sorted(ids))


def test_a_page_whose_result_is_rejected_part_way_keeps_none_of_its_lines(tmp_path, monkeypatch) -> None:
    """A recognised layer refused while its lines are added (a value the reading's models reject) is taken back too."""
    real = visual_ocr.add_layer

    def refused_part_way(reading, layer):
        real(reading, layer.model_copy(update={"words": layer.words[:2]}))
        raise ValueError("a line the reading refused")

    monkeypatch.setattr(visual_ocr, "add_layer", refused_part_way)
    delivery, result = _read(tmp_path, monkeypatch, 5)
    assert _recognised(result) == [] and native_results.recognised_layers(delivery) == ()
    assert any(i.message == "Local OCR result rejected (ValueError)" for i in result.issues)
