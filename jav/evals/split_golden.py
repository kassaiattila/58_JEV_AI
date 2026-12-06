"""The batch scan split's golden sets (320): the boundary suggestion (`jav.ai.page_boundaries`) against the legacy
project's page-level ground truth.

Plain-language summary: the legacy project holds two splitting golden sets: 40 batches of whole invoices put
together, and 10 utility statement bundles scanned at once, each with the pages of every document in it. They stay in
the legacy project (personal data; only their paths are named here); each PDF is read page by page (its text layer, or
local text recognition, never a paid one) and the code's suggestion is compared with the documents a person marked.
A case is right when every part is exactly a marked document. The report also says how many suggestions were sure and
how many of those were wrong, since a sure suggestion may one day split a PDF by itself (the owner's decision of
2026-12-06), and the share of page pairs the suggestion puts together or apart as the person did.

Code only: no AI is asked, so the sets are always free.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

from jav.core import config

SETS: dict[str, tuple[str, str]] = {
    "composites": ("manifest.json", "the boundary suggestion on 40 batches of whole invoices put together (legacy project)"),
    "statements": ("manifest-statement.json", "the boundary suggestion on 10 utility statement bundles scanned at once "
                                              "(legacy project)"),
}


def golden_dir() -> Path:
    return config.OLD_PROJECT_ROOT / "flows" / "doc-segment-bare" / "golden"


@dataclass(frozen=True)
class Case:
    id: str
    path: Path
    parts: tuple[tuple[int, ...], ...]  # the marked documents' 1-based pages, in order


def _manifest(name: str) -> list[tuple[dict[str, Any], Path]]:
    """Each case of the set's manifest with its PDF's path (none without the legacy project)."""
    manifest = golden_dir() / SETS[name][0]
    if not manifest.is_file():
        return []
    return [(raw, config.OLD_PROJECT_ROOT / str(raw["input_ref"]).replace("\\", "/").lstrip("/"))
            for raw in json.loads(manifest.read_text(encoding="utf-8"))["cases"]]


def cases(name: str) -> list[Case]:
    """The set's cases whose PDF is there (none without the legacy project); `missing` names the others."""
    found: list[Case] = []
    for raw, path in _manifest(name):
        if not path.is_file():
            continue
        parts = sorted(tuple(sorted(int(p) + 1 for p in doc["pages"])) for doc in raw["expected"]["documents"])
        found.append(Case(str(raw["id"]), path, tuple(parts)))
    return found


def missing(name: str) -> list[str]:
    """The set's cases whose PDF is not there: not measured, and named in the report."""
    return [str(raw["id"]) for raw, path in _manifest(name) if not path.is_file()]


def pair_agreement(page_count: int, a: tuple[tuple[int, ...], ...], b: tuple[tuple[int, ...], ...]) -> float:
    """The share of page pairs that both put together, or both apart (the legacy scorer's pairwise agreement)."""
    def part_of(parts: tuple[tuple[int, ...], ...]) -> dict[int, int]:
        return {page: i for i, part in enumerate(parts) for page in part}

    pa, pb = part_of(a), part_of(b)
    pairs = list(combinations(range(1, page_count + 1), 2))
    if not pairs:
        return 1.0
    return sum((pa.get(x) == pa.get(y)) == (pb.get(x) == pb.get(y)) for x, y in pairs) / len(pairs)


def measure(name: str) -> dict[str, Any]:
    """Measures one set, printing its report; returns its counts and the cases it got wrong."""
    from jav.ai import page_boundaries
    from jav.documents.page_text import read_pages

    found = cases(name)
    out: dict[str, Any] = {"cases": len(found), "read": 0, "right": 0, "sure": 0, "sure_wrong": 0, "failures": [],
                           "agreement": []}
    for case in found:
        try:
            pages = read_pages(case.path)
        except (OSError, ValueError) as exc:  # an unreadable PDF has no result; named, not hidden
            out["failures"].append(f"{case.id}: not read ({type(exc).__name__}: {exc})")
            continue
        out["read"] += 1
        got = page_boundaries.suggest(pages.pages, pages.page_count, unread=pages.unread)
        right = got.parts == case.parts
        out["right"] += right
        out["sure"] += got.sure
        out["sure_wrong"] += got.sure and not right
        out["agreement"].append(pair_agreement(pages.page_count, got.parts, case.parts))
        if not right:
            out["failures"].append(f"{case.id}: marked {[list(p) for p in case.parts]}, suggested "
                                   f"{[list(p) for p in got.parts]}{' (sure)' if got.sure else ''}")
    mean = sum(out["agreement"]) / len(out["agreement"]) if out["agreement"] else 0.0
    print(f"split:{name}: {out['right']}/{out['read']} batches split as marked; sure {out['sure']} (wrong "
          f"{out['sure_wrong']}); page pairs as marked {mean:.1%}")
    for line in out["failures"]:
        print(f"  {line}")
    if gone := missing(name):
        print(f"  not measured, the PDF is missing: {', '.join(gone)}")
    out["missing"] = gone
    return out


__all__ = ["Case", "SETS", "cases", "golden_dir", "measure", "pair_agreement"]
