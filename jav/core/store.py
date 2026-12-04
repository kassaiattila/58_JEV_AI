"""Durable store: SQLite (`store/jav.sqlite`, git-ignored - contains PII).

Core tables (ROADMAP §2): documents, datapoints, review_queue, ledger, golden_labels. A module's own tables are
registered by it (`register_schema`); 209 (plan G-process-core R2c): the email domain's too
(`jav/domains/email/email_store.py`).
Schema version in the `meta` table; extensions are additive only (new column / table), never a destructive migration.
Simple function API, no ORM: every writer function is one transaction.
"""

from __future__ import annotations

import functools
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, ParamSpec, TypeVar

from jav.core import identity, observability
from jav.core.config import STORE_PATH
from jav.core.clock import utc_stamp as _now

# 231 (stage E, E3): the version of the store's layout this program sets up; a release raises it when it adds a
# change an earlier program cannot work with (2: the work queue's claiming process, the defaults' and the letter
# frames' versions). A store a newer program set up stops this one before it writes (`SchemaTooNew`).
SCHEMA_VERSION = 2
P = ParamSpec("P")
R = TypeVar("R")
_scoped_path: ContextVar[Path | None] = ContextVar("jav_scoped_store", default=None)
_read_only: ContextVar[bool] = ContextVar("jav_read_only_store", default=False)

# 189: how firmly SQLite puts a write on disk before it returns (`PRAGMA synchronous`). None keeps SQLite's own setting,
# which the application uses. The test suite sets "OFF" (tests/conftest.py): its stores are temporary files, so a write
# lost in a crash costs nothing there, while waiting for the disk took about a third of the suite's time.
SYNCHRONOUS: str | None = None

# 231 (stage E): how long a connection waits for the lock that switches a fresh store to WAL (`_wal`)
WAL_WAIT_S = 30.0


def tune(conn: sqlite3.Connection) -> None:
    """Applies `SYNCHRONOUS` to a connection that writes: the store's own, and the process state's
    (`jav/flows/persistence.py`)."""
    if SYNCHRONOUS is not None:
        conn.execute(f"PRAGMA synchronous={SYNCHRONOUS}")


class StoreMissing(FileNotFoundError):
    """A read-only look (`read_only`) at a store that does not exist yet, e.g. in a fresh clone before the first run."""


class ForeignStore(RuntimeError):
    """231 (stage E, E2): the store belongs to another installation than the start-up description names."""


class SchemaTooNew(RuntimeError):
    """231 (stage E, E3): a newer program set the store up (its schema version is above this program's)."""


def _schema_in(conn: sqlite3.Connection) -> int | None:
    """The schema version a store records (None: none yet)."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.OperationalError:
        return None
    return int(row[0]) if row and str(row[0]).isdigit() else None


def _refuse_newer(path: str | Path, found: int | None) -> None:
    if found is not None and found > SCHEMA_VERSION:
        raise SchemaTooNew(f"a newer program set the store {path} up (schema version {found}, this program knows"
                           f" {SCHEMA_VERSION}): start the newer program, or restore a backup made with this one")


INSTALLATION_KEY = "installation_id"  # E2: the `meta` row naming the installation a store belongs to


def _installation_in(conn: sqlite3.Connection) -> str | None:
    """The installation a store names (None: none yet, or a store with no tables yet)."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (INSTALLATION_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _expected_installation(path: str | Path) -> str | None:
    """The installation the start-up description names, for the installation's own store only (a copy or a store a
    command names says nothing of it)."""
    from jav.core import config

    return config.INSTALLATION_ID if Path(path) == STORE_PATH else None


def _refuse_foreign(path: str | Path, found: str | None, expected: str) -> None:
    if found is not None and found != expected:
        raise ForeignStore(f"the store {path} belongs to the installation {found!r}, not to {expected!r} the start-up"
                           " description names: nothing is written to it")


def check_installation() -> None:
    """E2: at a long-running process's start, read only: the installation's store, when it names another installation
    than the start-up description, stops the start (`ForeignStore`); a new store, or one that names none yet, is
    stamped when it is first set up. E3: so does a store a newer program set up (`SchemaTooNew`)."""
    from jav.core import config

    expected = config.INSTALLATION_ID
    if not STORE_PATH.is_file():
        return
    with read_only(), connect(STORE_PATH) as conn:
        if expected is not None:
            _refuse_foreign(STORE_PATH, _installation_in(conn), expected)
        _refuse_newer(STORE_PATH, _schema_in(conn))


@contextmanager
def use_store(path: Path):
    """Run-local store, without switching the global one."""
    token = _scoped_path.set(path)
    try:
        yield
    finally:
        _scoped_path.reset(token)


@contextmanager
def read_only() -> Iterator[None]:
    """187 (backlog: the live-store check): every `connect()` in the block opens the store read-only and runs neither the
    schema nor the migrations. The state snapshot reads the real store with the code of the checked-out branch while
    the service may still run the released code; before this, a branch's data migration (186: the shared package
    scopes) already ran on the real store at the first start-up check. A missing store is not created
    (`StoreMissing`), and a write in the block fails (`sqlite3.OperationalError`)."""
    token = _read_only.set(True)
    try:
        yield
    finally:
        _read_only.reset(token)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    kind TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, artifact_id)
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS documents (
    doc_id        TEXT PRIMARY KEY,          -- sha256 of the file's content
    source_path   TEXT NOT NULL,
    source_email  TEXT,                      -- emails.message_id, when it came from an email
    doc_type      TEXT,                      -- M1 category (invoice_hu, utility_bill_hu, ...)
    type_conf     REAL,
    issuer_hu     REAL,                      -- P(the issuer is Hungarian)
    has_text      INTEGER,
    page_count    INTEGER,
    year          INTEGER,
    first_seen    TEXT NOT NULL,
    last_run_id   TEXT
);

