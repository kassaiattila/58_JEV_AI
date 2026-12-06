"""Batch scan split of a document batch's PDF item (320, the owner's decisions of 2026-12-06).

Plain-language summary: a PDF in which several documents were scanned one after another is cut into parts, one per
document; each part is a new PDF of the original's pages, copied unchanged (`jav.documents.page_split`), and becomes an
item of the same batch. The original stays in the batch, visible and openable, marked as split, but a run no longer
processes it, so no document is processed twice; a page may be left out on purpose, with its reason. A person may make
the split again, with other boundaries, or undo it: the parts no longer in use are removed with the reason, and an
undone split's original is processed again.

- `split_item` checks the plan (every page once: in one part or left out with a reason; each part a run of pages that
  follow one another, in page order), writes the parts from the original's verified bytes and adds them in one
  revision step of the batch together with the split's record, its log entry and the decision journal's entry (the
  shared intake's `within`). The same plan again changes nothing.
- `undo_split` removes the parts with the person's reason and marks the split undone, in one revision step.
- `runnable(wp)` is the package without its split originals: what a run's readiness check, its start and the pending
  items read, so a split original never goes into a run's frozen input. The item itself is marked (`work.mark_split`),
  so a result it had before the split no longer counts, and a run not yet approved leaves it out of its release, as
  it does a removed item.
- A part is linked to its original here, by its pages, not through the item's parent (that means an email's
  attachment, which the email routing and the quote request read).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from jav.app import work
from jav.core import activity_kinds, decisions, identity, store
from jav.core.clock import utc_stamp
from jav.core.user_messages import explained
from jav.documents import isolated_pdf, page_split

DECISION_KIND = "item_split"
_DDL = """
CREATE TABLE IF NOT EXISTS item_splits (
    workpackage_id TEXT NOT NULL,
    item_id        TEXT NOT NULL,      -- the original's fingerprint
    version        INTEGER NOT NULL,   -- 1, 2, ... each time the original is split (again)
    state          TEXT NOT NULL,      -- active | replaced | undone
    page_count     INTEGER NOT NULL,
    parts          TEXT NOT NULL,      -- JSON: [{"item_id": ..., "pages": [1, 2]}, ...]
    left_out       TEXT NOT NULL,      -- JSON: {"7": "blank page"}
    source         TEXT NOT NULL,      -- person | suggestion (a sure suggestion split it by itself)
    rules_version  TEXT,               -- configs/page_split.json's version, when a suggestion did it
    revision       INTEGER NOT NULL,   -- the batch's revision the split was made at
    created_at     TEXT NOT NULL,
    created_by     TEXT,
    created_by_id  TEXT,
    ended_at       TEXT,
    ended_by       TEXT,
    ended_by_id    TEXT,
    ended_reason   TEXT,
    PRIMARY KEY (workpackage_id, item_id, version)
);
CREATE INDEX IF NOT EXISTS item_splits_active ON item_splits(workpackage_id, state);
"""
store.register_schema("app.item_splits", _DDL)
activity_kinds.register_events("package", ("item_split", "item_split_undo"), __name__)
decisions.register(decisions.Kind(DECISION_KIND, ("split", "undo"), __name__))

AGAIN_REASON = "split again"


def _rows(c: Any, wp_id: str, state: str = "active") -> list[dict[str, Any]]:
    return [dict(r) for r in c.execute("SELECT * FROM item_splits WHERE workpackage_id=? AND state=? ORDER BY item_id",
                                       (wp_id, state))]


def _view(row: dict[str, Any]) -> dict[str, Any]:
    return {"item_id": row["item_id"], "version": row["version"], "page_count": row["page_count"],
            "parts": json.loads(row["parts"]), "left_out": {int(k): v for k, v in json.loads(row["left_out"]).items()},
            "source": row["source"], "rules_version": row["rules_version"], "revision": row["revision"],
            "created_at": row["created_at"], "created_by": row["created_by"]}


def active(wp_id: str) -> dict[str, dict[str, Any]]:
    """The batch's split originals in force, by fingerprint: their parts (fingerprint and pages) and left-out pages."""
    with store.connect() as c:
        return {r["item_id"]: _view(r) for r in _rows(c, wp_id)}


