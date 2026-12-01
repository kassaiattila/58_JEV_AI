"""284 (W4): an OCR cache entry changed outside, still valid JSON, is recognised again, never failing later readings.

The cache entries were checked for their shape only: an entry whose word lost a side of its box or its text, or whose
quality signals lost the confidence figures a weak recognition's to-dos are decided by, failed every later reading on a
missing key, or went on without those to-dos. A whole document's entry and a page list's entry are now checked for
their words' text and numbers and for those signals, a whole document's also for its engine, its page count (a whole
number) and its page sizes (pairs of numbers); an unusable one is recognised again and written whole. An entry
from before word boxes were kept (no words) still gets them filled in. Synthetic files and a stand-in engine; no paid
call.
"""

from __future__ import annotations

import json

import pytest

from jav.core import jsonfile
from jav.documents import ocr
from tests.test_scanned_pages_282 import _WHOLE_ENTRY, _mixed, _write_entry, local_engine  # noqa: F401 - a fixture

TSV = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
       "5\t1\t1\t1\t1\t1\t100\t100\t200\t40\t95\tPayable\n")


@pytest.fixture()
def recognised(tmp_path, monkeypatch):
    """A one-page scan recognised once by a stand-in engine into the cache; returns the source, the entry and the runs."""
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"%PDF-1.4 invented")
    page = tmp_path / "p1.png"
    page.write_bytes(b"png")
    runs: list[int] = []
    monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(ocr, "engine", lambda want=None: "native")
    monkeypatch.setattr(ocr, "engine_version", lambda eng: "invented 1.0")
    monkeypatch.setattr(ocr, "render_pages", lambda path, out, max_pages=None: [page])
    monkeypatch.setattr(ocr, "_run_tesseract", lambda png, base, psm=None, eng=None: runs.append(1) or TSV)
    first = ocr.ocr_pdf(source, page_count=1)
    [entry] = list((tmp_path / "cache").glob("*.json"))
    assert first.lines == ["Payable"] and runs == [1]
    return source, entry, runs


def _changed(entry, change) -> None:
    data = json.loads(entry.read_text(encoding="utf-8"))
    change(data)
    entry.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("change", [
    lambda d: d["words"][0][0].pop("top"),
    lambda d: d["words"][0][0].update(text=None),
    lambda d: d["words"][0][0].update(x1="wide"),
    lambda d: d["signals"].pop("low_conf_ratio"),
    lambda d: d["signals"].update(mean_conf=None),
    lambda d: d["layout"][0].pop("text"),
    lambda d: d.update(layout="Payable"),
    lambda d: d.update(page_count="one"),
    lambda d: d.update(page_count=1.5),
    lambda d: d.update(page_count=True),
    lambda d: d.pop("engine_version"),
    lambda d: d.pop("engine"),
    lambda d: d.update(words=1),
    lambda d: d.update(page_sizes=[1]),
    lambda d: d.update(page_sizes=[[595.0]]),
    lambda d: d.update(page_sizes=[[595.0, "tall"]]),
    lambda d: d.update(page_count=-1),
    lambda d: d.update(page_sizes=595),  # a number would raise where the sizes are read
    lambda d: d["words"][0][0].update(x0=float("nan")),
    lambda d: d["signals"].update(low_conf_ratio=float("inf")),
    lambda d: d.update(page_sizes=[[0, 842.0]]),  # the word layer divides by it
], ids=["word-side", "word-text", "word-number", "signal-low", "signal-mean", "line-text", "layout", "page-count",
        "page-count-fraction", "page-count-flag", "engine-version", "engine", "words-not-a-list", "page-size-not-a-pair",
        "page-size-short", "page-size-number", "page-count-negative", "page-sizes-not-a-list", "word-nan",
        "signal-infinite", "page-size-zero"])
def test_a_whole_documents_changed_entry_is_recognised_again(recognised, change, caplog):
    source, entry, runs = recognised
    _changed(entry, change)
    again = ocr.ocr_pdf(source, page_count=1)
    assert again.lines == ["Payable"] and runs == [1, 1]  # recognised again, not failed
    assert "an unusable cache entry is recognised again" in caplog.text
    assert ocr.ocr_pdf(source, page_count=1).ocr["cached"] and runs == [1, 1]  # written whole


def test_a_whole_documents_entry_that_is_no_mapping_is_recognised_again(recognised, caplog):
    source, entry, runs = recognised
    entry.write_text('["not", "an", "entry"]', encoding="utf-8")
    assert ocr.ocr_pdf(source, page_count=1).lines == ["Payable"] and runs == [1, 1]
    assert "an unusable cache entry is recognised again" in caplog.text


def test_a_whole_documents_entry_without_words_still_gets_them_filled_in(recognised, caplog):
    """An entry from before word boxes were kept is no unusable one: its words are filled in (045/048)."""
    source, entry, runs = recognised
    _changed(entry, lambda d: d.pop("words"))
    again = ocr.ocr_pdf(source, page_count=1)
    assert again.lines == ["Payable"] and again.words and "unusable" not in caplog.text
    assert jsonfile.read_tolerant(entry)["words_backfilled"] is True


def test_a_page_lists_entry_with_complete_words_is_read(tmp_path, local_engine):  # noqa: F811
    mixed = _mixed(tmp_path)
    word = {"text": "SYNTHETIC", "x0": 10.0, "x1": 60.0, "top": 20.0, "bottom": 30.0, "conf": 91.0}
    _write_entry(tmp_path, mixed, json.dumps({**_WHOLE_ENTRY, "pages": {"2": [word]}}))
    result = ocr.ocr_pages(mixed, [2], page_count=2)
    assert result.cached and result.pages == {2: [word]} and local_engine == []
