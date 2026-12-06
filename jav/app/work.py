"""Work package → recipe → run (040 K1): the framework's business records and rules, independent of the UI.

Terms (docs/GLOSSARY.md): a **work package** is a group of documents from one source, with versioned content; a
**recipe** is a versioned description in `configs/recipes.json`; a **run** is a recipe on the work package's PINNED
input (a content hash per item), in trial (`shadow`) or live (`apply`) mode. The V4 patterns: `businessWorkflowApi.ts`
(assignment with `expected_revision`, readiness with blockers/warnings, idempotent start, approval).

Rules:
- Every change requires `expected_revision`; on a mismatch, `RevisionConflict` (no silent overwrite).
- The run stores a snapshot of the assignment and the input; later changes do not affect it.
- Starting the same package + assignment revision + input + mode again returns the existing run (`deduped`).
- Approval only in live mode, once every item has finished and with no open to-do.
- The run's budget is the recipe's per-item maximum × the item count (`jav.core.calls`, scope = run_id).
- 160-C S3: a run can take only the package's pending items (`scope="pending"`); its input, budget and plan are
  those items' alone, and the earlier runs stay as they are.
"""

from __future__ import annotations

import hashlib
import logging
import json
import sqlite3
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jav.app import human_tasks, item_kinds, logic_packs

from jav.documents import source_instances
from jav.core import activity_kinds, decisions, display, identity, store
from jav.documents.native_contracts import DOCUMENT_SUFFIXES
from jav.core.user_messages import explained
from jav.core.clock import utc_stamp as _now
from jav.core.digest import file_sha256 as sha256_file
from jav.app import work_recipes, work_runs


JOB_KIND = "run_item"


store.register_schema("work", """
CREATE TABLE IF NOT EXISTS workpackages (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    source_kind TEXT NOT NULL,                 -- folder | upload | mailbox | manual | watch | reconcile (131) | statements (140)
    source_ref  TEXT,
    revision    INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workpackage_items (
    workpackage_id TEXT NOT NULL REFERENCES workpackages(id),
    item_id     TEXT NOT NULL,                 -- for a document the content's sha256 (= documents.doc_id)
    kind        TEXT NOT NULL,                 -- document | email
    source_path TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    added_revision   INTEGER NOT NULL,
    removed_revision INTEGER,
    parent_item_id   TEXT,                     -- 058 K5.2: for an email's attachment, the email's item (where the attachment came from)
    instance    TEXT,                          -- source instance (jav/documents/source_instances.py), relative path; NULL: none
    removed_at  TEXT,                          -- 160-C S1: when, by whom and why the item was removed (NULL: in use)
    removed_by  TEXT,
    removed_by_id TEXT,                        -- 229 (SZ2c): the stable ids beside the names (`jav.core.identity`)
    removed_reason TEXT,
    split_revision INTEGER,                    -- 320: the revision it was split into parts at (it stays, but no run reads it
                                               -- and its results do not count, as a removed item's); NULL: not split
    PRIMARY KEY (workpackage_id, item_id)
);
CREATE TABLE IF NOT EXISTS recipe_assignments (
    workpackage_id TEXT NOT NULL REFERENCES workpackages(id),
    revision    INTEGER NOT NULL,
    recipe_id   TEXT NOT NULL,
    recipe_version INTEGER NOT NULL,
    recipe_hash TEXT NOT NULL,
    params      TEXT NOT NULL,
    actor       TEXT NOT NULL,
    actor_id    TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (workpackage_id, revision)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    workpackage_id TEXT NOT NULL REFERENCES workpackages(id),
    dedup_key   TEXT UNIQUE NOT NULL,
    mode        TEXT NOT NULL,                 -- shadow | apply
    assignment_revision INTEGER NOT NULL,
    recipe_id   TEXT NOT NULL,
    recipe_version INTEGER NOT NULL,
    recipe_hash TEXT NOT NULL,
    recipe      TEXT NOT NULL,                 -- the recipe's snapshot (JSON)
    params      TEXT NOT NULL,
    input       TEXT NOT NULL,                 -- the fixed input: the items and their hashes
    input_hash  TEXT NOT NULL,
    status      TEXT NOT NULL,                 -- queued | running | needs_review | done | failed | cancelled
    approval    TEXT,                          -- NULL | approved
    approved_by TEXT,
    approved_by_id TEXT,
    approved_at TEXT,
    actor       TEXT NOT NULL,
    actor_id    TEXT,
    created_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_runs_wp ON runs(workpackage_id, created_at);
-- 204 (R1i): a package's removed items only; the run list leaves their to-dos out (`work_runs.run_rows`), and without it
-- read every item of the package for each open to-do (10.4 s for one run of 10,000 items, 0.014 s with it)
CREATE INDEX IF NOT EXISTS ix_workpackage_items_removed ON workpackage_items(workpackage_id) WHERE removed_revision IS NOT NULL;
-- 058: a batch hidden, restored, renamed and deleted (who, when, what); a deleted batch leaves its trace here too
-- 058: a source file's fingerprint remembered by size and modification time (opening a batch need not hash every
-- file again); a start and the worker always check in full
CREATE TABLE IF NOT EXISTS file_fingerprints (
    path        TEXT PRIMARY KEY,
    size        INTEGER NOT NULL,
    mtime_ns    INTEGER NOT NULL,
    sha256      TEXT NOT NULL,
    checked_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workpackage_events (
    workpackage_id TEXT NOT NULL,
    action      TEXT NOT NULL,                 -- archive | restore | rename | delete
    actor       TEXT NOT NULL,
    actor_id    TEXT,
    detail      TEXT,                          -- JSON
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_items (
    run_id      TEXT NOT NULL REFERENCES runs(run_id),
    item_id     TEXT NOT NULL,
    status      TEXT NOT NULL,                 -- done | failed | cancelled
    final_status TEXT,                         -- the flow's final state (done | needs_review | needs_ocr | jev_unavailable ...)
    flow_run_id TEXT,
    error       TEXT,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (run_id, item_id)
);
""")


def _migrate(conn) -> None:
    store.add_columns(conn, "workpackage_items", {
        "parent_item_id": "TEXT",  # 058 K5.2: the attachment points to its email
        "instance": "TEXT",  # source instance: the unchanging copy made when the item was added
        # 160-C S1 (decision 163 D2): who removed an item, when and why
        "removed_at": "TEXT", "removed_by": "TEXT", "removed_reason": "TEXT",
        "split_revision": "INTEGER",  # 320: split into parts (`jav/app/item_split.py`)
    })
    # 061: the person responsible for the package (a name from the name list)
    store.add_columns(conn, "workpackages", {"owner": "TEXT"})
    # 285 (S3, the last writer no longer wins): the version of the package's own settings (its name, owner, visibility and scope), apart from
    # `revision`, the version of a run's input, so that renaming a package never makes its runs look out of date
    store.add_columns(conn, "workpackages", {"meta_revision": "INTEGER NOT NULL DEFAULT 0"})
    store.add_columns(conn, "runs", {
        "plan": "TEXT",  # 082: the pre-start overview (`run_plan`), compared with the actual calls
        "stopped_at": "TEXT", "stopped_by": "TEXT",  # 160 (review R-4): a person stopped the run (it ends cancelled)
        "excluded_items": "TEXT",  # 160-C (decision 163 D7): items removed before the approval (JSON)
        "scope": "TEXT",  # 160-C S3: NULL = every item in use, 'pending' = only the pending items
    })
    # 229 (SZ2c): the stable id beside every name of who acted; the earlier rows' from their names
    for table, columns in (("workpackages", ("owner",)), ("workpackage_items", ("removed_by",)),
                           ("recipe_assignments", ("actor",)), ("runs", ("approved_by", "actor", "stopped_by")),
                           ("workpackage_events", ("actor",))):
        store.add_actor_ids(conn, table, columns)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
        # 204 (R1i): a run's state without its row, which holds the frozen input (`work_runs.refresh_run_status`): the
        # columns lie after it, so reading one walked the whole input (31 ms in a run of 100,000 items, 0.014 ms here)
        conn.execute("CREATE INDEX IF NOT EXISTS ix_runs_state ON runs(run_id, status, stopped_at, finished_at)")