CREATE TABLE IF NOT EXISTS datapoints (
    run_id        TEXT NOT NULL,
    doc_id        TEXT NOT NULL,
    doc_type      TEXT NOT NULL,
    arm           TEXT NOT NULL,             -- S | G
    datapoints    TEXT NOT NULL,             -- JSON (by the type's schema)
    field_conf    TEXT NOT NULL,             -- JSON: field -> confidence (S) / max flag (G)
    validation    TEXT NOT NULL,             -- JSON: CheckResult lista
    route         TEXT,
    review_reasons TEXT NOT NULL,            -- JSON lista
    final_status  TEXT,
    config_hash   TEXT,
    record_conf   REAL,                      -- a rekord leggyengebb Jev-itelete (S-kar, jelenlet-Noullal)
    evidence      TEXT,                      -- JSON: mezo -> {line_no, present_p}
    provenance    TEXT,                      -- JSON: field -> source place (045, jav/ai/grounding.py)
    source_layer_id TEXT,                    -- the word layer (045, jav/documents/source_layer.py)
    created_at    TEXT NOT NULL,
    PRIMARY KEY (run_id, doc_id)
);
CREATE INDEX IF NOT EXISTS ix_datapoints_doc ON datapoints(doc_id, created_at);

CREATE TABLE IF NOT EXISTS review_queue (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_kind  TEXT NOT NULL,             -- document | email
    subject_id    TEXT NOT NULL,
    run_id        TEXT NOT NULL,
    reasons       TEXT NOT NULL,             -- JSON lista
    payload       TEXT,                      -- JSON: S-G diff, flagek, stb.
    status        TEXT NOT NULL DEFAULT 'open',
    decision      TEXT,                      -- JSON: the manual decision
    created_at    TEXT NOT NULL,
    decided_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_review_open ON review_queue(status, created_at);
-- 167 (review R-10): the lookups by subject (the approval's re-check under its write lock, adding and closing reasons)
CREATE INDEX IF NOT EXISTS ix_review_subject ON review_queue(subject_kind, subject_id, status);

-- A to-do per reason (040 K1, F04): the review_queue.reasons JSON only mirrors the open reasons; an item closes
-- when its last open reason closes. producer = the step that opened it (detect, m2, email_intent, ...; 'legacy' = an old row).
CREATE TABLE IF NOT EXISTS review_reasons (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id     INTEGER NOT NULL REFERENCES review_queue(id),
    reason        TEXT NOT NULL,
    producer      TEXT NOT NULL,
    run_id        TEXT,
    status        TEXT NOT NULL DEFAULT 'open',   -- open | resolved | superseded
    actor         TEXT,                          -- who decided, for a person's decision
    actor_id      TEXT,                          -- 229 (SZ2c): that person's stable id (`jav.core.identity`)
    resolution    TEXT,                          -- JSON: the decision's content
    note          TEXT,
    created_at    TEXT NOT NULL,
    closed_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_review_reasons_item ON review_reasons(review_id, status);
CREATE INDEX IF NOT EXISTS ix_review_reasons_status_run ON review_reasons(status, run_id);  -- 153: a run's open to-dos
CREATE INDEX IF NOT EXISTS ix_review_reasons_reason ON review_reasons(reason, run_id);  -- 265 (X-06): the runs of a reason

CREATE TABLE IF NOT EXISTS ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT NOT NULL,
    step          TEXT NOT NULL,
    provider      TEXT NOT NULL,             -- jev | openai
    model         TEXT,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    cost_usd      REAL,
    seconds       REAL,
    cached        INTEGER NOT NULL DEFAULT 0,
    cache_key     TEXT,
    config_hash   TEXT,                      -- the call site's config version (jav/core/cfg.py)
    error         TEXT,                      -- the SDK error's short form (e.g. TypeSafeRateLimitError:429:retry_after_ms=1500), otherwise NULL
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ledger_run ON ledger(run_id);

CREATE TABLE IF NOT EXISTS golden_labels (
    doc_id        TEXT NOT NULL,
    field         TEXT NOT NULL,
    value         TEXT,                      -- JSON
    source        TEXT NOT NULL,             -- review | agreement | imported
    created_at    TEXT NOT NULL,
    PRIMARY KEY (doc_id, field)
);
"""


_EXTRA_SCHEMAS: dict[str, str] = {}
_EXTRA_MIGRATIONS: dict[str, Any] = {}


def register_migration(name: str, fn: Any) -> None:
    """A module's own additive migration (e.g. a new column on a table created with `register_schema`); it can run on
    any connection (see `_initialized`), so it must be idempotent."""
    _EXTRA_MIGRATIONS[name] = fn


def register_schema(name: str, ddl: str) -> None:
    """A module's own tables (e.g. jav.core.queue); runs idempotently when connecting (CREATE ... IF NOT EXISTS)."""
    _EXTRA_SCHEMAS[name] = ddl


def add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> list[str]:
    """204 (R1e): the additive column migration each module wrote by hand. Every column of `columns` (name -> its SQL
    definition word for word, e.g. "TEXT NOT NULL DEFAULT '{}'") missing from `table` is added in the given order; a
    column already there is left as it is, and so is a table that does not exist. Idempotent, so it can run on any
    connection (`register_migration`). 063: the service and the worker may start at the same time after an update, and
    the other one may add the same column between the look and the ALTER; SQLite's "duplicate column name" then means
    the column is there, any other error is raised. Returns the columns this call added."""
    for name in (table, *columns):
        if not name.isidentifier():
            raise ValueError(f"not a plain SQL name: {name!r}")
    present = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if not present:
        return []
    added: list[str] = []
    for name, definition in columns.items():
        if name in present:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise
            continue
        added.append(name)
    return added


def add_actor_ids(conn: sqlite3.Connection, table: str, columns: tuple[str, ...]) -> list[str]:
    """229 (SZ2c): beside each column naming who acted, the stable id of that actor (`<column>_id`, `jav.core.identity`).
    When this call adds an id column, the rows already there get `local:<name>` from their name, the id a local person
    of that name gets now; a row without a name keeps no id. Filled only when added, so a later row's own id (from the
    company sign-in) is never overwritten. Idempotent, like `add_columns`. Returns the id columns this call added."""
    added = add_columns(conn, table, {f"{col}_id": "TEXT" for col in columns})
    for id_column in added:
        name = id_column.removesuffix("_id")
        conn.execute(f"UPDATE {table} SET {id_column} = ? || {name} WHERE {name} IS NOT NULL", (f"{identity.LOCAL}:",))
    return added


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def current_path() -> Path:
    """The file of the store currently in use (run-local or default); the runtime state files are placed next to it."""
    return _scoped_path.get() or STORE_PATH


def active_path() -> Path:
    """Path of the store currently in use (for cache keys, so that rows of two stores do not mix)."""
    return _scoped_path.get() or STORE_PATH


# Per store, the key of the last structure check: (SQLite `schema_version`, the names of the registered module schemas
# and migrations). If neither has changed, connecting does not re-run the schema and the migrations (061: before this,
# every connection took ~7 ms and one fetch of the work package list ~3 s). An external schema change (e.g. a dropped
# table) and a new file also give a new key.
_initialized: dict[str, tuple[int, tuple[str, ...]]] = {}
_setting_up: ContextVar[frozenset[str]] = ContextVar("jav_store_setting_up", default=frozenset())


def _set_up(conn: sqlite3.Connection, key: str, registry: tuple[str, ...]) -> None:
    """The schema and the migrations of the store `key`, then its key. 231 (D-d4): a connection a migration opens
    meanwhile (one that loads a process pack, which reads a price list) does not set the same store up again inside it:
    it did, without end, whenever a module registered its tables after the store was first set up."""
    expected = _expected_installation(key)
    if expected is not None:  # 231 (E2): never a schema or a migration on another installation's store
        _refuse_foreign(key, _installation_in(conn), expected)
    _refuse_newer(key, _schema_in(conn))  # E3: nor on one a newer program set up
    token = _setting_up.set(_setting_up.get() | {key})
    try:
        _initialize(conn)
    finally:
        _setting_up.reset(token)
    if expected is not None:
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (INSTALLATION_KEY, expected))
        conn.commit()
    _initialized[key] = (conn.execute("PRAGMA schema_version").fetchone()[0], registry)


def _registry_key() -> tuple[str, ...]:
    return tuple(sorted(_EXTRA_SCHEMAS)) + ("|",) + tuple(sorted(_EXTRA_MIGRATIONS))


def _initialize(conn: sqlite3.Connection) -> None:
    """Schema + additive migrations; idempotent."""
    _wal(conn)
    conn.executescript(_SCHEMA)
    for ddl in _EXTRA_SCHEMAS.values():
        conn.executescript(ddl)
    try:
        _run_migrations(conn)
    except sqlite3.OperationalError as exc:
        # 063: the service and the worker may start at the same time after an update; if the other one has added the
        # same column meanwhile, the second round finds nothing left to do (the migrations skip existing columns; 204:
        # `add_columns` already skips such a column itself, this round stays for a migration written otherwise)
        if "duplicate column name" not in str(exc):
            raise
        conn.rollback()
        _run_migrations(conn)
    # 231 (E3): the store records the newest program's version that set it up
    conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO UPDATE SET"
                 " value=excluded.value WHERE CAST(meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)",
                 (str(SCHEMA_VERSION),))
    conn.commit()


def ensure_wal(conn: sqlite3.Connection) -> None:
    """265 (code review CORE-14): `_wal` for another store of the application (the flow-state store)."""
    _wal(conn)


def _wal(conn: sqlite3.Connection) -> None:
    """Switches the store to WAL once. 231 (stage E): the switch needs the whole file, and SQLite does not wait for that
    lock the way it waits for a write: processes and threads setting up a fresh store at the same moment (the service's
    first requests, several workers started together) failed with "database is locked". A store already in WAL is
    left as it is; a busy one is tried again until `WAL_WAIT_S`."""
    deadline = time.monotonic() + WAL_WAIT_S
    while True:
        try:
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _run_migrations(conn: sqlite3.Connection) -> None:
    """The core's migrations, then every registered one. 265 (R4-a): a migration may import a module that registers its
    own tables and migration; their schema is made and their migration runs in the next round. Iterating the registry
    while it grew raised "dictionary changed size during iteration" on a process that opened the store before it had
    loaded every module (the service loads them all at start-up; a stand-alone script need not)."""
    _migrate(conn)
    schemas, done = set(_EXTRA_SCHEMAS), set()
    while True:
        for name in [n for n in list(_EXTRA_SCHEMAS) if n not in schemas]:
            conn.executescript(_EXTRA_SCHEMAS[name])
            schemas.add(name)
        pending = [(name, fn) for name, fn in list(_EXTRA_MIGRATIONS.items()) if name not in done]
        if not pending:
            return
        for name, fn in pending:
            done.add(name)
            fn(conn)


def _schema_statements(script: str) -> Iterator[str]:
    """207: a schema script's statements one by one (`executescript` commits first, `execute` takes one statement)."""
    start = 0
    for end, char in enumerate(script):
        if char == ";" and sqlite3.complete_statement(script[start:end + 1]):
            yield script[start:end + 1]
            start = end + 1


@dataclass
class _Session:
    """The session's store, its connection and the thread that opened it (203: a library that copies the caller's
    context into its own thread brings the session along, but the connection belongs to the thread that opened it).
    207: `savepoints` counts the blocks open inside an enclosing block's transaction."""
    path: str
    conn: sqlite3.Connection
    thread: int
    savepoints: int = 0


_shared: ContextVar[_Session | None] = ContextVar("jav_shared_connection", default=None)


def _own_session() -> _Session | None:
    """The session's connection if this thread opened it; another thread opens its own."""
    shared = _shared.get()
    return shared if shared is not None and shared.thread == threading.get_ident() else None


@contextmanager
def session() -> Iterator[None]:
    """One connection for all `connect()` calls in the block on the same store (061: instead of the per-element
    open/close connections of the list views and the result assembly; one open-close costs ~3 ms). An inner
    `connect()` block entered outside a transaction commits, and rolls back on error, just as with a standalone
    connection; one entered inside an enclosing block's transaction is part of it (207, see `connect`). When nested,
    the outer connection is kept. It is not shared between threads (the connection belongs to the thread that opened
    it): on another thread, even with the context copied, `connect()` opens its own, and a session there its own (203)."""
    if _own_session() is not None or _read_only.get():  # 203: a read-only connection is never shared
        yield
        return
    path = _scoped_path.get() or STORE_PATH
    with connect(path) as conn:
        token = _shared.set(_Session(str(path), conn, threading.get_ident()))
        try:
            yield
        finally:
            _shared.reset(token)


def one_connection(operation: Callable[P, R]) -> Callable[P, R]:
    """203: runs the operation in one `session()`. The test suite opened about 74 000 connections, each open and close
    a few milliseconds on Windows, most of them inside a few operations that opened one per small query (an item in the
    worker: 35). Each step still commits, or rolls back on error, at the end of its own `connect()` block, unless it
    runs inside an enclosing block's transaction (207)."""

    @functools.wraps(operation)
    def in_one_connection(*args: P.args, **kwargs: P.kwargs) -> R:
        with session():
            return operation(*args, **kwargs)

    return in_one_connection


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    # resolved at call time so that tests can redirect it (monkeypatch jav.core.store.STORE_PATH)
    path = path or _scoped_path.get() or STORE_PATH
    if _read_only.get():  # 187: before the shared connection, which may run the schema and the migrations
        if not path.is_file():
            raise StoreMissing(f"no store at {path}")
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
        return
    shared = _own_session()
    if shared is not None and shared.path == str(path):
        yield from _shared_block(shared)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    tune(conn)
    try:
        key = str(path)
        registry = _registry_key()
        if key not in _setting_up.get() and _initialized.get(key) != (conn.execute("PRAGMA schema_version").fetchone()[0],
                                                                       registry):
            _set_up(conn, key, registry)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _shared_block(shared: _Session) -> Iterator[sqlite3.Connection]:
    """A `connect()` block on the session's connection. Entered outside a transaction, it commits at its end and rolls
    back on error, as a block of its own connection does.

    207 (plan G-process-core R1k): entered inside an enclosing block's transaction (the run start reads the package
    under its write lock), it is a savepoint of that transaction. Committing at its end used to end the enclosing
    transaction and its lock in the middle of the enclosing block: another writer could change what that block had
    checked, and a later error could no longer undo what it had written before. Its own error undoes only its own part,
    as before 203, when such a block had a connection of its own."""
    conn = shared.conn
    # 174: a module first imported within the session registers its tables on import; the shared connection was set up
    # before, so its schema runs again here (before, its tables were missing until the session ended)
    registry = _registry_key()
    if shared.path not in _setting_up.get() and _initialized.get(shared.path, (None, None))[1] != registry:
        if conn.in_transaction:
            # 207: the set-up commits (`executescript`, the migrations), so inside a transaction only the tables are
            # made, as part of it; the full set-up runs in the next block entered outside a transaction
            for ddl in (_SCHEMA, *_EXTRA_SCHEMAS.values()):
                for statement in _schema_statements(ddl):
                    conn.execute(statement)
        else:
            _set_up(conn, shared.path, registry)
    if not conn.in_transaction:
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return
    shared.savepoints += 1
    name = f"jav_block_{shared.savepoints}"
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:  # an error SQLite answered by rolling back the whole transaction left no savepoint
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
        raise
    else:
        conn.execute(f"RELEASE {name}")
    finally:
        shared.savepoints -= 1


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive column migrations on an existing store (CREATE TABLE IF NOT EXISTS does not add columns)."""
    add_columns(conn, "ledger", {"config_hash": "TEXT", "error": "TEXT"})
    add_columns(conn, "datapoints", {
        "record_conf": "REAL", "evidence": "TEXT",
        "provenance": "TEXT",  # 045: per-field source location (page, boxes, alternatives)
        "source_layer_id": "TEXT",  # 045: which word layer the boxes refer to
    })
    # 047 T1.2: detailed type
    add_columns(conn, "documents", {"detail_type": "TEXT", "detail_conf": "REAL", "detail_method": "TEXT"})
    add_actor_ids(conn, "review_reasons", ("actor",))  # 229 (SZ2c)
    # Take over the reasons of old review items (no per-reason rows); a closed item's reasons get the item's status.
    legacy = conn.execute(
        "SELECT q.id, q.reasons, q.status, q.run_id, q.created_at, q.decided_at FROM review_queue q"
        " WHERE q.reasons NOT IN ('', '[]') AND NOT EXISTS (SELECT 1 FROM review_reasons r WHERE r.review_id = q.id)"
    ).fetchall()
    for row in legacy:
        for reason in dict.fromkeys(json.loads(row["reasons"] or "[]")):
            conn.execute(
                "INSERT INTO review_reasons(review_id, reason, producer, run_id, status, created_at, closed_at) VALUES (?,?,?,?,?,?,?)",
                (row["id"], reason, "legacy", row["run_id"], row["status"], row["created_at"],
                 None if row["status"] == "open" else row["decided_at"]),
            )


# --- writers ------------------------------------------------------------------------------


def save_artifact(kind: str, artifact_id: str, payload: dict) -> None:
    """Immutable run/evaluation record; an identical repeat is allowed, overwriting is not."""
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    with connect() as c:
        begin_immediate(c)
        previous = c.execute("SELECT payload FROM artifacts WHERE kind=? AND artifact_id=?", (kind, artifact_id)).fetchone()
        if previous:
            if previous["payload"] != encoded:
                raise ValueError("artifact identity already belongs to different content")
            return
        c.execute("INSERT INTO artifacts VALUES (?,?,?,?)", (kind, artifact_id, encoded, _now()))


def load_artifact(kind: str, artifact_id: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT payload FROM artifacts WHERE kind=? AND artifact_id=?", (kind, artifact_id)).fetchone()
    return json.loads(row["payload"]) if row else None


def ledger_add(
    *,
    run_id: str,
    step: str,
    provider: str,
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    cost_usd: float | None,
    seconds: float | None,
    cached: bool = False,
    cache_key: str | None = None,
    config_hash: str | None = None,
    error: str | None = None,
) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO ledger(run_id, step, provider, model, input_tokens, output_tokens, cost_usd, seconds, cached, cache_key, config_hash, error, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, step, provider, model, input_tokens, output_tokens, cost_usd, seconds, int(cached), cache_key, config_hash, error, _now()),
        )
    # 231 (E4): every paid or reading call measured in one place, its attributes cleaned by the measuring point
    observability.observe(observability.Measurement(
        f"call.{step}", float(seconds or 0.0), "error" if error else "cached" if cached else "ok",
        attributes={"provider": provider, "model": model or "", "input_tokens": input_tokens or 0,
                    "output_tokens": output_tokens or 0, "cost_usd": cost_usd or 0.0, "cached": cached}))


def upsert_document(
    *,
    doc_id: str,
    source_path: str,
    has_text: bool | None = None,
    page_count: int | None = None,
    year: int | None = None,
    doc_type: str | None = None,
    type_conf: float | None = None,
    issuer_hu: float | None = None,
    source_email: str | None = None,
    run_id: str | None = None,
    detail_type: str | None = None,
    detail_conf: float | None = None,
    detail_method: str | None = None,
) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO documents(doc_id, source_path, source_email, doc_type, type_conf, issuer_hu, has_text, page_count, year, first_seen, last_run_id,"
            " detail_type, detail_conf, detail_method)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(doc_id) DO UPDATE SET"
            "  source_path=excluded.source_path,"
            "  source_email=COALESCE(excluded.source_email, documents.source_email),"
            "  doc_type=COALESCE(excluded.doc_type, documents.doc_type),"
            "  type_conf=COALESCE(excluded.type_conf, documents.type_conf),"
            "  issuer_hu=COALESCE(excluded.issuer_hu, documents.issuer_hu),"
            "  has_text=COALESCE(excluded.has_text, documents.has_text),"
            "  page_count=COALESCE(excluded.page_count, documents.page_count),"
            "  year=COALESCE(excluded.year, documents.year),"
            "  last_run_id=COALESCE(excluded.last_run_id, documents.last_run_id),"
            # 047: a newer detailed-type decision (with a method) overrides the earlier one, even if it is open now
            "  detail_type=CASE WHEN excluded.detail_method IS NOT NULL THEN excluded.detail_type ELSE documents.detail_type END,"
            "  detail_conf=CASE WHEN excluded.detail_method IS NOT NULL THEN excluded.detail_conf ELSE documents.detail_conf END,"
            "  detail_method=COALESCE(excluded.detail_method, documents.detail_method)",
            (
                doc_id,
                source_path,
                source_email,
                doc_type,
                type_conf,
                issuer_hu,
                None if has_text is None else int(has_text),
                page_count,
                year,
                _now(),
                run_id,
                detail_type,
                detail_conf,
                detail_method,
            ),
        )


def insert_datapoints(
    *,
    run_id: str,
    doc_id: str,
    doc_type: str,
    arm: str,
    datapoints: dict[str, Any],
    field_conf: dict[str, float],
    validation: list[dict[str, Any]],
    route: str | None,
    review_reasons: list[str],
    final_status: str | None,
    config_hash: str | None = None,
    record_conf: float | None = None,
    evidence: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    source_layer_id: str | None = None,
) -> None:
    """`record_conf`: the record's weakest JEV judgement (S path); `evidence`: per field, line number + presence P (for
    review)."""
    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO datapoints(run_id, doc_id, doc_type, arm, datapoints, field_conf, validation, route, review_reasons, final_status, config_hash, record_conf, evidence, provenance, source_layer_id, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, doc_id, doc_type, arm, _json(datapoints), _json(field_conf), _json(validation), route, _json(review_reasons), final_status, config_hash,
             record_conf, _json(evidence) if evidence is not None else None, _json(provenance) if provenance is not None else None, source_layer_id, _now()),
        )


def _sync_review_item(c: sqlite3.Connection, review_id: int, closing_status: str = "superseded",
                      actor: identity.Who | None = None) -> None:
    """The item's reason list = its open reasons (066: the same reason from two runs appears once); when no open reason
    is left, the item is closed too (215: and its human task with it, `actor` being the person who resolved the last
    reason, None when a machine closed it)."""
    open_reasons = list(dict.fromkeys(r["reason"] for r in c.execute(
        "SELECT reason FROM review_reasons WHERE review_id=? AND status='open' ORDER BY id", (review_id,))))
    if open_reasons:
        c.execute("UPDATE review_queue SET reasons=? WHERE id=?", (_json(open_reasons), review_id))
    elif c.execute("UPDATE review_queue SET reasons='[]', status=?, decided_at=? WHERE id=? AND status='open'",
                   (closing_status, _now(), review_id)).rowcount:
        _review_item_changed(c, review_id, REVIEW_CLOSED, actor)


# 215 (plan G-process-core P2d): an open to-do item is a human task, and whom it is for is known to the application layer
# (`jav/app/human_tasks.py`), so it registers the hook: `(connection, item ID, change, actor)`, called in the
# transaction of the change. The change is `raised` (a run or a measurement raised the item's reasons; the item may
# have closed in the same call) or `closed` (its last open reason closed; `actor` is the person who resolved it, None
# when a machine closed it). Without it (old callers) no task is kept.
REVIEW_RAISED, REVIEW_CLOSED = "raised", "closed"
_review_item_hook: Callable[[sqlite3.Connection, int, str, identity.Who | None], None] | None = None


def set_review_item_hook(fn: Callable[[sqlite3.Connection, int, str, identity.Who | None], None] | None) -> None:
    global _review_item_hook
    _review_item_hook = fn


def _review_item_changed(c: sqlite3.Connection, review_id: int, change: str, actor: identity.Who | None = None) -> None:
    if _review_item_hook is not None:
        _review_item_hook(c, review_id, change, actor)


# 066 Á06 (decision of 2026-09-29): the reasons of a live run that is not yet approved are pinned: another run neither
# takes them over nor closes them, so the earlier live run cannot be approved without review. Runs are known to the work
# layer (`jav/app/work.py`), so it registers the check: `(connection, run ID) -> pinned?`. Without it (old callers) nothing
# is pinned.
_pinned_run_check: Callable[[sqlite3.Connection, str], bool] | None = None


def has_table(c: sqlite3.Connection, name: str) -> bool:
    """Whether the store has the table (an older store, or a module's table not made yet). 265 (code review DOM-12):
    one check instead of a copy in each module."""
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def file_names(doc_ids: Iterable[str]) -> dict[str, str]:
    """The documents' file names by their id (the last part of the source path); an unknown id is left out. 265 (code
    review DOM-12): the shared reader; it asks in chunks under SQLite's parameter limit."""
    ids = sorted(set(doc_ids))
    out: dict[str, str] = {}
    if not ids:
        return out
    with connect() as c:
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            for r in c.execute(f"SELECT doc_id, source_path FROM documents WHERE doc_id IN ({','.join('?' * len(chunk))})", chunk):
                out[r["doc_id"]] = Path(r["source_path"] or "").name
    return out


def table_marks(c: sqlite3.Connection, spec: dict[str, str | None]) -> list[Any]:
    """140: a cheap mark of tables' content for a cache that is kept until its inputs change: per table its row count,
    its largest rowid and the given aggregate (a SELECT expression over the table, for what changes in place: a
    revocation count, the text of a small table's changing columns). A table the store does not have marks as None."""
    out: list[Any] = []
    for table, extra in spec.items():
        if not has_table(c, table):
            out.append(None)
            continue
        row = c.execute(f"SELECT COUNT(*), MAX(rowid){', ' + extra if extra else ''} FROM {table}").fetchone()
        out.append(list(row))
    return out


def begin_read(c: sqlite3.Connection) -> None:
    """298: one snapshot for the several reads of a block, so a write another connection commits meanwhile is seen by
    all of them or by none (the store is in WAL mode: the readers do not wait for the writer). Inside an enclosing
    transaction (a shared session's block under a write lock, a savepoint) it does nothing: that transaction already
    reads one state. The snapshot ends with the block (`connect()` commits; a read-only connection closes). 299
    (review): for a block that only reads; a deferred read transaction that writes later fails at once ("database is
    locked") instead of waiting, so read-decide-write takes `begin_immediate`."""
    if not c.in_transaction:
        c.execute("BEGIN")


def begin_immediate(c: sqlite3.Connection) -> None:
    """Write lock at the start of the block, before the first read (066 Á32): this way read–decide–write does not
    interleave even between two parallel calls. Any work not yet committed is committed first (like the end of a
    `connect()` block). 207: in a block nested inside an enclosing block's transaction it does nothing: committing
    there would end the enclosing transaction and its lock, and that transaction already holds the write lock (it was
    begun by this function or by a write; a deferred read transaction that writes later fails rather than interleaves)."""
    shared = _own_session()
    if shared is not None and shared.conn is c and shared.savepoints:
        return
    if c.in_transaction:
        c.commit()
    c.execute("BEGIN IMMEDIATE")


def set_pinned_run_check(fn: Callable[[sqlite3.Connection, str], bool] | None) -> None:
    global _pinned_run_check
    _pinned_run_check = fn


def run_of(flow_run_id: str | None) -> str:
    """The run ID from an item flow ID (`<run>:<item>[-stage]` → `<run>`)."""
    return (flow_run_id or "").split(":", 1)[0]


def _pinned_for(c: sqlite3.Connection, reason_run_id: str | None, acting_run_id: str | None) -> bool:
    """The reason belongs to ANOTHER, pinned run: the run acting now (or an unknown actor) may neither take it over nor
    close it."""
    if _pinned_run_check is None or not reason_run_id:
        return False
    if acting_run_id and run_of(reason_run_id) == run_of(acting_run_id):
        return False
    return _pinned_run_check(c, run_of(reason_run_id))


def review_enqueue(
    *,
    subject_kind: str,
    subject_id: str,
    run_id: str,
    reasons: list[str],
    payload: dict[str, Any] | None = None,
    producer: str | None = None,
) -> int:
    """One open item per subject, with a separate row per reason.

    New reasons are added (without duplicates); other steps' reasons are left untouched. If `producer` is given, the
    same step's open reasons that are missing from the new list become `superseded` (re-run). `producer=None` is purely
    additive (the old callers' behaviour, minus the overwrite). 066 Á06: this run neither takes over nor overwrites a
    reason of another live run that is not yet approved; it gets its own row for the same reason.
    """
    who = producer or "legacy"
    with connect() as c:
        begin_immediate(c)
        existing = c.execute(
            "SELECT id FROM review_queue WHERE subject_kind=? AND subject_id=? AND status='open'", (subject_kind, subject_id)
        ).fetchone()
        if existing:
            review_id = int(existing["id"])
            c.execute("UPDATE review_queue SET run_id=?, payload=COALESCE(?, payload) WHERE id=?",
                      (run_id, _json(payload) if payload is not None else None, review_id))
        else:
            cur = c.execute(
                "INSERT INTO review_queue(subject_kind, subject_id, run_id, reasons, payload, status, created_at) VALUES (?,?,?,'[]',?,'open',?)",
                (subject_kind, subject_id, run_id, _json(payload) if payload is not None else None, _now()),
            )
            review_id = int(cur.lastrowid)
        wanted = list(dict.fromkeys(reasons))
        if producer is not None:
            stale = c.execute(
                f"SELECT id, run_id FROM review_reasons WHERE review_id=? AND producer=? AND status='open'"
                f" AND reason NOT IN ({','.join('?' * len(wanted)) or 'NULL'})",
                (review_id, who, *wanted),
            ).fetchall()
            for r in stale:
                if not _pinned_for(c, r["run_id"], run_id):
                    c.execute("UPDATE review_reasons SET status='superseded', closed_at=? WHERE id=?", (_now(), r["id"]))
        present: dict[str, int] = {}
        for r in c.execute("SELECT id, reason, run_id FROM review_reasons WHERE review_id=? AND status='open' ORDER BY id", (review_id,)):
            if r["reason"] not in present and not _pinned_for(c, r["run_id"], run_id):
                present[r["reason"]] = r["id"]
        for reason in wanted:
            if reason in present:
                # 045: a re-raised open reason belongs to the latest run that raised it
                # (the run's own to-dos are counted from this)
                c.execute("UPDATE review_reasons SET run_id=?, producer=? WHERE id=?", (run_id, who, present[reason]))
            else:
                c.execute("INSERT INTO review_reasons(review_id, reason, producer, run_id, status, created_at) VALUES (?,?,?,?,'open',?)",
                          (review_id, reason, who, run_id, _now()))
        _sync_review_item(c, review_id)
        _review_item_changed(c, review_id, REVIEW_RAISED)
        return review_id


def review_close(
    *,
    subject_kind: str,
    subject_id: str,
    status: str = "superseded",
    reason_prefix: str | None = None,
    producer: str | None = None,
    run_id: str | None = None,
) -> int:
    """Closes open reasons on a subject: those starting with `reason_prefix` and/or raised by `producer` (all of them
    without a filter). Other reasons stay open; the item closes only with its last open reason. Returns the number of
    reasons closed. 066 Á06: `run_id` is the run doing the closing; it does not close a reason of another live run that
    is not yet approved."""
    with connect() as c:
        begin_immediate(c)
        items = [r["id"] for r in c.execute(
            "SELECT id FROM review_queue WHERE subject_kind=? AND subject_id=? AND status='open'", (subject_kind, subject_id))]
        closed = 0
        for review_id in items:
            rows = c.execute("SELECT id, reason, producer, run_id FROM review_reasons WHERE review_id=? AND status='open'",
                             (review_id,)).fetchall()
            ids = [r["id"] for r in rows
                   if (reason_prefix is None or r["reason"].startswith(reason_prefix)) and (producer is None or r["producer"] == producer)
                   and not _pinned_for(c, r["run_id"], run_id)]
            for i in ids:
                c.execute("UPDATE review_reasons SET status=?, closed_at=? WHERE id=?", (status, _now(), i))
            closed += len(ids)
            _sync_review_item(c, review_id, closing_status=status)
        return closed


def close_run_reasons(c: sqlite3.Connection, run_id: str, *, status: str = "superseded") -> int:
    """151: closes every open reason a work run raised (under its items' flow identifiers `<run>:<item>[-stage]`), in
    the caller's transaction; an item left without an open reason closes too. Returns the number of reasons closed."""
    # 265 (code review X-05): a range on the run's flow identifiers ("<run>:" up to "<run>;"), which the index reads
    rows = c.execute("SELECT id, review_id FROM review_reasons WHERE status='open' AND run_id >= ? AND run_id < ?",
                     (run_id + ":", run_id + ";")).fetchall()
    for r in rows:
        c.execute("UPDATE review_reasons SET status=?, closed_at=? WHERE id=?", (status, _now(), r["id"]))
    for review_id in dict.fromkeys(r["review_id"] for r in rows):
        _sync_review_item(c, review_id, closing_status=status)
    return len(rows)


def review_resolve(reason_id: int, *, actor: identity.Who, resolution: dict[str, Any] | None = None,
                   note: str | None = None) -> None:
    """Human decision on a single reason: author (229: with the author's id), content, note. A reason already closed
    cannot be closed again (ValueError)."""
    with connect() as c:
        begin_immediate(c)
        row = c.execute("SELECT review_id, status FROM review_reasons WHERE id=?", (reason_id,)).fetchone()
        if row is None or row["status"] != "open":
            raise ValueError(f"review reason {reason_id} is not open")
        c.execute("UPDATE review_reasons SET status='resolved', actor=?, actor_id=?, resolution=?, note=?, closed_at=?"
                  " WHERE id=?", (identity.name_of(actor), identity.id_of(actor),
                                  _json(resolution) if resolution is not None else None, note, _now(), reason_id))
        _sync_review_item(c, int(row["review_id"]), closing_status="resolved", actor=actor)


# 167 (review R-10): a subject's reasons, with the subject driving the join. Without table statistics SQLite started
# from every open reason of the store (`ix_review_reasons_status_run`) and looked each one's item up; a CROSS JOIN keeps
# `review_queue` in the outer loop, so both sides use their index (`ix_review_subject`, `ix_review_reasons_item`).
SUBJECT_REASONS = "review_queue q CROSS JOIN review_reasons r ON r.review_id = q.id"


def review_open_reasons(subject_kind: str, subject_id: str) -> list[dict[str, Any]]:
    """A subject's open reasons (id, reason, producer, run_id), in the order they were raised."""
    with connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT r.id, r.reason, r.producer, r.run_id FROM " + SUBJECT_REASONS
            + " WHERE q.subject_kind=? AND q.subject_id=? AND r.status='open' ORDER BY r.id", (subject_kind, subject_id))]


