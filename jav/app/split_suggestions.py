"""The boundary suggestion of a batch's PDF, made when it is added (320, the owner's decisions of 2026-12-06).

Plain-language summary: when a PDF enters a document batch, the worker reads it page by page in the background (its
text layer, or local text recognition, never a paid one) and keeps the code's boundary suggestion
(`jav.ai.page_boundaries`) by the file's content, so the same file in another batch is not read again. A suggestion of
several parts puts a signal on the item; a person looks at the pages and splits it (`jav.app.item_split`). When the
owner switches it on (`auto_split` in `configs/page_split.json`, off until then), a sure suggestion splits the PDF by
itself, in the machine's name, and a person can make the split again or undo it. The worker takes these jobs only when
no run is waiting (a background kind), so a run never waits behind the reading of a batch.

- `queue_for(wp_id, items)` queues a job for each PDF just added that is not a part of a split; it runs after every
  intake (`work.after_add`), so every way in (the interface, a watched folder, a mailbox, the command line) gets one.
- `process(wp_id, item_id)` is the worker's job: a kept suggestion of the same content and rules is used again;
  otherwise a PDF of one page, or of more pages than `max_pages_to_read`, is not read through (its state says why),
  and any other is read and its suggestion kept. A sure suggestion of several parts is applied when switched on.
- `of(sha256)` reads a kept suggestion; one made with other rules counts as missing.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from jav.app import item_split, work
from jav.core import identity, store
from jav.core.clock import utc_stamp

log = logging.getLogger("jav.app.split_suggestions")

JOB_KIND = "page_split_suggest"
MACHINE = identity.machine("batch scan split")
FINISHED = ("done", "single_page", "too_many_pages")
_DDL = """
CREATE TABLE IF NOT EXISTS page_split_suggestions (
    sha256         TEXT PRIMARY KEY,   -- the PDF's content
    rules_version  TEXT NOT NULL,      -- configs/page_split.json's version it was made with
    state          TEXT NOT NULL,      -- queued | done | single_page | too_many_pages | failed
    page_count     INTEGER,
    suggestion     TEXT,               -- JSON: parts, boundaries, unread pages, sure
    error          TEXT,
    updated_at     TEXT NOT NULL
);
"""
store.register_schema("app.page_split_suggestions", _DDL)


def _rules() -> dict[str, Any]:
    from jav.ai import page_boundaries

    return page_boundaries.rules()


def _version() -> str:
    return str(_rules()["meta"]["version"])


def _is_pdf(item: dict[str, Any]) -> bool:
    return Path(str(item.get("source_path", ""))).suffix.lower() == ".pdf"


def _view(row: Any) -> dict[str, Any]:
    return {"state": row["state"], "page_count": row["page_count"], "rules_version": row["rules_version"],
            "suggestion": json.loads(row["suggestion"]) if row["suggestion"] else None, "error": row["error"],
            "updated_at": row["updated_at"]}


def of(sha256: str) -> dict[str, Any] | None:
    """The kept suggestion of a PDF's content for the rules in force, or None."""
    return of_many([sha256]).get(sha256)


def of_many(shas: list[str]) -> dict[str, dict[str, Any]]:
    """The kept suggestions of the rules in force for the given contents, by fingerprint (one query)."""
    if not shas:
        return {}
    version = _version()
    found: dict[str, dict[str, Any]] = {}
    with store.connect() as c:
        for start in range(0, len(shas), 500):
            chunk = shas[start:start + 500]
            for row in c.execute(f"SELECT * FROM page_split_suggestions WHERE rules_version=? AND sha256 IN"
                                 f" ({','.join('?' * len(chunk))})", (version, *chunk)):
                found[row["sha256"]] = _view(row)
    return found


def _keep(sha256: str, state: str, *, page_count: int | None = None, suggestion: dict[str, Any] | None = None,
          error: str | None = None) -> None:
    with store.connect() as c:
        c.execute("INSERT INTO page_split_suggestions(sha256, rules_version, state, page_count, suggestion, error, updated_at)"
                  " VALUES (?,?,?,?,?,?,?) ON CONFLICT(sha256) DO UPDATE SET rules_version=excluded.rules_version,"
                  " state=excluded.state, page_count=excluded.page_count, suggestion=excluded.suggestion,"
                  " error=excluded.error, updated_at=excluded.updated_at",
                  (sha256, _version(), state, page_count, json.dumps(suggestion) if suggestion is not None else None,
                   error, utc_stamp()))


def _waiting(*, claimed: bool = True) -> set[tuple[str, str]]:
    """(batch, content) of every suggestion job still waiting, and (`claimed`) being processed."""
    from jav.core import queue

    return {(str(p.get("workpackage_id")), str(p.get("item_id"))) for p in queue.waiting_payloads(JOB_KIND, claimed=claimed)}


def queue_for(wp_id: str, items: list[dict[str, Any]]) -> list[str]:
    """Queues a job for each of `items` (the batch's items just added, or restored) that is a PDF, not a part of a split
    or an original already split, and has no job of this batch waiting; a content with a kept suggestion stays as it
    is (the job uses it again), any other is marked as waiting. A content whose earlier reading failed is tried
    again. Returns the fingerprints queued. One connection for the whole intake."""
    from jav.core import queue

    with store.session():
        pdfs = [i["item_id"] for i in items if _is_pdf(i)]
        if not pdfs:
            return []
        skip = set(item_split.parts_of(wp_id)) | set(item_split.active(wp_id))
        waiting = _waiting(claimed=False)  # a job being processed may already have found the item gone
        kept = of_many(pdfs)
        queued: list[str] = []
        for sha in dict.fromkeys(pdfs):
            if sha in skip or (wp_id, sha) in waiting:
                continue
            queue.enqueue(JOB_KIND, run_id=None, payload={"workpackage_id": wp_id, "item_id": sha})
            if sha not in kept or kept[sha]["state"] == "failed":
                _keep(sha, "queued")
            queued.append(sha)
    return queued