store.register_migration("work", _migrate)


# 227 (plan R3c): the shared decision handler's conflict error, the same class under the work package's name
_log = logging.getLogger("jav.app.work")

RevisionConflict = decisions.RevisionConflict


class NotReady(RuntimeError):
    def __init__(self, message: str, blockers: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.blockers = blockers or []


class RetiredRecipe(ValueError):
    """080: the recipe is kept only for old runs and assignments; it cannot be assigned again (in the UI: 422)."""


class SourceChanged(ValueError):
    """167 (review R-7): a document's copy had to be made again while it was added, and the original no longer has
    the content first copied; nothing was added (in the UI: 422)."""


def _pinned_run(c: sqlite3.Connection, run_id: str) -> bool:
    """066 Á06 (decision of 2026-09-29): the to-do reasons of a live run that is not yet approved and not cancelled are
    pinned (another run does not take them over or close them); a trial run's reason is still carried by the latest
    run."""
    row = c.execute("SELECT 1 FROM runs WHERE run_id=? AND mode='apply' AND approval IS NULL AND status<>'cancelled'",
                    (run_id,)).fetchone()
    return row is not None


store.set_pinned_run_check(_pinned_run)


def max_source_bytes() -> int:
    """075: a source larger than the input limit is never read into memory (it could not have been added anyway)."""
    from jav.documents import pdf

    return int(pdf.input_limits().max_document_mb * 1_000_000)


def read_verified(path: Path, sha256: str, *, max_bytes: int) -> bytes:
    """The file's bytes, only if their content hash is still `sha256`: read once and hashed in full, and exactly these
    verified bytes are used (075, repeated security audit S03: a file changed in place, even with the same size and
    modification time, or swapped after the check, cannot pass). `RevisionConflict` if the file changed, disappeared or
    is larger than `max_bytes`. 078: shared by the source view and the content-named copies."""
    conflict = RevisionConflict("the source file changed or disappeared since it was added")
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            raise conflict
        data = path.read_bytes()
    except OSError as exc:
        raise conflict from exc
    if hashlib.sha256(data).hexdigest() != sha256:
        raise conflict
    return data


def source_file(item: dict[str, Any]) -> Path:
    """The file an item's bytes are read from: its source instance if it has one, otherwise (an email, or a document
    added before source instances existed) the original path."""
    if item.get("instance"):
        return source_instances.path_of(item["instance"])
    return Path(item["source_path"])


def _instance_ok(item: dict[str, Any], *, verify: bool = False) -> bool:
    try:
        return fingerprint(source_file(item), verify=verify) == item["sha256"]
    except OSError:
        return False


def original_state(item: dict[str, Any], *, verify: bool = False) -> str:
    """The state of the item's original file compared with what was added: `same`, `changed` or `missing` (missing or
    unreadable). By default it uses the size + modification time memo (cheap enough for every package view); with
    `verify=True` (one item's view) the full content hash, so a same-size change with a restored time shows too."""
    try:
        return "same" if fingerprint(Path(item["source_path"]), verify=verify) == item["sha256"] else "changed"
    except OSError:
        return "missing"


def fingerprint(path: Path, *, verify: bool = False) -> str:
    """The file's content hash. `verify=False`: if the size and modification time were the same at the last
    computation, the remembered value (058: opening a package stays fast even with many documents); `verify=True`:
    always a full computation."""
    st = path.stat()
    key = str(path.resolve())
    if not verify:
        with store.connect() as c:
            row = c.execute("SELECT sha256 FROM file_fingerprints WHERE path=? AND size=? AND mtime_ns=?",
                            (key, st.st_size, st.st_mtime_ns)).fetchone()
        if row is not None:
            return row["sha256"]
    digest = sha256_file(path)
    with store.connect() as c:
        c.execute("INSERT INTO file_fingerprints(path, size, mtime_ns, sha256, checked_at) VALUES (?,?,?,?,?) ON CONFLICT(path)"
                  " DO UPDATE SET size=excluded.size, mtime_ns=excluded.mtime_ns, sha256=excluded.sha256, checked_at=excluded.checked_at",
                  (key, st.st_size, st.st_mtime_ns, digest, _now()))
    return digest


def _canon(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


@store.one_connection
def create_workpackage(*, name: str, source_kind: str, source_ref: str | None,
                       owner: identity.Who | None = None) -> dict[str, Any]:
    """`owner` (decision 065): the creator is responsible for the new package; a nameless (automated) creation has no
    owner. 215: a logic pack without runs waits for its own approval as a human task from now on."""
    with store.connect() as c:
        wp_id = create_workpackage_in(c, name=name, source_kind=source_kind, source_ref=source_ref, owner=owner)
    return get(wp_id)


def create_workpackage_in(c: Any, *, name: str, source_kind: str, source_ref: str | None,
                          owner: identity.Who | None = None) -> str:
    """265 (code review APPW-12): `create_workpackage` in the caller's write transaction; the new package's id."""
    if not name.strip():
        raise explained(ValueError, "name required")
    wp_id = f"wp-{uuid.uuid4().hex[:12]}"
    c.execute("INSERT INTO workpackages(id, name, source_kind, source_ref, revision, created_at, updated_at, owner, owner_id)"
              " VALUES (?,?,?,?,0,?,?,?,?)", (wp_id, name.strip(), source_kind, source_ref, _now(), _now(),
                                              identity.name_of(owner), identity.id_of(owner)))
    human_tasks.package_made(c, wp_id, source_kind)
    return wp_id


# 285: a package's two versions and how each steps: `revision` (a run's input) and `meta_revision` (its own settings)
_VERSION_STEP = {"revision": "revision=revision+1, updated_at=?", "meta_revision": "meta_revision=meta_revision+1"}


def _versioned(c, wp_id: str, column: str, expected: int | None, *, step: bool) -> int:
    """One of the package's versions (`_VERSION_STEP`) inside the caller's transaction: with `expected` (the version the
    caller read), another one is refused (`RevisionConflict`); with `step`, it steps one. Returns the version after."""
    if column not in _VERSION_STEP:
        raise ValueError(f"not a version of a work package: {column!r}")
    row = c.execute(f"SELECT {column} FROM workpackages WHERE id=?", (wp_id,)).fetchone()
    if row is None:
        raise KeyError(wp_id)
    if expected is not None and row[column] != expected:
        raise explained(RevisionConflict, "workpackage {{wp_id}} is at revision {{revision}}, not {{expected_revision}}",
                        wp_id=wp_id, revision=row[column], expected_revision=expected)
    if not step:
        return row[column]
    c.execute(f"UPDATE workpackages SET {_VERSION_STEP[column]} WHERE id=?",
              (_now(), wp_id) if column == "revision" else (wp_id,))
    return row[column] + 1


def _bump(c, wp_id: str, expected_revision: int) -> int:
    return _versioned(c, wp_id, "revision", expected_revision, step=True)


def _begin(c) -> None:
    store.begin_immediate(c)


def packaged_sources(paths: list[Path]) -> set[Path]:
    """063: those of the given files that were ever added to a work package (a removed item counts too). The email
    download uses this to recognise a downloaded email that never made it into a package (e.g. an interrupted
    download)."""
    want = {str(Path(p).resolve()): Path(p) for p in paths}
    keys, found = list(want), set()
    with store.connect() as c:
        for n in range(0, len(keys), 500):  # below SQLite's parameter limit
            chunk = keys[n:n + 500]
            found |= {r["source_path"] for r in c.execute(
                f"SELECT DISTINCT source_path FROM workpackage_items WHERE source_path IN ({','.join('?' * len(chunk))})", chunk)}
    return {want[k] for k in found}


def add_documents(wp_id: str, paths: list[Path], *, expected_revision: int) -> dict[str, Any]:
    """Adds documents in one revision step. A document with identical content appears once; the content hash is pinned
    when it is added."""
    return add_items(wp_id, paths, kind="document", expected_revision=expected_revision)


def add_items(wp_id: str, paths: list[Path], *, kind: str, expected_revision: int,
              parents: dict[Path, str] | None = None) -> dict[str, Any]:
    """Adds items in one revision step (`document`: a document file; `email`: the email's `message.json`, 048 T2;
    `statement_table`: an account's statement file derived from a bank's tabular export, 136).
    The item's identifier is the file's content hash; identical content appears once. `parents` (058 K5.2): the parent
    item's identifier per file — so an email attachment points to its email (the attachment's origin).

    A document is copied into the source instance store as it is added (`jav/documents/source_instances.py`), and its
    fingerprint is that of the copied bytes; an email is hashed in place (it is already the system's own copy). If the
    intake fails, the copies made for it are released again."""
    item_kinds.check([kind])  # 177: the registry knows the kinds (`UnknownItemKind`, a ValueError)
    return add_entries(wp_id, [(Path(p), kind) for p in paths], expected_revision=expected_revision, parents=parents)


def add_entries(wp_id: str, entries: list[tuple[Path, str]], *, expected_revision: int,
                parents: dict[Path, str] | None = None,
                event: tuple[str, identity.Who, dict[str, Any]] | None = None,
                within: Callable[[Any, int, list[str]], None] | None = None) -> dict[str, Any]:
    """`add_items` for items of several kinds in one revision step (140: a statement package holds the statements read
    from exports and the PDF statements together): (path, kind) pairs. `event` (160-C S2): (action, actor, detail)
    written to the package's log in the same transaction. A removed item added again is restored (its removal's who,
    when and why are cleared). `within` (320): called in the same transaction after the items are written, with the
    connection, the new revision and the added items' fingerprints in the order given, so another module's record of
    them (a batch scan split's) is written together with them, or not at all."""
    item_kinds.check([kind for _p, kind in entries])
    parents = {Path(k).resolve(): v for k, v in (parents or {}).items()}
    resolved: list[tuple[Path, str, str | None, str]] = []
    made_again: list[str] = []
    try:
        for p, kind in entries:
            p = Path(p).resolve(strict=True)
            if not p.is_file():
                raise explained(ValueError, "not a file: {{p}}", p=p)
            if item_kinds.of(kind).copied:  # 177: a document and a table statement; an email is hashed in place
                resolved.append((*_document_entry(p), kind))
            else:
                resolved.append((p, sha256_file(p), None, kind))
        with store.connect() as c:
            _begin(c)
            rev = _bump(c, wp_id, expected_revision)
            # 167 (review R-7): a shared copy may have been released since it was made (another package deleted, or
            # another intake failed, while no item referred to it yet). `source_instances.release` deletes only under
            # this write lock, so a copy present now stays until these items are recorded.
            for n, (p, digest, instance, kind) in enumerate(resolved):
                if instance and not source_instances.path_of(instance).is_file():
                    resolved[n] = (p, digest, _copy_again(p, digest, made_again), kind)
            for p, digest, instance, kind in resolved:
                c.execute("INSERT INTO workpackage_items(workpackage_id, item_id, kind, source_path, sha256, added_revision, parent_item_id, instance)"
                          " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(workpackage_id, item_id) DO UPDATE SET removed_revision=NULL,"
                          " removed_at=NULL, removed_by=NULL, removed_by_id=NULL, removed_reason=NULL,"
                          " source_path=excluded.source_path, parent_item_id=COALESCE(workpackage_items.parent_item_id, excluded.parent_item_id),"
                          " instance=COALESCE(workpackage_items.instance, excluded.instance)",
                          (wp_id, digest, kind, str(p), digest, rev, parents.get(p), instance))
            if within is None:  # a module's own intake (`within`) restores its own items
                for guard in _RESTORE_GUARDS:
                    guard(c, wp_id, [digest for _p, digest, _i, _k in resolved])
            else:
                within(c, rev, [digest for _p, digest, _i, _k in resolved])
            if event is not None:
                _event(c, wp_id, event[0], event[1], event[2])
    except BaseException:
        source_instances.release([i for _p, _d, i, _k in resolved if i] + made_again)
        raise
    _follow_up(_AFTER_ADD, wp_id, [{"item_id": digest, "kind": kind, "source_path": str(p)}
                                   for p, digest, _i, kind in resolved])
    return get(wp_id)


# 320: what other modules do after items are added to a package, after the intake's transaction (the batch scan
# split's boundary suggestion is queued); a failure there leaves the intake as it is, and the log names it
_AFTER_ADD: list[Callable[[str, list[dict[str, Any]]], None]] = []


def after_add(hook: Callable[[str, list[dict[str, Any]]], None]) -> None:
    """Registers `hook(wp_id, items)` (fingerprint, kind, source path of each item just added), called after every
    intake; the same hook again is not added twice."""
    if hook not in _AFTER_ADD:
        _AFTER_ADD.append(hook)


_AFTER_RESTORE: list[Callable[[str, list[dict[str, Any]]], None]] = []
_RESTORE_GUARDS: list[Callable[[sqlite3.Connection, str, list[str]], None]] = []
_AFTER_DELETE: list[Callable[[str, list[dict[str, Any]]], None]] = []


def after_delete(hook: Callable[[str, list[dict[str, Any]]], None]) -> None:
    """321: registers `hook(wp_id, items)`, called after a package is deleted (its files beside the store go with it);
    the same hook again is not added twice."""
    if hook not in _AFTER_DELETE:
        _AFTER_DELETE.append(hook)


def register_restore_guard(fn: Callable[[sqlite3.Connection, str, list[str]], None]) -> None:
    """320: a module whose own rows tie a package's items together checks, inside the change's transaction, the items
    about to be back in the package (restored, or added again by an intake); it raises a named error to refuse them.
    The same guard again is not added twice."""
    if fn not in _RESTORE_GUARDS:
        _RESTORE_GUARDS.append(fn)


def after_restore(hook: Callable[[str, list[dict[str, Any]]], None]) -> None:
    """320: registers `hook(wp_id, items)`, called after removed items are restored (as `after_add`)."""
    if hook not in _AFTER_RESTORE:
        _AFTER_RESTORE.append(hook)


def _follow_up(hooks: list[Callable[[str, list[dict[str, Any]]], None]], wp_id: str, items: list[dict[str, Any]]) -> None:
    """Runs other modules' follow-ups after the change's transaction; a failure leaves the change as it is, logged."""
    for hook in hooks:
        try:
            hook(wp_id, items)
        except Exception as exc:  # noqa: BLE001 - the items are recorded; a follow-up's failure is named, not the change's
            _log.warning("after changing the items of %s, %s failed: %s: %s", wp_id, getattr(hook, "__module__", hook),
                         type(exc).__name__, exc, exc_info=True)


def _copy_again(p: Path, digest: str, made: list[str]) -> str:
    """167 (review R-7): the copy of a document being added was released before its item was recorded: it is made
    again from the original, inside the intake's transaction (`made` collects it, for release if the intake fails).
    An original that no longer has the content first copied is refused (`SourceChanged`)."""
    try:
        again, rel = source_instances.freeze(p, max_bytes=max_source_bytes())
    except source_instances.InstanceTooLarge as exc:
        raise explained(SourceChanged, "{{name}} changed while it was being added; add it again", name=p.name) from exc
    made.append(rel)
    if again != digest:
        raise explained(SourceChanged, "{{name}} changed while it was being added; add it again", name=p.name)
    return rel


def _document_entry(p: Path) -> tuple[Path, str, str | None]:
    """(path, fingerprint, source instance) of a document being added. 085 (re-audit A03): a document over the input
    limit is not copied (it could fill the disk before any check); it is added with the fingerprint of the original
    and no instance, and processing stops it with the named size error. The copy also stops at the limit, should the
    file grow while it is copied."""
    limit = max_source_bytes()
    if p.stat().st_size <= limit:
        try:
            return (p, *source_instances.freeze(p, max_bytes=limit))
        except source_instances.InstanceTooLarge:  # it grew past the limit while it was copied: added without a copy
            pass
    return p, sha256_file(p), None


def _addable(wp_id: str) -> dict[str, Any]:
    """160-C S2: a package whose items come from its own survey, or that has none, is added to in its own way (176: its
    logic pack says so)."""
    wp = get(wp_id)
    pack = logic_packs.of(wp["source_kind"])
    if pack is not None and pack.add_refusal:
        raise ValueError(pack.add_refusal)
    rule = package_rule(wp_id)  # 231 (C3b5a): or its named rule
    if rule is not None and rule.add_refusal:
        raise ValueError(rule.add_refusal)
    return wp


def _held_items(wp_id: str) -> dict[str, int | None]:
    """Every item the package ever held, with its removal revision (None: in use)."""
    with store.connect() as c:
        return {r["item_id"]: r["removed_revision"] for r in c.execute(
            "SELECT item_id, removed_revision FROM workpackage_items WHERE workpackage_id=?", (wp_id,))}


def add_to_package(wp_id: str, paths: list[Path], *, expected_revision: int, actor: identity.Who, exclude: Iterable[str] = (),
                   restore: Iterable[str] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """160-C S2: documents a person adds to an existing package, by content: a new one is added, one already in the
    package changes nothing, and a removed one is restored. Only an actual change takes a revision step, and it is
    logged (`items_add`) in the same transaction. Returns the package and what happened, with the names of the
    documents a live run of another package has already processed (a warning: the same file may be counted twice
    later, e.g. by the duplicate check or the reconciliation).

    168 (plan F-item-list-and-adding): what the person unticked in the preview (`preview_additions`) stays out: the
    new documents whose content hash is in `exclude`, and, when `restore` is given, every removed one not in it (the
    preview leaves a removed document unticked, so adding a folder again does not quietly bring back what was taken
    out on purpose). These are counted as `left_out`."""
    wp = _addable(wp_id)
    files = list(dict.fromkeys(Path(p).resolve(strict=True) for p in paths))
    digests = {p: sha256_file(p) for p in files}
    state = _held_items(wp_id)
    skip, back = set(exclude), None if restore is None else set(restore)
    seen: set[str] = set()
    added, restored, already, left_out = [], [], 0, 0
    for p in files:
        d = digests[p]
        if d in seen:
            continue
        seen.add(d)
        if d not in state:
            if d in skip:
                left_out += 1
            else:
                added.append(p)
        elif state[d] is not None:
            if back is None or d in back:
                restored.append(p)
            else:
                left_out += 1
        else:
            already += 1
    summary = {"added": len(added), "already": already, "restored": len(restored), "left_out": left_out}
    changed = added + restored
    if changed:
        wp = add_entries(wp_id, [(p, "document") for p in changed], expected_revision=expected_revision,
                         event=("items_add", actor, summary))
    elsewhere = _processed_live_elsewhere(wp_id, [digests[p] for p in changed])
    return wp, {**summary, "processed_elsewhere": [p.name for p in changed if digests[p] in elsewhere]}


PREVIEW_OTHER_NAMES = 20  # the other files named in a preview; the rest only counted


def preview_additions(wp_id: str, paths: Iterable[Path], *, others: Iterable[Path] = (), root: Path | None = None) -> dict[str, Any]:
    """168 (plan F-item-list-and-adding; the legacy V4 upload page's selection preview): what adding `paths` to the
    package would do, without writing anything. Each document is `new`, `already` in the package, `removed` from it
    (restored only when ticked), or `repeated` (the same content earlier in the selection); `elsewhere` marks one a
    live run of another package has processed. A file that is not a document is left out and named (`others`, with the
    other files of a folder the caller collected). `root`: the folder the files came from (each file's `folder` is its
    subfolder, '' for the folder itself)."""
    _addable(wp_id)
    docs: list[Path] = []
    skipped = list(others)
    for p in dict.fromkeys(Path(x).resolve(strict=True) for x in paths):
        (docs if p.suffix.lower() in DOCUMENT_SUFFIXES else skipped).append(p)
    digests = {p: sha256_file(p) for p in docs}
    state = _held_items(wp_id)
    elsewhere = _processed_live_elsewhere(wp_id, sorted(set(digests.values())))
    base = Path(root).resolve() if root else None
    seen: set[str] = set()
    files = []
    for p in docs:
        d = digests[p]
        kind = "repeated" if d in seen else "new" if d not in state else "already" if state[d] is None else "removed"
        seen.add(d)
        folder = p.parent.relative_to(base).as_posix() if base and p.is_relative_to(base) else str(p.parent)
        files.append({"path": str(p), "name": p.name, "folder": "" if folder == "." else folder, "item_id": d,
                      "state": kind, "elsewhere": d in elsewhere})
    counts = {k: sum(f["state"] == k for f in files) for k in ("new", "already", "removed", "repeated")}
    counts["elsewhere"] = sum(f["elsewhere"] and f["state"] in ("new", "removed") for f in files)
    return {"files": files, "counts": counts, "folder": str(base) if base else None,
            "others": {"count": len(skipped), "names": [Path(p).name for p in skipped[:PREVIEW_OTHER_NAMES]]}}


def _processed_live_elsewhere(wp_id: str, digests: list[str]) -> set[str]:
    """160-C S2: the content hashes among `digests` that a live run of another package has processed (`processed_live`,
    without this package's own runs)."""
    found: set[str] = set()
    with store.connect() as c:
        for i in range(0, len(digests), 500):
            chunk = digests[i:i + 500]
            found |= {r["item_id"] for r in c.execute(
                "SELECT DISTINCT ri.item_id FROM run_items ri JOIN runs r ON r.run_id=ri.run_id WHERE r.mode='apply'"
                f" AND ri.status='done' AND r.workpackage_id<>? AND ri.item_id IN ({','.join('?' * len(chunk))})", (wp_id, *chunk))}
    return found


def remove_item(wp_id: str, item_id: str, *, expected_revision: int, actor: identity.Who, reason: str) -> dict[str, Any]:
    """160-C S1 (decision 163 D2, D3): a virtual removal by a named person with a reason, logged. The item stays out
    of the package's next runs; a run already started keeps it in its frozen input, and `restore_item` brings it back."""
    return _remove(wp_id, [item_id], expected_revision=expected_revision, actor=actor, reason=reason,
                   event=("item_remove", {"item_id": item_id}))


def remove_items(wp_id: str, item_ids: Iterable[str], *, expected_revision: int, actor: identity.Who, reason: str) -> dict[str, Any]:
    """168 (plan F-item-list-and-adding): several items removed with one reason in one revision step and one log event
    (`items_remove`), e.g. a folder added by mistake. All or nothing: an item not in use (`KeyError`) changes nothing."""
    ids = list(dict.fromkeys(item_ids))
    if not ids:
        raise explained(ValueError, "choose at least one item")
    return _remove(wp_id, ids, expected_revision=expected_revision, actor=actor, reason=reason,
                   event=("items_remove", {"item_ids": ids}))


def _remove(wp_id: str, ids: list[str], *, expected_revision: int, actor: identity.Who, reason: str,
            event: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    reason = reason.strip()
    if not reason:
        raise explained(ValueError, "a reason is required to remove an item")
    with store.connect() as c:
        _begin(c)
        rev = _bump(c, wp_id, expected_revision)  # first: a stale page gets a conflict, not "not found"
        in_use = {r["item_id"] for r in c.execute(
            "SELECT item_id FROM workpackage_items WHERE workpackage_id=? AND removed_revision IS NULL", (wp_id,))}
        if missing := [i for i in ids if i not in in_use]:
            raise KeyError(missing[0])
        mark_removed(c, wp_id, ids, rev, actor=actor, reason=reason)
        _event(c, wp_id, event[0], actor, {**event[1], "reason": reason})
    return get(wp_id)


def mark_removed(c: Any, wp_id: str, ids: Iterable[str], rev: int, *, actor: identity.Who, reason: str) -> None:
    """Marks items removed at revision `rev` by `actor` with `reason`, in the caller's write transaction (`_remove`;
    320: a batch scan split's parts, when the split is made again or undone)."""
    now = _now()
    by, by_id = identity.name_of(actor), identity.id_of(actor)
    c.executemany("UPDATE workpackage_items SET removed_revision=?, removed_at=?, removed_by=?, removed_by_id=?,"
                  " removed_reason=? WHERE workpackage_id=? AND item_id=? AND removed_revision IS NULL",
                  [(rev, now, by, by_id, reason, wp_id, i) for i in ids])


def mark_split(c: Any, wp_id: str, item_id: str, rev: int | None) -> None:
    """320: the item is split into parts at revision `rev` (None: not any more), in the caller's write transaction. A
    split item stays in the package, but no run reads it and its results do not count, as a removed item's
    (`jav/app/item_split.py`)."""
    c.execute("UPDATE workpackage_items SET split_revision=? WHERE workpackage_id=? AND item_id=?", (rev, wp_id, item_id))


def in_revision(wp_id: str, expected_revision: int, step: Callable[[Any, int], None]) -> dict[str, Any]:
    """320: `step(connection, new revision)` as one revision step of the package's input, under the write lock (a stale
    page gets a conflict first); returns the package. For another module's change of the items (undoing a batch scan
    split), which writes its own record and the package's log in the same transaction."""
    with store.connect() as c:
        _begin(c)
        rev = _bump(c, wp_id, expected_revision)
        step(c, rev)
    return get(wp_id)


def restore_item(wp_id: str, item_id: str, *, expected_revision: int, actor: identity.Who) -> dict[str, Any]:
    """160-C S1 (decision 163 D3): a removed item is back in the package, logged; it takes part in the next run."""
    return _restore(wp_id, [item_id], expected_revision=expected_revision, actor=actor, event=("item_restore", {"item_id": item_id}))


def restore_items(wp_id: str, item_ids: Iterable[str], *, expected_revision: int, actor: identity.Who) -> dict[str, Any]:
    """168: several removed items back in the package in one revision step, logged once (`items_restore`)."""
    ids = list(dict.fromkeys(item_ids))
    if not ids:
        raise explained(ValueError, "choose at least one item")
    return _restore(wp_id, ids, expected_revision=expected_revision, actor=actor, event=("items_restore", {"item_ids": ids}))


def _restore(wp_id: str, ids: list[str], *, expected_revision: int, actor: identity.Who, event: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    with store.connect() as c:
        _begin(c)
        _bump(c, wp_id, expected_revision)
        removed = {r["item_id"] for r in c.execute(
            "SELECT item_id FROM workpackage_items WHERE workpackage_id=? AND removed_revision IS NOT NULL", (wp_id,))}
        if missing := [i for i in ids if i not in removed]:
            raise KeyError(missing[0])
        for guard in _RESTORE_GUARDS:
            guard(c, wp_id, ids)
        c.executemany("UPDATE workpackage_items SET removed_revision=NULL, removed_at=NULL, removed_by=NULL,"
                      " removed_by_id=NULL, removed_reason=NULL WHERE workpackage_id=? AND item_id=?",
                      [(wp_id, i) for i in ids])
        _event(c, wp_id, event[0], actor, event[1])
    wp = get(wp_id)
    _follow_up(_AFTER_RESTORE, wp_id, [i for i in wp["items"] if i["item_id"] in set(ids)])
    return get(wp_id) if _AFTER_RESTORE else wp


def removed_items(wp_id: str) -> list[dict[str, Any]]:
    """160-C S1: the package's removed items with who removed them, when and why (shown behind a switch)."""
    with store.connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT item_id, kind, source_path, sha256, added_revision, parent_item_id, instance, removed_revision,"
            " removed_at, removed_by, removed_reason FROM workpackage_items WHERE workpackage_id=? AND removed_revision IS NOT NULL"
            " ORDER BY source_path", (wp_id,))]


def folder_documents(folder: Path, *, suffixes: tuple[str, ...] = DOCUMENT_SUFFIXES, recursive: bool = False,
                     exclude: Iterable[Path] = ()) -> list[Path]:
    """The documents of a folder, in path order: by default its direct contents only; with `recursive` (081) every
    subfolder too, except the folders in `exclude` (the caller passes the output folder of the named copies, so they do
    not come back as new documents). A link pointing outside the folder is left out."""
    return folder_contents(folder, suffixes=suffixes, recursive=recursive, exclude=exclude)[0]


def folder_contents(folder: Path, *, suffixes: tuple[str, ...] = DOCUMENT_SUFFIXES, recursive: bool = False,
                    exclude: Iterable[Path] = ()) -> tuple[list[Path], list[Path]]:
    """`folder_documents` and, beside them, the folder's other files under the same rules (168: a preview names what it
    leaves out), each in path order."""
    folder = Path(folder)
    if not folder.is_dir():
        raise explained(ValueError, "folder does not exist: {{folder}}", folder=folder)
    root = folder.resolve(strict=True)
    skip = [Path(p).resolve() for p in exclude]
    found = root.rglob("*") if recursive else root.iterdir()
    files: list[Path] = []
    others: list[Path] = []
    for p in found:
        if not p.is_file():
            continue
        rp = p.resolve()
        inside = rp.parent == root if not recursive else rp.is_relative_to(root)
        if inside and not any(rp.is_relative_to(s) for s in skip):
            (files if p.suffix.lower() in suffixes else others).append(p)
    for paths in (files, others):
        paths.sort(key=lambda p: p.relative_to(root).as_posix().lower())
    return files, others


@store.one_connection
def create_from_folder(folder: Path, *, name: str | None = None, suffixes: tuple[str, ...] = DOCUMENT_SUFFIXES,
                       owner: identity.Who | None = None, recursive: bool = False, exclude: Iterable[Path] = (),
                       only: Iterable[Path] | None = None) -> dict[str, Any]:
    """Work package from the documents of a folder (`folder_documents`); with `only` (147) just those of them."""
    files = folder_documents(folder, suffixes=suffixes, recursive=recursive, exclude=exclude)
    if only is not None:
        wanted = {Path(p).resolve() for p in only}
        files = [p for p in files if p.resolve() in wanted]
    root = Path(folder).resolve(strict=True)
    wp = create_workpackage(name=name or root.name, source_kind="folder", source_ref=str(root), owner=owner)
    return fill_new(wp, lambda: add_documents(wp["id"], files, expected_revision=0)) if files else wp


def processed_live(digests: Iterable[str]) -> set[str]:
    """147: the content hashes among `digests` whose document a live run has processed (an item done in an `apply`
    run). A trial run's item or a failed one does not count."""
    wanted = sorted(set(digests))
    found: set[str] = set()
    with store.connect() as c:
        for i in range(0, len(wanted), 500):
            chunk = wanted[i:i + 500]
            found |= {r["item_id"] for r in c.execute(
                "SELECT DISTINCT ri.item_id FROM run_items ri JOIN runs r ON r.run_id=ri.run_id WHERE r.mode='apply'"
                f" AND ri.status='done' AND ri.item_id IN ({','.join('?' * len(chunk))})", chunk)}
    return found


def unprocessed(paths: Iterable[Path]) -> tuple[list[Path], list[Path]]:
    """147: the documents no live run has processed yet, and those one has (by content), each in the given order."""
    paths = list(paths)
    digests = {p: fingerprint(p) for p in paths}
    seen = processed_live(digests.values())
    return [p for p in paths if digests[p] not in seen], [p for p in paths if digests[p] in seen]


def create_from_files(paths: list[Path], *, name: str, owner: identity.Who | None = None) -> dict[str, Any]:
    """Work package from the given files (possibly from several folders), in one revision step (040 K3: live trial,
    selection in the UI)."""
    if not paths:
        raise explained(ValueError, "at least one file is required")
    wp = create_workpackage(name=name, source_kind="manual", source_ref=None, owner=owner)
    return fill_new(wp, lambda: add_documents(wp["id"], list(paths), expected_revision=0))


def create_with_items(*, name: str, source_kind: str, source_ref: str | None, owner: identity.Who | None,
                      entries: list[tuple[Path, str]]) -> dict[str, Any]:
    """140: a new package of its own kind filled with (path, kind) items in one revision step; a failed intake leaves
    no empty package behind."""
    wp = create_workpackage(name=name, source_kind=source_kind, source_ref=source_ref, owner=owner)
    return fill_new(wp, lambda: add_entries(wp["id"], entries, expected_revision=0))


def fill_new(wp: dict[str, Any], fill: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """063: fills the new package; if adding fails (e.g. a locked file), the empty package does not stay in the
    list. 185: a domain's own way of filling a new package uses it too (`statement_package.create_from_statement_table`)."""
    try:
        return fill()
    except Exception:
        with store.connect() as c:
            c.execute("DELETE FROM workpackages WHERE id=? AND NOT EXISTS (SELECT 1 FROM workpackage_items WHERE workpackage_id=?)",
                      (wp["id"], wp["id"]))
        raise


@store.one_connection
def person_owner(wp: dict[str, Any]) -> str | None:
    """231 (U1): the package's owner when a person owns it; None when nobody or a machine does (a case the email intake
    started before its owner was the email package's: a letter of it is signed by nobody rather than by the machine)."""
    owner, owner_id = wp.get("owner"), str(wp.get("owner_id") or "")
    return None if not owner or owner_id.startswith("machine:") else str(owner)


def get(wp_id: str) -> dict[str, Any]:
    with store.connect() as c:
        row = c.execute("SELECT * FROM workpackages WHERE id=?", (wp_id,)).fetchone()
        if row is None:
            raise KeyError(wp_id)
        items = [dict(r) for r in c.execute(
            "SELECT item_id, kind, source_path, sha256, added_revision, parent_item_id, instance, split_revision"
            " FROM workpackage_items WHERE workpackage_id=? AND removed_revision IS NULL ORDER BY source_path", (wp_id,))]
    for i in items:  # 058 K5.2: only an attachment has a parent (the shape of old items is unchanged); 320: likewise
        for optional in ("parent_item_id", "split_revision"):  # only a split original has its split's revision
            value = i.pop(optional)
            if value:
                i[optional] = value
    return {**dict(row), "items": items, "assignment": work_recipes.current_assignment(wp_id)}


def list_workpackages(*, include_archived: bool = False) -> list[dict[str, Any]]:
    """The list of work packages; a hidden (archived) package only on request (058)."""
    where = "" if include_archived else " WHERE w.status <> 'archived'"
    with store.connect() as c:
        rows = c.execute(
            "SELECT w.*, (SELECT COUNT(*) FROM workpackage_items i WHERE i.workpackage_id=w.id AND i.removed_revision IS NULL) items,"
            " (SELECT recipe_id FROM recipe_assignments a WHERE a.workpackage_id=w.id ORDER BY revision DESC LIMIT 1) recipe_id,"
            " (SELECT run_id FROM runs r WHERE r.workpackage_id=w.id ORDER BY created_at DESC, rowid DESC LIMIT 1) last_run_id"
            f" FROM workpackages w{where} ORDER BY w.created_at DESC, w.rowid DESC").fetchall()
    return [dict(r) for r in rows]


def run_briefs(runs: Iterable[str | None]) -> dict[str, dict[str, Any]]:
    """169: each given run's mode, approval and start, and its package's id and name, in one query (a reconciliation
    package's item list names where each input comes from)."""
    ids = sorted({r for r in runs if r})
    if not ids:
        return {}
    with store.connect() as c:
        return {r["run_id"]: dict(r) for r in c.execute(
            "SELECT r.run_id, r.mode, r.approval, r.created_at, r.workpackage_id, w.name AS workpackage_name FROM runs r"
            f" JOIN workpackages w ON w.id = r.workpackage_id WHERE r.run_id IN ({','.join('?' * len(ids))})", ids)}


def approved_runs(runs: Iterable[str | None]) -> set[str]:
    """The approved ones of the given runs (a document's source counts only from an approved run)."""
    ids = sorted({r for r in runs if r})
    if not ids:
        return set()
    with store.connect() as c:
        return {r["run_id"] for r in c.execute(
            f"SELECT run_id FROM runs WHERE approval IS NOT NULL AND run_id IN ({','.join('?' * len(ids))})", ids)}


# 175 (plan 170 E4): the package log's own actions; the other modules register theirs (`jav/core/activity_kinds.py`)
activity_kinds.register_events("package", ("rename", "owner", "archive", "restore", "delete", "items_add", "item_remove",
                                           "items_remove", "item_restore", "items_restore", "run_cancel", "run_supersede",
                                           "retyped"),  # 231 (C0): taken over as a process pack's case
                               __name__)


def _event(c, wp_id: str, action: str, actor: identity.Who, detail: dict[str, Any] | None = None) -> None:
    activity_kinds.check_event("package", action)  # an action no module registered is refused
    c.execute("INSERT INTO workpackage_events(workpackage_id, action, actor, actor_id, detail, created_at)"
              " VALUES (?,?,?,?,?,?)",
              (wp_id, action, identity.name_of(actor), identity.id_of(actor), _canon(detail) if detail else None, _now()))


def retype_in(c, wp_id: str, *, source_kind: str, source_ref: str | None, actor: identity.Who) -> dict[str, Any]:
    """231 (plan stage C, C0): the package becomes another kind under its own id (a package taken over as a process
    pack's case), in the caller's transaction; its log records the kind it had. Returns the kind and reference it had
    (KeyError: no such package)."""
    row = c.execute("SELECT source_kind, source_ref FROM workpackages WHERE id=?", (wp_id,)).fetchone()
    if row is None:
        raise KeyError(wp_id)
    before = {"source_kind": row["source_kind"], "source_ref": row["source_ref"]}
    c.execute("UPDATE workpackages SET source_kind=?, source_ref=?, revision=revision+1, updated_at=? WHERE id=?",
              (source_kind, source_ref, _now(), wp_id))
    _event(c, wp_id, "retyped", actor, {"from": before, "to": {"source_kind": source_kind, "source_ref": source_ref}})
    return before


def record_event(c, wp_id: str, action: str, actor: identity.Who, detail: dict[str, Any] | None = None) -> None:
    """131: an event of another module on the package (a reconciliation package's decisions), in the package's log, in
    the caller's transaction."""
    _event(c, wp_id, action, actor, detail)


@dataclass(frozen=True)
class PackageRule:
    """140: what a package kind adds to the processing of its items, registered by the kind's module as part of its
    logic pack (176, `jav/app/logic_packs.py`; the worker asks it; the runtime never imports an application module).

    - `after_detection(run, item, detected)`: called once a document's type is recognised, before its extraction.
      None lets the item go on as in any package; a list stops it there, and its to-do reasons are raised on the item
      (an empty list: the detection's own to-dos stand for it).
    - `after_item(run, item)`: called when an item's flow has finished; the to-do reasons it returns are raised on the
      item.
    - `after_approval(run)` (153): called once a live run of the package is approved, after the approval is recorded; a
      failure is logged and never undoes the approval.

    231 (plan stage C, C3b5a): what a package of the rule is beyond its processing, as a logic pack gave it for its kind
    (a package names its rule by data, in its scope's part `rule`, so no kind of its own is needed):
    - `page(wp_id)`: the rule's part of the package's page.
    - `own_scope`: the package's scope is the rule's (a person can neither give nor take it).
    - `add_refusal`: why the shared adding of documents refuses the package; `adds`: how the package's page adds to it
      (`documents`: the shared way; `own`: the rule's own way, its page part).
    - `take_files(wp_id, paths, expected_revision, actor)` and `make_with_files(name, paths, scope, actor)`: how another
      domain (the email routing) adds files to such a package, or makes a new one with them, in the rule's way."""

    after_detection: Callable[[dict[str, Any], dict[str, Any], Any], list[str] | None] | None = None
    after_item: Callable[[dict[str, Any], dict[str, Any]], list[str]] | None = None
    after_approval: Callable[[dict[str, Any]], None] | None = None
    page: Callable[[str], dict[str, Any]] | None = None
    own_scope: bool = False
    add_refusal: str | None = None
    adds: str = "documents"
    take_files: Callable[..., None] | None = None
    make_with_files: Callable[..., str] | None = None


# 231 (plan stage C, C3b1): package rules by name, registered by the domain that writes them; a plain processing
# package runs by the one its stored scope names (`RULE_PART`), so a process pack's step can own a package that reads
# statements without a kind of its own
RULE_PART = "rule"
_RULES: dict[str, PackageRule] = {}


def register_rule(name: str, rule: PackageRule) -> None:
    """231 (C3b1): a package rule by its name; the same one again adds nothing, another one of the same name is an
    error."""
    known = _RULES.get(name)
    if known is not None and known is not rule:
        raise ValueError(f"a package rule named {name!r} is registered already")
    _RULES[name] = rule


def rule_named(name: str) -> PackageRule:
    """231 (C3b1): the package rule of this name (`KeyError` for an unknown one)."""
    try:
        return _RULES[name]
    except KeyError:
        raise KeyError(f"no package rule named {name!r}") from None


def rule_names() -> list[str]:
    return sorted(_RULES)


def rule_name(wp_id: str, c: sqlite3.Connection | None = None) -> str | None:
    """231 (C3b5a): the name of the rule the package's stored scope names (`RULE_PART`), if any."""
    if c is None:
        with store.connect() as own:
            return rule_name(wp_id, own)
    scope = c.execute("SELECT parts FROM workpackage_scopes WHERE workpackage_id=?", (wp_id,)).fetchone()
    return (json.loads(scope["parts"] or "{}") if scope else {}).get(RULE_PART)


def package_rule(wp_id: str) -> PackageRule | None:
    """The rule of the package's kind, if its logic pack has one; 231 (C3b1) else the one its stored scope names
    (`RULE_PART`), if any."""
    with store.connect() as c:
        row = c.execute("SELECT source_kind FROM workpackages WHERE id=?", (wp_id,)).fetchone()
        if row is None:
            return None
        pack = logic_packs.of(row["source_kind"])
        if pack is not None and pack.rule is not None:
            return pack.rule
        scope = c.execute("SELECT parts FROM workpackage_scopes WHERE workpackage_id=?", (wp_id,)).fetchone()
    name = (json.loads(scope["parts"] or "{}") if scope else {}).get(RULE_PART)
    return rule_named(name) if name else None


def raise_item_reasons(run_id: str, item: dict[str, Any], reasons: list[str], *, producer: str) -> None:
    """140: to-do reasons on a run's item, raised under the item's flow identifier (they count as this run's own)."""
    if reasons:
        kind, subject = work_runs.review_subject(item)
        store.review_enqueue(subject_kind=kind, subject_id=subject, run_id=work_runs.flow_run_id(run_id, item["item_id"]),
                             reasons=reasons, producer=producer)


_DELETE_GUARDS: list[Callable[[sqlite3.Connection, str], None]] = []


def register_delete_guard(fn: Callable[[sqlite3.Connection, str], None]) -> None:
    """131: a module with its own rows for a package checks a deletion inside its transaction: it raises `NotReady` to
    refuse it, or deletes its rows. 173: a repeated registration adds nothing. 176: a guard for one kind of package (a
    reconciliation package's scope) belongs to its logic pack; this one is asked for every package (a workflow's
    step)."""
    if fn not in _DELETE_GUARDS:
        _DELETE_GUARDS.append(fn)


def bump_meta(c: sqlite3.Connection, wp_id: str, expected_meta_revision: int | None) -> int:
    """285 (S3, the last writer no longer wins): inside the caller's transaction, the package's own settings step one version; with
    `expected_meta_revision` (the version the person's page read) a change made meanwhile is refused instead of
    overwritten (`RevisionConflict`, the package's conflict message). None: a change of the system's own (a routing, a
    clean-up), never checked. Returns the new version."""
    return _versioned(c, wp_id, "meta_revision", expected_meta_revision, step=True)


def check_meta(c: sqlite3.Connection, wp_id: str, expected_meta_revision: int | None) -> int:
    """285: `bump_meta`'s check alone, for a change whose own write steps the version (a scope, `package_scope.save`)."""
    return _versioned(c, wp_id, "meta_revision", expected_meta_revision, step=False)


def step_meta(c: sqlite3.Connection, wp_id: str) -> None:
    """285: a write of the package's own settings steps their version, never checked (`package_scope.save` and
    `remove`, whoever calls them: a person, a routing, a process), so a person's page read before it is refused."""
    c.execute(f"UPDATE workpackages SET {_VERSION_STEP['meta_revision']} WHERE id=?", (wp_id,))


def _set_wp(wp_id: str, action: str, actor: identity.Who, *, ids: dict[str, str | None] | None = None,
            expected_meta_revision: int | None = None, **fields: Any) -> dict[str, Any]:
    """`fields` are written and logged; `ids` (229: the owner's stable id) are written beside them, not logged. 285:
    against the version of the package's own settings the page read (`bump_meta`)."""
    written = {**fields, **(ids or {})}
    cols = ", ".join(f"{k}=?" for k in written)
    with store.connect() as c:
        _begin(c)
        before = c.execute("SELECT name, status, owner FROM workpackages WHERE id=?", (wp_id,)).fetchone()
        if before is None:
            raise KeyError(wp_id)
        bump_meta(c, wp_id, expected_meta_revision)
        c.execute(f"UPDATE workpackages SET {cols}, updated_at=? WHERE id=?", (*written.values(), _now(), wp_id))
        _event(c, wp_id, action, actor, {"before": dict(before), "after": fields})
        if "owner" in fields:
            human_tasks.package_owner_changed(c, wp_id)
    return get(wp_id)


def set_owner(wp_id: str, owner: identity.Who | None, *, actor: identity.Who,
              expected_meta_revision: int | None = None) -> dict[str, Any]:
    """061: the person responsible for the package (None: nobody). Not part of the run's input, so it does not bump
    the revision; logged. 215: the package's open human tasks go to whom the owner's rule names now. 229: with the
    owner's stable id. 285: against the version of the package's own settings the page read."""
    return _set_wp(wp_id, "owner", actor, owner=identity.name_of(owner), ids={"owner_id": identity.id_of(owner)},
                   expected_meta_revision=expected_meta_revision)


def archive_workpackage(wp_id: str, *, actor: identity.Who, expected_meta_revision: int | None = None) -> dict[str, Any]:
    """Hides the package from the list: the runs, the call log and the results are kept; the package can still be
    opened directly."""
    return _set_wp(wp_id, "archive", actor, status="archived", expected_meta_revision=expected_meta_revision)


def restore_workpackage(wp_id: str, *, actor: identity.Who, expected_meta_revision: int | None = None) -> dict[str, Any]:
    return _set_wp(wp_id, "restore", actor, status="open", expected_meta_revision=expected_meta_revision)


def rename_workpackage(wp_id: str, name: str, *, actor: identity.Who,
                       expected_meta_revision: int | None = None) -> dict[str, Any]:
    name = name.strip()
    if not name or len(name) > 200:
        raise explained(ValueError, "name must be 1-200 characters")
    return _set_wp(wp_id, "rename", actor, name=name, expected_meta_revision=expected_meta_revision)


def workpackage_events(wp_id: str) -> list[dict[str, Any]]:
    with store.connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM workpackage_events WHERE workpackage_id=? ORDER BY rowid", (wp_id,))]


def delete_workpackage(wp_id: str, *, actor: identity.Who, expected_revision: int | None = None,
                       expected_meta_revision: int | None = None) -> None:
    """Permanent deletion only for a package without runs (one with runs can only be hidden, because the call log and
    the results refer to it). The items' original files stay where they are; their source instances are released
    unless another item still refers to them. 285: with the versions the person's page read (its items' and its own
    settings'), a package changed meanwhile is not deleted (`RevisionConflict`)."""
    with store.connect() as c:
        _begin(c)
        row = c.execute("SELECT name, source_kind, source_ref FROM workpackages WHERE id=?", (wp_id,)).fetchone()
        if row is None:
            raise KeyError(wp_id)
        _versioned(c, wp_id, "revision", expected_revision, step=False)
        bump_meta(c, wp_id, expected_meta_revision)
        if c.execute("SELECT 1 FROM runs WHERE workpackage_id=? LIMIT 1", (wp_id,)).fetchone() is not None:
            raise explained(NotReady, "a work package with runs can only be archived",
                            [{"code": "has_runs", "message": display.text("The batch has runs: it can only be hidden.")}])
        rows = c.execute("SELECT item_id, kind, source_path, instance FROM workpackage_items WHERE workpackage_id=?",
                         (wp_id,)).fetchall()
        pack = logic_packs.of(row["source_kind"])  # 176: an unknown kind is refused, not deleted unguarded
        if pack is not None and pack.delete_guard is not None:  # 131: a reconciliation with decisions is hidden
            pack.delete_guard(c, wp_id)
        for guard in _DELETE_GUARDS:  # 153: a package of an open workflow's step is hidden
            guard(c, wp_id)
        for table in ("workpackage_items", "recipe_assignments"):
            c.execute(f"DELETE FROM {table} WHERE workpackage_id=?", (wp_id,))
        c.execute("DELETE FROM workpackages WHERE id=?", (wp_id,))
        _event(c, wp_id, "delete", actor, {**dict(row), "items": len(rows)})
        human_tasks.package_deleted(c, wp_id, actor)  # 215
    try:
        source_instances.release(r["instance"] for r in rows if r["instance"])
    finally:  # 321: the package is gone either way, so its files beside the store go too
        _follow_up(_AFTER_DELETE, wp_id, [{"item_id": r["item_id"], "kind": r["kind"], "source_path": r["source_path"]}
                                          for r in rows])