def review_open_reasons_many(subjects: list[tuple[str, str]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Open reasons of several subjects over one connection (061: instead of the list views' per-subject queries); every
    requested subject appears in the output, with an empty list if it has no reason. Per subject the reasons are in the
    same order as in `review_open_reasons`."""
    wanted = list(dict.fromkeys(subjects))
    out: dict[tuple[str, str], list[dict[str, Any]]] = {s: [] for s in wanted}
    if not wanted:
        return out
    with connect() as c:
        for kind in {k for k, _ in wanted}:
            ids = [i for k, i in wanted if k == kind]
            for start in range(0, len(ids), 500):  # below SQLite's parameter limit
                chunk = ids[start:start + 500]
                for r in c.execute(
                    "SELECT q.subject_id, r.id, r.reason, r.producer, r.run_id FROM " + SUBJECT_REASONS
                    + f" WHERE q.subject_kind=? AND q.subject_id IN ({','.join('?' * len(chunk))}) AND r.status='open'"
                    " ORDER BY r.id", (kind, *chunk)):
                    row = dict(r)
                    out[(kind, row.pop("subject_id"))].append(row)
    return out


# --- readers ------------------------------------------------------------------------------


_SUMMARY_PARTS: dict[str, tuple[Callable[[sqlite3.Connection], dict[str, Any]], str]] = {}


def register_summary(name: str, part: Callable[[sqlite3.Connection], dict[str, Any]], *, after: str) -> None:
    """209 (plan G-process-core R2c): a module's own lines of the store summary (`stats`), placed right after the line
    `after`, so a domain counts its tables without the shared store naming them (the email domain: its emails and their
    intents, where the summary always had them). The same part again replaces it."""
    _SUMMARY_PARTS[name] = (part, after)


def stats() -> dict[str, Any]:
    """The store summary: the shared tables' counts, the open to-dos, the call log by provider and the documents by
    type, with the registered modules' lines (`register_summary`) where they belong."""
    with connect() as c:
        out: dict[str, Any] = {}
        for t in ("documents", "datapoints", "review_queue", "ledger", "golden_labels", "artifacts"):
            out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        out["review_open"] = c.execute("SELECT COUNT(*) FROM review_queue WHERE status='open'").fetchone()[0]
        row = c.execute(
            "SELECT provider, COUNT(*) n, SUM(cached) cached, COALESCE(SUM(input_tokens),0) tok, COALESCE(SUM(cost_usd),0) usd FROM ledger GROUP BY provider"
        ).fetchall()
        out["ledger_by_provider"] = [dict(r) for r in row]
        out["ledger_errors"] = c.execute("SELECT COUNT(*) FROM ledger WHERE error IS NOT NULL").fetchone()[0]
        out["doc_types"] = [dict(r) for r in c.execute("SELECT doc_type, COUNT(*) n FROM documents GROUP BY doc_type ORDER BY n DESC").fetchall()]
        for part, after in _SUMMARY_PARTS.values():
            lines = list(out.items())
            at = [key for key, _value in lines].index(after) + 1
            out = dict([*lines[:at], *part(c).items(), *lines[at:]])
        return out


def ledger_for_run(run_id: str) -> list[dict[str, Any]]:
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM ledger WHERE run_id=? ORDER BY id", (run_id,)).fetchall()]