work.after_add(queue_for)
work.after_restore(queue_for)  # a restored PDF is read again if it was never read (its job found it removed)


def _settle_unread(sha256: str) -> None:
    """A job found nothing to read (its item removed, its batch deleted): a content still marked as waiting with no
    other job waiting for it is marked as never read, so its panel does not wait for good and the next intake queues it
    (the job being processed now is this one)."""
    if not any(sha == sha256 for _wp, sha in _waiting(claimed=False)):
        with store.connect() as c:
            c.execute("DELETE FROM page_split_suggestions WHERE sha256=? AND state='queued'", (sha256,))


def _suggestion_view(s: Any) -> dict[str, Any]:
    return {"parts": [list(p) for p in s.parts], "several": s.several, "sure": s.sure, "unread": list(s.unread),
            "boundaries": [{"page": b.page, "score": b.score, "reasons": list(b.reasons), "starts": b.starts,
                            "sure": b.sure} for b in s.boundaries]}


def _read(item: dict[str, Any], conf: dict[str, Any]) -> dict[str, Any]:
    from jav.ai import page_boundaries
    from jav.documents import isolated_pdf
    from jav.documents.page_text import read_pages

    data = work.read_verified(work.source_file(item), item["sha256"], max_bytes=work.max_source_bytes())
    count = int(isolated_pdf.run(isolated_pdf.page_count, kind="read", path=data))
    if count < 2:
        _keep(item["item_id"], "single_page", page_count=count)
    elif count > int(conf["max_pages_to_read"]):
        _keep(item["item_id"], "too_many_pages", page_count=count)
    else:
        pages = read_pages(work.source_file(item))
        if pages.sha256 != item["sha256"]:
            raise work.RevisionConflict("the source file changed while it was read")
        s = page_boundaries.suggest(pages.pages, pages.page_count, unread=pages.unread, conf=conf)
        _keep(item["item_id"], "done", page_count=pages.page_count, suggestion=_suggestion_view(s))
    found = of(item["item_id"])
    if found is None:  # kept just now, under the same rules
        raise RuntimeError(f"the suggestion of {item['item_id']} just kept was not found")
    return found


def process(wp_id: str, item_id: str) -> dict[str, Any] | None:
    """The batch's PDF item's suggestion, kept (read only when its content has none for the rules in force); a sure one
    of several parts applied when switched on. None: the item is no longer in the batch, or the batch was deleted."""
    try:
        wp = work.get(wp_id)
    except KeyError:  # the batch was deleted while the job waited
        wp = {"items": []}
    item = next((i for i in wp["items"] if i["item_id"] == item_id), None)
    if item is None:
        _settle_unread(item_id)
        return None
    conf = _rules()
    kept = of(item_id)
    if kept is None or kept["state"] not in FINISHED:
        kept = _read(item, conf)
    s = kept.get("suggestion") or {}
    if (conf["auto_split"] and s.get("sure") and s.get("several") and item_id not in item_split.active(wp_id)
            and item_id not in item_split.parts_of(wp_id) and not item_split.ever_undone(wp_id, item_id)):
        try:
            item_split.split_item(wp_id, item_id, parts=s["parts"], expected_revision=wp["revision"], actor=MACHINE,
                                  source="suggestion", rules_version=kept["rules_version"])
        except (work.RevisionConflict, KeyError, ValueError, OSError) as exc:  # the signal stays, a person splits it
            log.warning("a sure suggestion was not applied to %s in %s: %s: %s", item_id, wp_id, type(exc).__name__, exc)
    return kept


def process_job(job: Any) -> str:
    """The worker's job (`process`); it always completes. A PDF the reader refuses (over its limits, or broken), or a
    file changed or gone, is kept
    as a failed suggestion with its reason (a person can still split it); any other error goes to the worker's safety
    net, which settles it the same way (`abandon`)."""
    from jav.core import queue
    from jav.documents.isolated_pdf import PdfReaderError, PdfReaderLimit

    try:
        process(job.payload["workpackage_id"], job.payload["item_id"])
    except (PdfReaderLimit, PdfReaderError, work.RevisionConflict, OSError) as exc:
        log.warning("no boundary suggestion for %s: %s: %s", job.payload["item_id"], type(exc).__name__, exc)
        abandon(job, f"{type(exc).__name__}: {exc}")
    return queue.complete(job.id)


def abandon(job: Any, error: str) -> None:
    """The job ended without a suggestion: the content is kept as failed with the reason, unless a suggestion of the
    rules in force is kept for it already (a failure in one batch never takes another batch's suggestion away)."""
    kept = of(job.payload["item_id"])
    if kept is not None and kept["state"] in FINISHED:
        log.warning("job %s ended without a suggestion; the one kept stays: %s", getattr(job, "id", "?"), error[:300])
        return
    _keep(job.payload["item_id"], "failed", error=error[:500])


__all__ = ["FINISHED", "JOB_KIND", "MACHINE", "abandon", "of", "of_many", "process", "process_job", "queue_for"]
