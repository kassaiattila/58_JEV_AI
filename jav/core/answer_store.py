"""290 (the owner's decision of 2026-12-03): earlier answers to reusable questions kept in the answer folder.

A reusable call (090: a caller that opts in, its `request_hash` an `calls.answer_key`; today GPT's) has its answer in
the call log of the store it was asked on. A measurement on a store copy left its answers in that copy, and the free
end-to-end check of a release, which runs on a fresh copy of the work store, did not see them. So every such answer is
also kept here, one file per question under `answers/<provider>/` of JEV's saved-answer folder (`config.CACHE_DIR`,
`runs/cache/`), which the backup archives (`answer-cache.zip`) and the tests replace with a temporary folder. The call
log reads it when its own log has no earlier answer to the question (`calls._reuse_earlier`, `calls.answered`).

A kept answer is never overwritten (the first one stays, as the question's fingerprint names the model and every text
that shapes the answer); a damaged one is refused when read, named in the log, and replaced by the next answer to the
question. A file is written whole or not at all (`jsonfile`), and keeping one never fails the call: a side record
after the call, logged when it cannot be written. A stand-in round (the free estimates) keeps nothing (`not_saved`);
`use_root` reads and writes another folder, as a worktree's estimate reads the main folder's answers.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterable, Iterator

from jav.core import config, jsonfile, store_copies
from jav.core.clock import utc_stamp

log = logging.getLogger("jav.core.answer_store")

FOLDER = "answers"
RESPONSE_KIND = "invocation_response"  # the call log's saved responses (`calls.RESPONSE_KIND` is this one)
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
    """Keeps an answer (the call log's saved response: `response`, `model`, tokens, `cost_usd`) unless a sound one is
    kept already or this is a stand-in round; a damaged kept file is replaced. True when it was written. Never raises:
    a folder that cannot be written is logged, and the call it belongs to stands."""
    path = _path(provider, request_hash)
    if path is None or _off.get():
        return False
    try:
        damaged = path.exists()
        if damaged and load(provider, request_hash) is not None:
            return False  # kept already: the first one stays
        return jsonfile.write_atomic(path, {"provider": provider, "request_hash": request_hash, "model": model,
                                            "saved_at": utc_stamp(), "answer": answer}, keep_existing=not damaged)
    except (OSError, TypeError, ValueError) as exc:
        log.warning("the answer to %s/%s could not be kept in %s (%s: %s); the call stands, a later run asks again",
                    provider, request_hash[:16], folder(), type(exc).__name__, exc)
        return False


def load(provider: str, request_hash: str) -> dict[str, Any] | None:
    """The kept answer to the question (`provider`, `request_hash`, `model`, `saved_at`, `answer`), or None when there
    is none, or when the file is damaged, holds a value JSON cannot carry (NaN), or names another question: such a
    file is named in the log and replaced by the next answer to the question."""
    path = _path(provider, request_hash)
    if path is None or not path.is_file():
        return None
    kept = jsonfile.read_tolerant(path)  # an unreadable file is logged there
    sound = (isinstance(kept, dict) and kept.get("provider") == provider and kept.get("request_hash") == request_hash
             and isinstance(kept.get("answer"), dict) and "response" in kept["answer"])
    if sound:
        try:
            json.dumps(kept["answer"], allow_nan=False)  # as the call log saves it (`calls._reuse_earlier`)
        except ValueError:
            sound = False
    if not sound:
        log.warning("the kept answer %s is not used (damaged, or not its question's); the next answer replaces it", path)
        return None
    return kept


def import_stores(paths: Iterable[Path], *, provider_names: tuple[str, ...] = ("openai",)) -> dict[str, Any]:
    """The succeeded answers of reusable questions in the call logs of the stores given (every `*.sqlite` under a
    folder, the work store included; backups and the free estimates' store copies left out and counted:
    `store_copies`), kept in the answer folder unless kept already. Only GPT's by default: JEV and Azure keep their own
    caches (090). Stores are only read. Returns the stores read, the answers kept, already kept and not kept (a write
    that failed, logged), what was left out, and what was skipped (a path that does not exist, a file that is no store
    of this system, a saved answer that cannot be read)."""
    found = store_copies.find(paths)
    read, kept, already, not_kept, skipped = 0, 0, 0, 0, found.skipped
    marks = ",".join("?" * len(provider_names))
    query = ("SELECT i.id, i.provider, i.request_hash, i.model_actual, a.payload FROM invocations i JOIN artifacts a"
             " ON a.kind=? AND a.artifact_id=CAST(i.id AS TEXT) WHERE i.status='succeeded'"
             f" AND i.request_hash IS NOT NULL AND i.provider IN ({marks}) ORDER BY i.id")  # fixed text
    for f in found.files:
        rows = store_copies.read(f, query, (RESPONSE_KIND, *provider_names), tables=("invocations", "artifacts"),
                                 skipped=skipped)
        if rows is None:
            continue
        read += 1
        for r in rows:
            if _path(r["provider"], r["request_hash"]) is None:
                continue  # not an answer key: no question a reusable caller asks
            try:
                answer = json.loads(r["payload"])
            except ValueError as exc:
                skipped.append(f"{f}: call {r['id']}: its saved answer cannot be read ({exc})")
                continue
            if load(r["provider"], r["request_hash"]) is not None:
                already += 1
            elif save(r["provider"], r["request_hash"], answer, model=r["model_actual"]):
                kept += 1
            else:
                not_kept += 1
    return {"stores_read": read, "kept": kept, "already_kept": already, "not_kept": not_kept,
            "backups_left_out": found.backups, "estimates_left_out": found.estimates, "skipped": skipped}