def ever_undone(wp_id: str, item_id: str) -> bool:
    """Whether a person undid a split of the batch's item: a sure suggestion then never splits it again by itself."""
    with store.connect() as c:
        return c.execute("SELECT 1 FROM item_splits WHERE workpackage_id=? AND item_id=? AND state='undone' LIMIT 1",
                         (wp_id, item_id)).fetchone() is not None


def _no_stale_part(c: Any, wp_id: str, ids: list[str]) -> None:
    """A part of a split no longer in force (undone, or made again without it) is not restored or added again on its
    own: its pages are the original's or the new parts' now, so they would be processed twice. Splitting the original
    again brings it back (that intake is the split's own)."""
    stale: set[str] = set()
    current: set[str] = set()
    for r in c.execute("SELECT state, parts FROM item_splits WHERE workpackage_id=?", (wp_id,)):
        (current if r["state"] == "active" else stale).update(p["item_id"] for p in json.loads(r["parts"]))
    if refused := [i for i in ids if i in stale - current]:
        row = c.execute("SELECT source_path FROM workpackage_items WHERE workpackage_id=? AND item_id=?",
                        (wp_id, refused[0])).fetchone()
        raise explained(ValueError, "{{name}} is a part of a split no longer in force: split the original again instead",
                        name=Path(row["source_path"]).name if row else refused[0][:12])


def _forget_batch(c: Any, wp_id: str) -> None:
    """A batch being deleted (it has no run, or it could only be hidden) takes its splits' records with it."""
    c.execute("DELETE FROM item_splits WHERE workpackage_id=?", (wp_id,))


def _remove_parts(wp_id: str, _items: list[dict[str, Any]]) -> None:
    """After a batch is deleted, its parts' folder beside the store goes too (its items no longer refer to it)."""
    root = _parts_root().resolve()
    folder = (root / wp_id).resolve()
    if folder.parent == root and folder.is_dir():
        shutil.rmtree(folder)


def register() -> None:
    """The split's registration (`jav.app.registrations`): the check of an item about to be back in its batch, and a
    deleted batch's split records and parts' folder going with it."""
    work.register_restore_guard(_no_stale_part)
    work.register_delete_guard(_forget_batch)
    work.after_delete(_remove_parts)


def parts_of(wp_id: str) -> dict[str, dict[str, Any]]:
    """The parts of the batch's splits in force, by fingerprint: their original and pages."""
    return {part["item_id"]: {"original": original, "pages": part["pages"]}
            for original, split in active(wp_id).items() for part in split["parts"]}


def runnable(wp: dict[str, Any]) -> dict[str, Any]:
    """The package (`work.get`) without its split originals in force: what a run reads."""
    if not any(i.get("split_revision") for i in wp["items"]):
        return wp
    return {**wp, "items": [i for i in wp["items"] if not i.get("split_revision")]}


def check_plan(page_count: int, parts: list[list[int]], left_out: dict[int, str] | None = None
               ) -> tuple[list[list[int]], dict[int, str]]:
    """The plan as given, if every page from 1 to `page_count` is in exactly one part or left out with a reason, each
    part is a run of pages that follow one another, the parts are in page order, and the plan changes something (not
    one part of every page); otherwise ValueError."""
    left = {int(k): str(v).strip() for k, v in (left_out or {}).items()}
    if any(not reason for reason in left.values()):
        raise explained(ValueError, "a page left out needs its reason")
    if not parts or any(not part for part in parts):
        raise explained(ValueError, "a split has at least one part, and every part at least one page")
    for part in parts:
        page_split.check_pages(part)
        if part[-1] - part[0] != len(part) - 1:
            raise explained(ValueError, "a part is a run of pages that follow one another: {{pages}}", pages=part)
    if any(b[0] <= a[-1] for a, b in zip(parts, parts[1:])):
        raise explained(ValueError, "the parts are listed in page order, without overlap")
    used = [p for part in parts for p in part] + list(left)
    if sorted(used) != list(range(1, page_count + 1)):
        missing = sorted(set(range(1, page_count + 1)) - set(used))
        twice = sorted({p for p in used if used.count(p) > 1})
        outside = sorted(p for p in set(used) if not 1 <= p <= page_count)
        raise explained(ValueError, "every page of the {{n}} goes into one part or is left out with a reason "
                        "(missing: {{missing}}; twice: {{twice}}; outside: {{outside}})", n=page_count, missing=missing,
                        twice=twice, outside=outside)
    if len(parts) == 1 and not left:
        raise explained(ValueError, "the plan keeps every page in one part: there is nothing to split")
    return [list(p) for p in parts], left


