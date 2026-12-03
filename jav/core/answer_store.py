"""290 (the owner's decision of 2026-12-03): earlier answers to reusable questions kept in the answer folder.

A reusable call (090: a caller that opts in, its `request_hash` an `calls.answer_key`; today GPT's) has its answer in
the call log of the store it was asked on. A measurement on a store copy left its answers in that copy, and the free
end-to-end check of a release, which runs on a fresh copy of the work store, did not see them. So every such answer is
also kept here, one file per question under `answers/<provider>/` of JEV's saved-answer folder (`config.CACHE_DIR`,
`runs/cache/`), which the backup archives (`answer-cache.zip`) and the tests replace with a temporary folder. The call
log reads it beside its own log (`calls._reuse_earlier`, `calls.answered`).

291: the latest asked answer stays, as the call log reuses its latest one. A kept answer names when it was asked
(`asked_at`: its original call's time, not the time it was copied or kept); an answer asked later replaces it, one
asked at the same time or earlier never does, and one whose time is unknown (a file kept before 291, or an answer
whose original call is not at hand) counts as the oldest, so it is kept only where nothing sound is. A damaged kept
file is refused when read, named in the log, and replaced by the next answer to the question. A file is written whole
or not at all (`jsonfile`), and keeping one never fails the call: a side record after the call, logged when it cannot
be written. Two processes keeping answers to one question in the same moment may leave the older of the two; the next
answer to the question puts it right. A stand-in round (the free estimates, the replay) keeps nothing (`not_saved`);
`use_root` reads and writes another folder, as a worktree's estimate reads the main folder's answers.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections import Counter
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal

from jav.core import config, jsonfile, store_copies
from jav.core.clock import parse_stamp, utc_stamp

log = logging.getLogger("jav.core.answer_store")

FOLDER = "answers"
RESPONSE_KIND = "invocation_response"  # the call log's saved responses (`calls.RESPONSE_KIND` is this one)
REUSED_NOTE = "reused_answer"  # 090: `reused_answer:<id of the call whose answer was reused>` (`calls.REUSED_NOTE`)
SAVED_ORIGIN = "saved"  # 290: the origin of a row reused from this folder (`reused_answer:saved`)
_PROVIDER = re.compile(r"[a-z][a-z0-9_]{0,63}")
_KEY = re.compile(r"[0-9a-f]{64}")  # `calls.answer_key`: a sha256 in hexadecimal
_root: ContextVar[Path | None] = ContextVar("answer_store_root", default=None)
_off: ContextVar[bool] = ContextVar("answer_store_off", default=False)

Outcome = Literal["kept", "replaced", "newer_kept", "unsound", "skipped", "failed"]
KEPT: Outcome = "kept"  # written: no sound answer was kept
REPLACED: Outcome = "replaced"  # written: an answer asked earlier, or of unknown time, or a damaged file, replaced
NEWER: Outcome = "newer_kept"  # not written: a sound answer asked at the same time or later is kept
UNSOUND: Outcome = "unsound"  # not written: no call-log response (logged)
SKIPPED: Outcome = "skipped"  # not written: a stand-in round, or a name that is no provider or answer key
FAILED: Outcome = "failed"  # not written: the folder could not be written (logged)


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
    """A stand-in round (the free estimates, the replay): nothing of it is kept as an earlier answer."""
    token = _off.set(True)
    try:
        yield
    finally:
        _off.reset(token)


def folder() -> Path:
    """The answer folder of this scope (read at each call, so a replaced `config.CACHE_DIR` counts)."""
    return (_root.get() or config.CACHE_DIR) / FOLDER


def origin_of(note: str | None) -> int | str | None:
    """291: where a call-log row's answer came from, by its note: None when its own call asked it, the id of the call
    whose answer it copied (090), or any other text after the mark (`SAVED_ORIGIN`: from this folder)."""
    prefix, text = f"{REUSED_NOTE}:", note or ""
    if not text.startswith(prefix):
        return None
    rest = text[len(prefix):]
    return int(rest) if rest.isdigit() else rest


def parse_time(stamp: object) -> datetime | None:
    """A stored time (`clock.utc_stamp`'s ISO text) for comparing (`clock.parse_stamp`: one without an offset is
    UTC); None when it is no such text."""
    if not isinstance(stamp, str):
        return None
    try:
        return parse_stamp(stamp)
    except ValueError:
        return None


def asked(kept: dict[str, Any]) -> datetime | None:
    """When a kept answer was asked; None when unknown (kept before 291): the oldest."""
    return parse_time(kept.get("asked_at"))


def later(first: datetime | None, second: datetime | None) -> bool:
    """Whether an answer asked at `first` is newer than one asked at `second` (an unknown time is the oldest; two
    unknown times, or the same time, are not newer)."""
    return first is not None and (second is None or first > second)


def _path(provider: str, request_hash: str) -> Path | None:
    if not (isinstance(provider, str) and _PROVIDER.fullmatch(provider)
            and isinstance(request_hash, str) and _KEY.fullmatch(request_hash)):
        return None  # never a path built from anything else
    return folder() / provider / f"{request_hash}.json"


def _sound_answer(answer: object) -> bool:
    """A call-log response (`response` in a mapping) that JSON carries as the call log saves it (no NaN)."""
    if not (isinstance(answer, dict) and "response" in answer):
        return False
    try:
        json.dumps(answer, allow_nan=False)  # as the call log saves it (`calls._reuse_earlier`)
    except (TypeError, ValueError):
        return False
    return True


def save(provider: str, request_hash: str, answer: dict[str, Any], *, model: str | None,
         asked_at: str | None) -> Outcome:
    """Keeps an answer (the call log's saved response: `response`, `model`, tokens, `cost_usd`) asked at `asked_at`
    (its original call's time; None when unknown, the oldest) unless a sound answer asked at the same time or later is
    kept, or this is a stand-in round. Returns the outcome (`KEPT`, `REPLACED`, `NEWER`, `UNSOUND`, `SKIPPED`,
    `FAILED`). Never raises: an answer that is no call-log response, or a folder that cannot be written, is logged, and
    the call it belongs to stands."""
    path = _path(provider, request_hash)
    if path is None or _off.get():
        return SKIPPED
    when = parse_time(asked_at)
    if not _sound_answer(answer) or not (model is None or isinstance(model, str)) or (asked_at is not None
                                                                                       and when is None):
        log.warning("the answer to %s/%s is not kept: no call-log response (a value JSON cannot carry, no response, or a"
                    " model or time that is no text)", provider, request_hash[:16])
        return UNSOUND
    record = {"provider": provider, "request_hash": request_hash, "model": model, "asked_at": asked_at,
              "saved_at": utc_stamp(), "answer": answer}
    try:
        if not path.exists() and jsonfile.write_atomic(path, record, keep_existing=True):
            return KEPT
        try:  # kept before, or by another process since the look above; 292: read once, and that read decides
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            kept = None  # gone meanwhile: nothing there to keep
        except OSError as exc:  # held for a moment, not damaged: never replaced unseen
            log.warning("the kept answer %s cannot be read now (%s: %s); it is not replaced, a later answer tries again",
                        path, type(exc).__name__, exc)
            return FAILED
        except ValueError:  # bytes that are no UTF-8 text: damaged content, replaced as before 292
            kept = _checked(None, path, provider, request_hash)
        else:
            try:
                kept = _checked(json.loads(text), path, provider, request_hash)
            except ValueError:
                kept = _checked(None, path, provider, request_hash)
        if kept is not None and not later(when, asked(kept)):
            return NEWER
        jsonfile.write_atomic(path, record)
        return REPLACED
    except (OSError, TypeError, ValueError) as exc:
        log.warning("the answer to %s/%s could not be kept in %s (%s: %s); the call stands, a later run asks again",
                    provider, request_hash[:16], folder(), type(exc).__name__, exc)
        return FAILED


def load(provider: str, request_hash: str) -> dict[str, Any] | None:
    """The kept answer to the question (`provider`, `request_hash`, `model`, `asked_at`, `saved_at`, `answer`), or None
    when there is none, or when the file is damaged, names another question, or holds no call-log response, a model
    or a time that is no text: such a file is named in the log and replaced by the next answer to the question."""
    path = _path(provider, request_hash)
    if path is None:
        return None
    try:
        present = path.is_file()
    except OSError as exc:  # a folder that cannot be looked at: as if none were kept (the call log's answer stands)
        log.warning("the kept answer %s cannot be looked at (%s: %s); asked as if none were kept", path,
                    type(exc).__name__, exc)
        return None
    if not present:
        return None
    return _checked(jsonfile.read_tolerant(path), path, provider, request_hash)  # an unreadable file is logged there


def _checked(kept: object, path: Path, provider: str, request_hash: str) -> dict[str, Any] | None:
    """The kept file's content when it is its question's sound answer; otherwise None, named in the log."""
    sound = (isinstance(kept, dict) and kept.get("provider") == provider and kept.get("request_hash") == request_hash
             and _sound_answer(kept.get("answer")) and (kept.get("model") is None or isinstance(kept["model"], str))
             and (kept.get("asked_at") is None or asked(kept) is not None))
    if not sound:
        log.warning("the kept answer %s is not used (damaged, or not its question's); the next answer replaces it", path)
        return None
    return kept  # type: ignore[return-value]  # a dict: `sound` checked it


def import_stores(paths: Iterable[Path], *, provider_names: tuple[str, ...] = ("openai",)) -> dict[str, Any]:
    """The succeeded answers of reusable questions in the call logs of the stores given (every `*.sqlite` under a
    folder, the work store included; backups and the free estimates' store copies left out and counted:
    `store_copies`), kept in the answer folder as `save` keeps them: the latest asked answer of all the stores stays,
    whatever order they are read in. A row that copied another answer of the same log (090) is that answer, brought
    in with it; one taken from an answer folder, or whose original call is not in the log, counts as asked at an
    unknown time. Only GPT's by default: JEV and Azure keep their own caches (090). Stores are only read. Returns the
    stores read, the answers kept, replaced (an older one), already kept (as new or newer) and not kept (a write that
    failed, logged), what was left out, and what was skipped (a path that does not exist, a file that is no store of
    this system, a saved answer that cannot be read or is no call-log response)."""
    found = store_copies.find(paths)
    read, counts, skipped = 0, Counter[str](), found.skipped
    marks = ",".join("?" * len(provider_names))
    query = ("SELECT i.id, i.provider, i.request_hash, i.model_actual, i.note, i.created_at, a.payload FROM invocations i"
             " JOIN artifacts a ON a.kind=? AND a.artifact_id=CAST(i.id AS TEXT) WHERE i.status='succeeded'"
             f" AND i.request_hash IS NOT NULL AND i.provider IN ({marks}) ORDER BY i.id")  # fixed text
    for f in found.files:
        rows = store_copies.read(f, query, (RESPONSE_KIND, *provider_names), tables=("invocations", "artifacts"),
                                 skipped=skipped)
        if rows is None:
            continue
        read += 1
        ids = {r["id"] for r in rows}
        for r in rows:
            if _path(r["provider"], r["request_hash"]) is None:
                continue  # not an answer key: no question a reusable caller asks
            origin = origin_of(r["note"])
            if isinstance(origin, int) and origin in ids:
                continue  # a copy of another answer of this log, which brings it in
            try:
                answer = json.loads(r["payload"])
            except ValueError as exc:
                skipped.append(f"{f}: call {r['id']}: its saved answer cannot be read ({exc})")
                continue
            outcome = save(r["provider"], r["request_hash"], answer, model=r["model_actual"],
                           asked_at=r["created_at"] if origin is None else None)
            counts[outcome] += 1
            if outcome == UNSOUND:
                skipped.append(f"{f}: call {r['id']}: its saved answer is no call-log response")
    return {"stores_read": read, "kept": counts[KEPT], "replaced": counts[REPLACED], "already_kept": counts[NEWER],
            "not_kept": counts[FAILED] + counts[SKIPPED], "backups_left_out": found.backups,
            "estimates_left_out": found.estimates, "skipped": skipped}
