"""Boundary suggestion for a batch scan split (320, the owner's decisions of 2026-12-06), by code alone.

Plain-language summary: a PDF in which several documents were scanned one after another is read page by page; for each
page after the first the code weighs what it sees against the page before: a page number such as "page 1 of 2" or
"1/3", the issuer's tax number, the document's number and the type its first lines suggest. A page where a new number
or issuer appears, or that says it is page 1, starts a document; a page that says it is page 2, or repeats the number
before it, goes on with the one before. No AI is asked. The suggestion is sure only when every page is sure either way;
a page whose text could not be read, or a page with too little to go on, leaves it to a person.

- `read_page` gathers one page's signals: its numbering (worded, as "page 2 of 3", or bare, as "2/3"), the tax
  numbers and document numbers the shared candidate finders see on it (`jav.ai.candidates`, the `intl` profile), and
  the type pack whose start patterns its first lines meet with a margin (`jav.ai.detect_detail.anchor_score`).
- `suggest` sums the weighted evidence of `configs/page_split.json` for each page after the first and returns the
  parts, each boundary with its sum and reasons, and whether the whole suggestion is sure.

The signals and their weights were chosen from what the legacy project's two splitting golden sets show in aggregate
(`10_AIFLOW_V4` `flows/doc-segment-bare/golden`: 40 batches of invoices put together, 10 utility statement bundles):
a worded page number, a changed tax number and a changed document number never stood on a continuation page there;
the type a page's first lines suggest changes on a statement bundle's detail pages too, so it only adds to the others;
a summary page lists every document's number, so numbers and tax numbers count only on a page that names at most
`most_identities` of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from jav.ai import candidates, detect_detail, typepack
from jav.core import cfg
from jav.documents.layout import LineLayout

CONFIG = "page_split"


@dataclass(frozen=True)
class Numbering:
    page: int
    of: int | None  # None: "page 2" without its count
    worded: bool  # "page 2 of 3" (worded) rather than a bare "2/3"


@dataclass(frozen=True)
class PageReading:
    page: int
    unread: bool
    numbering: Numbering | None = None
    issuers: frozenset[str] = frozenset()  # tax numbers, normalised
    numbers: frozenset[str] = frozenset()  # document numbers
    head_type: str | None = None


@dataclass(frozen=True)
class Boundary:
    """The evidence before `page` (from 2): its weighted sum and the reasons, each `name` (its weight)."""

    page: int
    score: int
    reasons: tuple[str, ...]
    starts: bool  # the page starts a document (sum at `boundary_at` or above)
    sure: bool  # sure either way (a start at `strong_at` or above, a continuation at `continuation_at` or below)


@dataclass(frozen=True)
class Suggestion:
    page_count: int
    parts: tuple[tuple[int, ...], ...]  # 1-based page numbers, each page in one part, in order
    boundaries: tuple[Boundary, ...]  # one per page after the first
    unread: tuple[int, ...] = ()
    sure: bool = False
    rules_version: str = ""
    readings: tuple[PageReading, ...] = field(default=(), repr=False)

    @property
    def several(self) -> bool:
        """Whether the PDF looks like several documents."""
        return len(self.parts) > 1


def rules() -> dict[str, Any]:
    return cfg.load(CONFIG)


def _numbering(text: str, conf: dict[str, Any]) -> Numbering | None:
    limit = int(conf["max_pages"])
    for worded, patterns in ((True, conf["worded"]), (False, conf["bare"])):
        for pattern in patterns:
            for m in re.finditer(pattern, text):
                groups = [int(g) for g in m.groups() if g is not None]
                page, of = groups[0], (groups[1] if len(groups) > 1 else None)
                if 1 <= page <= limit and (of is None or page <= of <= limit):
                    return Numbering(page, of, worded)
    return None


def _lines(page: int, text: str) -> list[LineLayout]:
    return [LineLayout(no=i, page=page, text=line) for i, line in enumerate((t for t in text.splitlines() if t.strip()), 1)]


def _head_type(text: str, packs: list[typepack.TypePack]) -> str | None:
    """The type pack whose start patterns the page's first characters meet best, by a margin over the next one."""
    scored = sorted(((score, p.key) for p in packs for hit, score in [detect_detail.anchor_score(p.detect, text)] if hit),
                    reverse=True)
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def _packs() -> list[typepack.TypePack]:
    found = [typepack.get(k) for k in typepack.extractable_keys()]
    return [p for p in found if p.auto_detect and p.detect.get("required_any")]