def _item(wp: dict[str, Any], item_id: str) -> dict[str, Any]:
    item = next((i for i in wp["items"] if i["item_id"] == item_id), None)
    if item is None:
        raise KeyError(item_id)
    if Path(item["source_path"]).suffix.lower() != ".pdf":
        raise explained(ValueError, "only a PDF can be split: {{name}}", name=Path(item["source_path"]).name)
    return item


def _source(item: dict[str, Any]) -> bytes:
    """The item's verified bytes; a PDF over the input limit is refused by name (it is never read into memory)."""
    path = work.source_file(item)
    try:
        too_large = path.stat().st_size > work.max_source_bytes()
    except OSError:
        too_large = False  # gone: the verified read names it
    if too_large:
        raise explained(ValueError, "{{name}} is larger than the input limit, so it cannot be split",
                        name=Path(item["source_path"]).name)
    return work.read_verified(path, item["sha256"], max_bytes=work.max_source_bytes())


def _parts_root() -> Path:
    """The folder of every batch's parts, beside the store."""
    return store.current_path().parent / "split-parts"


def parts_folder(wp_id: str, item_id: str) -> Path:
    """Where the parts of a batch's original are written: beside the store (its source copies' neighbour), a folder
    per batch and original (two originals of the same name in one batch never share a part's file). A part is kept
    there as its original, so the item's original path stays valid and its instance is copied from it."""
    return _parts_root() / wp_id / item_id[:16]


def page_count(wp_id: str, item_id: str) -> int:
    """The number of pages of the batch's PDF item, from its verified bytes."""
    data = _source(_item(work.get(wp_id), item_id))
    return int(isolated_pdf.run(isolated_pdf.page_count, kind="read", path=data))


def view(wp_id: str, item_id: str) -> dict[str, Any]:
    """What a person needs to split the batch's item, nothing written: its pages, the suggestion kept for its content
    (`jav.app.split_suggestions`; None while it is not made), its split in force (None: not split), and, for a part,
    its original and pages. KeyError: no such item in use; ValueError: not a PDF."""
    from jav.app import split_suggestions

    wp = work.get(wp_id)
    item = _item(wp, item_id)
    part = parts_of(wp_id).get(item_id)
    kept = split_suggestions.of(item["sha256"])
    count = kept["page_count"] if kept and kept.get("page_count") else int(
        isolated_pdf.run(isolated_pdf.page_count, kind="read", path=_source(item)))
    return {"workpackage_id": wp_id, "revision": wp["revision"], "item_id": item_id, "name": Path(item["source_path"]).name,
            "page_count": count, "suggestion": kept, "split": active(wp_id).get(item_id), "part_of": part}


def _part_name(source_path: str, pages: list[int], page_count: int) -> str:
    """A part's file name: the original's with its pages, in no language ("scan (1-2).pdf", "scan (4).pdf"); the page
    numbers have the width of the page count, so the parts sort in page order ("scan (09-10)" before "scan (11)")."""
    width = len(str(page_count))
    first, last = f"{pages[0]:0{width}d}", f"{pages[-1]:0{width}d}"
    return f"{Path(source_path).stem} ({first}).pdf" if len(pages) == 1 else f"{Path(source_path).stem} ({first}-{last}).pdf"


