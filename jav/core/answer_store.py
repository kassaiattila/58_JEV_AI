"""290 (the owner's decision of 2026-12-03): earlier answers to reusable questions kept in the answer folder.

A reusable call (090: a caller that opts in, its `request_hash` an `calls.answer_key`; today GPT's) has its answer in
the call log of the store it was asked on. A measurement on a store copy left its answers in that copy, and the free
end-to-end check of a release, which runs on a fresh copy of the work store, did not see them. So every such answer is
also kept here, one file per question under `answers/<provider>/` of JEV's saved-answer folder (`config.CACHE_DIR`,
`runs/cache/`), which the backup archives (`answer-cache.zip`) and the tests replace with a temporary folder. The call
log reads it when its own log has no earlier answer to the question (`calls._reuse_earlier`).

A kept answer is never overwritten (the first one stays, as the question's fingerprint names the model and every text
that shapes the answer), a file is written whole or not at all, and keeping one never fails the call: a side record
after the call, logged when it cannot be written. A stand-in round (the free estimates) keeps nothing (`not_saved`);
`use_root` reads and writes another folder, as a worktree's estimate reads the main folder's answers.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterable, Iterator

from jav.core import config
from jav.core.clock import utc_stamp

log = logging.getLogger("jav.core.answer_store")

FOLDER = "answers"
_PROVIDER = re.compile(r"[a-z][a-z0-9_]{0,63}")
_KEY = re.compile(r"[0-9a-f]{64}")  # `calls.answer_key`: a sha256 in hexadecimal
_root: ContextVar[Path | None] = ContextVar("answer_store_root", default=None)
_off: ContextVar[bool] = ContextVar("answer_store_off", default=False)


@contextlib.contextmanager
def use_root(root: Path) -> Iterator[None]:
    """The answers of this scope are read from and kept in `root`'s answer folder instead of the default one."""
    token = _root.set(Path(root))
    try:
        yield
    finally:
        _root.reset(token)


@contextlib.contextmanager
def not_saved() -> Iterator[None]:
    """A stand-in round (the free estimates): its stand-in answers are never kept as earlier answers."""
    token = _off.set(True)
    try:
        yield
    finally:
        _off.reset(token)


def folder() -> Path:
    """The answer folder of this scope (read at each call, so a replaced `config.CACHE_DIR` counts)."""
    return (_root.get() or config.CACHE_DIR) / FOLDER


def _path(provider: str, request_hash: str) -> Path | None:
    if not (isinstance(provider, str) and _PROVIDER.fullmatch(provider)
            and isinstance(request_hash, str) and _KEY.fullmatch(request_hash)):
        return None  # never a path built from anything else
    return folder() / provider / f"{request_hash}.json"


def save(provider: str, request_hash: str, answer: dict[str, Any], *, model: str | None) -> bool:
    """Keeps an answer (the call log's saved response: `response`, `model`, tokens, `cost_usd`) unless one is kept
    already or this is a stand-in round. True when it was written. Never raises: a folder that cannot be written is
    logged, and the call it belongs to stands."""
    path = _path(provider, request_hash)
    if path is None or _off.get():
        return False
    try:
        if path.exists():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"provider": provider, "request_hash": request_hash, "model": model, "saved_at": utc_stamp(),
                           "answer": answer}, ensure_ascii=False, sort_keys=True, allow_nan=False)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # the backup leaves a write under way out
        temporary.write_text(text, encoding="utf-8")
        try:
            if path.exists():  # kept meanwhile by another process: the first one stays
                return False
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return True
    except (OSError, TypeError, ValueError) as exc:
        log.warning("the answer to %s/%s could not be kept in %s (%s: %s); the call stands, a later run asks again",
                    provider, request_hash[:16], folder(), type(exc).__name__, exc)
        return False


def load(provider: str, request_hash: str) -> dict[str, Any] | None:
    """The kept answer to the question (`provider`, `request_hash`, `model`, `saved_at`, `answer`), or None when there
    is none or the file is damaged (logged) or names another question."""
    path = _path(provider, request_hash)
    if path is None or not path.is_file():
        return None
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("the kept answer %s is damaged and not used (%s: %s)", path, type(exc).__name__, exc)
        return None
    if not (isinstance(kept, dict) and kept.get("provider") == provider and kept.get("request_hash") == request_hash
            and isinstance(kept.get("answer"), dict) and "response" in kept["answer"]):
        log.warning("the kept answer %s does not belong to its question and is not used", path)
        return None
    return kept


RESPONSE_KIND = "invocation_response"  # the call log's saved responses (`calls.RESPONSE_KIND` is this one)
_STAND_IN_FILES = ("estimate-store.sqlite", "estimate.sqlite")  # the free estimates' store copies (stand-in answers)


def _stand_in_store(path: Path) -> bool:
    return path.name in _STAND_IN_FILES or any(part.endswith("_estimate") for part in path.parts)


def import_stores(paths: Iterable[Path], *, provider_names: tuple[str, ...] = ("openai",)) -> dict[str, Any]:
    """The succeeded answers of reusable questions in the call logs of the stores given (every `*.sqlite` under a
    folder, the work store included), kept in the answer folder unless kept already. Only GPT's by default: JEV and
    Azure keep their own caches (090). Left out and counted: the backups (copies of the work store) and the free
    estimates' store copies, whose answers are stand-ins. Stores are only read. Returns the stores read, the answers
    kept and already kept, what was left out and what was skipped (a path that does not exist, a file that is no store
    of this system)."""
    from jav.core import store

    read, kept, already, backups, estimates, skipped = 0, 0, 0, 0, 0, []
    files: set[Path] = set()
    for p in map(Path, paths):
        if not p.exists():
            skipped.append(f"{p}: no such file or folder")
        files |= {p.resolve()} if p.is_file() else {f.resolve() for f in p.rglob("*.sqlite")}
    marks = ",".join("?" * len(provider_names))
    for f in sorted(files):
        if "backups" in f.parts:
            backups += 1
            continue
        if _stand_in_store(f):
            estimates += 1
            continue
        try:
            with store.read_only(), store.connect(f) as other:  # read only: no schema, no migration, no write
                if not (store.has_table(other, "invocations") and store.has_table(other, "artifacts")):
                    skipped.append(f"{f}: no call log (not a store of this system)")
                    continue
                rows = list(other.execute(
                    "SELECT i.provider, i.request_hash, i.model_actual, a.payload FROM invocations i JOIN artifacts a"
                    " ON a.kind=? AND a.artifact_id=CAST(i.id AS TEXT) WHERE i.status='succeeded'"
                    f" AND i.request_hash IS NOT NULL AND i.provider IN ({marks}) ORDER BY i.id",  # fixed text
                    (RESPONSE_KIND, *provider_names)))
        except (sqlite3.Error, store.StoreMissing) as exc:
            skipped.append(f"{f}: {type(exc).__name__}: {exc}")
            continue
        read += 1
        for r in rows:
            if _path(r["provider"], r["request_hash"]) is None:
                continue  # not an answer key: no question a reusable caller asks
            try:
                answer = json.loads(r["payload"])
            except ValueError:
                continue
            if load(r["provider"], r["request_hash"]) is not None:
                already += 1
            elif save(r["provider"], r["request_hash"], answer, model=r["model_actual"]):
                kept += 1
    return {"stores_read": read, "kept": kept, "already_kept": already, "backups_left_out": backups,
            "estimates_left_out": estimates, "skipped": skipped}