def read_page(page: int, text: str, *, unread: bool = False, conf: dict[str, Any] | None = None,
              packs: list[typepack.TypePack] | None = None) -> PageReading:
    """One page's signals (`unread`: its text could not be read; it then has none)."""
    conf = conf or rules()
    if unread or not text.strip():
        return PageReading(page, unread=True)
    lines = _lines(page, text)
    profile = candidates.profile_of(conf["candidate_profile"])
    work = [ln.text for ln in lines]
    issuers = frozenset(c.label for c in candidates.find_tax_ids(lines, work, profile) if c.label)
    numbers = frozenset(c.label for c in candidates.find_invoice_numbers(lines, [ln.text for ln in lines], profile) if c.label)
    return PageReading(page, unread=False, numbering=_numbering(text, conf["numbering"]), issuers=issuers, numbers=numbers,
                       head_type=_head_type(text[: int(conf["head_chars"])], packs if packs is not None else _packs()))


def _few(values: frozenset[str], most: int) -> bool:
    """Whether a page names few enough of them to be its own (a summary page lists every document's number)."""
    return 0 < len(values) <= most


def _evidence(prev: PageReading, cur: PageReading, weights: dict[str, int], most: int) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    n = cur.numbering
    if n is not None:
        if n.page == 1:
            found.append(("numbered_first" if n.worded else "bare_numbered_first", weights["numbered_first" if n.worded
                                                                                          else "bare_numbered_first"]))
        else:
            found.append(("numbered_later" if n.worded else "bare_numbered_later", weights["numbered_later" if n.worded
                                                                                          else "bare_numbered_later"]))
    p = prev.numbering
    if p is not None and p.of is not None:
        found.append(("after_last_page", weights["after_last_page"]) if p.page == p.of
                     else ("before_last_page", weights["before_last_page"]))
    if _few(cur.issuers, most) and _few(prev.issuers, most):
        found.append(("issuer_same", weights["issuer_same"]) if cur.issuers & prev.issuers
                     else ("issuer_changed", weights["issuer_changed"]))
    if _few(cur.numbers, most) and _few(prev.numbers, most):
        found.append(("number_same", weights["number_same"]) if cur.numbers & prev.numbers
                     else ("number_changed", weights["number_changed"]))
    if cur.head_type and prev.head_type and cur.head_type != prev.head_type:
        found.append(("type_changed", weights["type_changed"]))
    return found


def suggest(pages: dict[int, str], page_count: int, *, unread: frozenset[int] | set[int] = frozenset(),
            conf: dict[str, Any] | None = None) -> Suggestion:
    """The suggested parts of a PDF of `page_count` pages whose texts are `pages` (1-based; a page missing or in
    `unread` has no text to go on)."""
    conf = conf or rules()
    packs = _packs()
    readings = [read_page(n, pages.get(n, ""), unread=n in unread, conf=conf, packs=packs) for n in range(1, page_count + 1)]
    weights = {k: int(v) for k, v in conf["evidence"].items()}
    boundary_at, strong_at, continuation_at = int(conf["boundary_at"]), int(conf["strong_at"]), int(conf["continuation_at"])
    boundaries: list[Boundary] = []
    parts: list[list[int]] = [[1]] if page_count else []
    for prev, cur in zip(readings, readings[1:]):
        found = _evidence(prev, cur, weights, int(conf["most_identities"]))
        score = sum(w for _, w in found)
        starts = score >= boundary_at
        sure = not cur.unread and not prev.unread and (score >= strong_at or score <= continuation_at)
        boundaries.append(Boundary(cur.page, score, tuple(f"{name} ({w:+d})" for name, w in found), starts, sure))
        if starts:
            parts.append([cur.page])
        else:
            parts[-1].append(cur.page)
    unread_pages = tuple(r.page for r in readings if r.unread)
    sure = not unread_pages and all(b.sure for b in boundaries)
    return Suggestion(page_count, tuple(tuple(p) for p in parts), tuple(boundaries), unread_pages, sure,
                      str(conf["meta"]["version"]), tuple(readings))


__all__ = ["Boundary", "CONFIG", "Numbering", "PageReading", "Suggestion", "read_page", "rules", "suggest"]