def split_item(wp_id: str, item_id: str, *, parts: list[list[int]], left_out: dict[int, str] | None = None,
               expected_revision: int, actor: identity.Who, source: str = "person",
               rules_version: str | None = None) -> dict[str, Any]:
    """Splits the batch's PDF item `item_id` into `parts` (1-based pages), leaving out `left_out` (page -> reason);
    see the module's summary. Returns the package. KeyError: no such item in use; ValueError: the plan, or the item is
    a part of another split; `work.RevisionConflict`: the batch changed since `expected_revision`, or the original's
    file changed."""
    if source not in ("person", "suggestion"):
        raise ValueError(f"unknown source of a split: {source!r}")
    wp = work.get(wp_id)
    item = _item(wp, item_id)
    if item_id in parts_of(wp_id):
        raise explained(ValueError, "this is a part of a split: split its original again instead")
    data = _source(item)
    count = int(isolated_pdf.run(isolated_pdf.page_count, kind="read", path=data))
    plan, left = check_plan(count, parts, left_out)
    current = active(wp_id).get(item_id)
    if current and [p["pages"] for p in current["parts"]] == plan and current["left_out"] == left:
        return wp  # the same split again: nothing changes
    folder = parts_folder(wp_id, item_id)
    folder.mkdir(parents=True, exist_ok=True)
    entries: list[tuple[Path, str]] = []
    for pages in plan:
        path = folder / _part_name(item["source_path"], pages, count)
        part = page_split.write_part(data, source_sha256=item["sha256"], pages=pages)
        if not path.is_file() or path.read_bytes() != part:  # the same pages give the same bytes: kept as they are
            path.write_bytes(part)
        entries.append((path, item["kind"]))

    def record(c: Any, rev: int, digests: list[str]) -> None:
        new_parts = [{"item_id": d, "pages": pages} for d, pages in zip(digests, plan)]
        now = utc_stamp()
        by, by_id = identity.name_of(actor), identity.id_of(actor)
        version = 1
        if current:
            version = current["version"] + 1
            gone = [p["item_id"] for p in current["parts"] if p["item_id"] not in set(digests)]
            work.mark_removed(c, wp_id, gone, rev, actor=actor, reason=AGAIN_REASON)
            c.execute("UPDATE item_splits SET state='replaced', ended_at=?, ended_by=?, ended_by_id=?, ended_reason=?"
                      " WHERE workpackage_id=? AND item_id=? AND state='active'",
                      (now, by, by_id, AGAIN_REASON, wp_id, item_id))
        else:
            version = 1 + (c.execute("SELECT COALESCE(MAX(version), 0) FROM item_splits WHERE workpackage_id=? AND"
                                     " item_id=?", (wp_id, item_id)).fetchone()[0])
        c.execute("INSERT INTO item_splits(workpackage_id, item_id, version, state, page_count, parts, left_out, source,"
                  " rules_version, revision, created_at, created_by, created_by_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (wp_id, item_id, version, "active", count, json.dumps(new_parts), json.dumps({str(k): v for k, v in
                                                                                               left.items()}),
                   source, rules_version, rev, now, by, by_id))
        work.mark_split(c, wp_id, item_id, rev)
        decisions.record(c, DECISION_KIND, f"{wp_id}#{item_id}", "split", actor=actor, workpackage_id=wp_id, at=now,
                         value={"parts": plan, "left_out": {str(k): v for k, v in left.items()}, "source": source})

    return work.add_entries(wp_id, entries, expected_revision=expected_revision, within=record,
                            event=("item_split", actor, {"item_id": item_id, "parts": plan,
                                                         "left_out": {str(k): v for k, v in left.items()},
                                                         "source": source}))


def undo_split(wp_id: str, item_id: str, *, expected_revision: int, actor: identity.Who, reason: str) -> dict[str, Any]:
    """Undoes the split in force of the batch's item `item_id`: its parts are removed with `reason`, and the original is
    processed by the next run again. ValueError: no reason, or the item is not split."""
    reason = reason.strip()
    if not reason:
        raise explained(ValueError, "a reason is required to undo a split")
    current = active(wp_id).get(item_id)
    if current is None:
        raise explained(ValueError, "this item is not split")

    def step(c: Any, rev: int) -> None:
        now = utc_stamp()
        if c.execute("UPDATE item_splits SET state='undone', ended_at=?, ended_by=?, ended_by_id=?, ended_reason=?"
                     " WHERE workpackage_id=? AND item_id=? AND state='active' AND version=?",
                     (now, identity.name_of(actor), identity.id_of(actor), reason, wp_id, item_id,
                      current["version"])).rowcount != 1:
            raise explained(work.RevisionConflict, "the split changed while it was being undone")
        work.mark_removed(c, wp_id, [p["item_id"] for p in current["parts"]], rev, actor=actor, reason=reason)
        work.mark_split(c, wp_id, item_id, None)
        decisions.record(c, DECISION_KIND, f"{wp_id}#{item_id}", "undo", actor=actor, note=reason, workpackage_id=wp_id,
                         at=now)
        work.record_event(c, wp_id, "item_split_undo", actor, {"item_id": item_id, "reason": reason})

    return work.in_revision(wp_id, expected_revision, step)


__all__ = ["AGAIN_REASON", "DECISION_KIND", "active", "check_plan", "ever_undone", "page_count", "parts_folder",
           "parts_of", "register", "runnable", "split_item", "undo_split", "view"]
