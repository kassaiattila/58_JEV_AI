"""OCR chain (BACKLOG 7, B5): PDF without text -> page image -> tesseract word boxes -> the shared line / cell builder.

Reuse (CLAUDE.md §3): follows the legacy sidecar (`10_AIFLOW_V4/sidecar/app/providers/tesseract_ocr.py`) - PDF to page
image (there pdf2image + poppler, here pypdfium2, already in the venv), tesseract `image_to_data` (here the CLI's TSV:
the same table, with word-level confidence), the mean word confidence as a quality signal. What is new: the word boxes
go through the same line and cell reconstruction as a PDF with a text layer (`jav/documents/pdf.py: build_layout`), so the
candidate finders, the JEV state and the verification questions work regardless of the source. The Hungarian + English
language packs came from the legacy sidecar's Docker image (`tools/tessdata`, tessdata_fast).

Engine (configs/ocr.json `engine`): `auto` = native tesseract (5.4 installed on the machine; ~7-10 s / page). 279: the
legacy sidecar's Docker image is no longer an engine, so the framework depends on nothing of the legacy project. With
no local engine, `NoOcrEngine`: the flow escalates straight to Azure when the run allows it (`ocr_with_escalation`),
otherwise it goes to the `needs_ocr` terminal with a to-do and does not crash. Azure Document Intelligence is the paid
engine (`jav/documents/azure_di.py`), reached only directly with this installation's own endpoint and key. 281: an
engine name that is none of `ENGINES` is `UnknownOcrEngine`, never read as a missing local engine.

Disk cache `runs/ocr/<doc sha256>_<output-settings hash>_<tesseract version>.json` (PII, like the JEV cache): a second
golden run needs no OCR, and the determinism measurement does not repeat the OCR (OCR is deterministic; we measure JEV).
Since 076 the key covers only the settings that can change the recognised text (`output_settings`), not where things
are on the machine, time limits or notes.
"""

from __future__ import annotations

import csv
import hashlib
import http.client
import io
import json
import logging
import math
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from decimal import ROUND_CEILING, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import ValidationError

from jav.documents import pdf as pdfmod
from jav.core import cfg, jsonfile, trace
from jav.documents import azure_di, tessdata
from jav.core.config import AZURE_DI_MODEL, AZURE_USD_PER_PAGE, DATA_ROOT, PROJECT_ROOT, RUNS_DIR
from jav.documents.layout import LineLayout
from jav.documents.pdf import PdfText, build_layout, text_layer_ok
from jav.core.digest import file_sha256 as _sha256
from jav.core import observability  # 231 (E4): the calls are timed through one helper

log = logging.getLogger("jav.documents.ocr")

_CFG = cfg.load("ocr")  # the engine's own settings (227: the escalation rule is read when it applies, `ESCALATION`)


def config_hash() -> str:
    """The whole file's identity as it is loaded now (call log, quality signals; 227: asked, not copied at import)."""
    return cfg.config_hash("ocr")


# 076: settings that do not change what the OCR reads - where things are on this machine, time limits, the escalation
# rule (the engine that ran is in the key anyway), notes and the version record. `None` drops the whole section.
_NOT_OUTPUT: dict[str, tuple[str, ...] | None] = {
    "meta": None,
    "cache_dir": None,
    "escalation": None,
    # 282: which pages of a text document are scans; the recognition of a page does not depend on it
    "scanned_pages": None,
    # 278: where a fresh installation fetches the language packs from; the packs themselves are the ones in use
    "tesseract": ("timeout_s", "exe_candidates", "language_packs"),
    # 121: the REST API version is in the engine version instead (`engine_version`), so the earlier texts stay reusable;
    # 279: how a call is sent and checked (repeats, waits, the largest file) changes no recognised text; the legacy
    # sidecar's settings stay listed so that an older config's key is computed as it was (`rekey_cache`)
    "azure_di": ("timeout_s", "api_version", "poll_interval_s", "retries", "retry_max_wait_s", "max_file_mb",
                 "check_timeout_s", "sidecar_url", "data_root", "container_root"),
}

# 279: sections of an older config that belonged to an engine no longer in the framework (the legacy sidecar's Docker
# image). They chose which image the Docker engine ran and changed nothing another engine reads, so the texts cached
# under an older config's key that still had them are moved to the current key (`rekey_cache`) with no new OCR.
_RETIRED_SECTIONS = frozenset({"docker"})


def output_settings(conf: dict[str, Any]) -> dict[str, Any]:
    """The part of an OCR config that can change the recognised text (076): the input of the cache key."""
    out: dict[str, Any] = {}
    for key, value in conf.items():
        drop = _NOT_OUTPUT.get(key, ())
        if key == "note" or drop is None:
            continue
        if isinstance(value, dict):
            value = {k: v for k, v in value.items() if k not in drop and k != "note"}
        out[key] = value
    return out


def output_hash(conf: dict[str, Any]) -> str:
    return hashlib.sha256(cfg.canonical(output_settings(conf)).encode("utf-8")).hexdigest()[: cfg.HASH_LEN]


CACHE_HASH = output_hash(_CFG)
_TESS = _CFG["tesseract"]
DPI: int = int(_CFG["dpi"])
CACHE_DIR = DATA_ROOT / _CFG["cache_dir"]  # 231 (E2): written data
LOW_CONF_WORD: float = float(_CFG["quality"]["low_conf_word"])
_TSV_LEVEL_WORD = "5"


class OcrUnavailableError(RuntimeError):
    """The recognition could not run (no engine, a failed engine, a blocked or failed Azure call, a page over a limit)."""


class NoOcrEngine(OcrUnavailableError):
    """279: no local engine on this machine (the native tesseract is not installed; the Docker engine is gone)."""


class UnknownOcrEngine(OcrUnavailableError):
    """281 (O1): the requested engine name is none of `ENGINES` (a mistyped parameter, `JAV_OCR_ENGINE` or
    `configs/ocr.json` `engine`). Deliberately not a `NoOcrEngine`: the escalation hands a scan to the paid Azure only
    when the local engine is truly missing, never because of a typo."""


class OcrEngineFailed(OcrUnavailableError):
    """265 (code review AI-02): the OCR engine hung (over its time limit) or failed on a page."""


class AzureBlocked(OcrUnavailableError):
    """075: the Azure call was not made in a worker run. `reason`: `off` (the run has no Azure budget: the recipe switch
    is off), `budget_exceeded` (the page reservation does not fit the run's Azure budget) or `uncertain_attempt` (an
    earlier attempt for this document has an unknown outcome; it is not repeated automatically). 265 (code review
    TOOL-03): `no_budget` (outside a run or a command's budget: never paid for). 279: `not_configured` (this
    installation has no Azure endpoint and key; until 279 `unreachable`, which the legacy sidecar route could also
    raise), `switched_off` (the installation switched the provider off: `JAV_PROVIDERS_OFF`) and `not_sendable` (a file
    the service does not read, or over its size); both are found before anything is reserved."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"azure_di: {reason}")
        self.reason = reason


class PageTooLarge(OcrUnavailableError):
    """067: a page image at the recognition resolution would exceed the `input_limits.max_page_megapixels` limit of
    `configs/service.json`; the process raises a to-do (`ocr:unavailable:PageTooLarge`) and no page image is made."""


class PagesOutsideDocument(ValueError):
    """282: a page list names a page the document does not have: the caller's mistake, never read as a broken file."""


class NoPageListed(ValueError):
    """282: a page list without a page: the caller's mistake (`ocr_pages`)."""


class EscalationOverPageCap(ValueError):
    """282: a caller asked the scanned pages' escalation together with a page cap of its own: the escalation reads within
    the regular cap only (`configs/ocr.json` `max_pages`), as the paid engine reads at most as many pages as the local
    recognition."""


class PdfRenderLimit(OcrUnavailableError):
    """077: rendering the page images went over the isolated PDF reader's time or memory limit (`jav/documents/isolated_pdf.py`,
    `pdf_reader` in `configs/service.json`); the process raises a to-do (`ocr:unavailable:PdfRenderLimit`)."""


# --- engines -----------------------------------------------------------------------------------


def _expand(p: str) -> str:
    return os.path.expandvars(p.replace("%LOCALAPPDATA%", os.environ.get("LOCALAPPDATA", "")))


@lru_cache(maxsize=1)
def native_exe() -> str | None:
    """Path of the native tesseract from the config's candidates (PATH, then the usual Windows locations), or None."""
    for cand in _TESS["exe_candidates"]:
        cand = _expand(cand)
        found = shutil.which(cand) if os.sep not in cand and "/" not in cand else (cand if Path(cand).exists() else None)
        if found:
            return found
    return None


ENGINE_ENV = "JAV_OCR_ENGINE"  # runtime override (native / azure_di) for measurements; config = default
ENGINES = ("auto", "native", "azure_di")  # 281 (O1): the engine names `engine` accepts


@lru_cache(maxsize=None)
def engine(want: str | None = None) -> str:
    """`native` | `azure_di`, by the requested engine (parameter > env > config `engine`: one of `ENGINES`) and by
    availability; `NoOcrEngine` if the local one is missing. `azure_di` is PAID: `auto` never picks it. 279: the
    legacy Docker engine is gone; asking for it is an error that says so. 281 (O1): any other name is
    `UnknownOcrEngine`, so a typo is never read as a missing local engine (which the escalation hands to Azure); the
    retired `docker` is one too, with its own message."""
    want = want or os.environ.get(ENGINE_ENV) or _CFG["engine"]
    if want == "azure_di":
        return "azure_di"
    if want == "docker":
        raise UnknownOcrEngine("the Docker OCR engine (the legacy sidecar's image) was removed in 279; use native or "
                               "azure_di")
    if want not in ENGINES:
        raise UnknownOcrEngine(f"unknown OCR engine {want!r}: the allowed values are {', '.join(ENGINES)} (the "
                               f"parameter, {ENGINE_ENV} or configs/ocr.json engine)")
    if native_exe():
        return "native"
    raise NoOcrEngine(f"no OCR engine ({want}): the native tesseract is not installed ({', '.join(_TESS['exe_candidates'])};"
                      " docs/guides/SETUP.md section 3)")


# 121: the REST API version every Azure text cached before 121 was read with (the legacy sidecar's SDK 1.0.2)
_AZURE_FIRST_API = "2024-11-30"


@lru_cache(maxsize=None)
def engine_version(eng: str) -> str:
    """The engine's version line (part of the cache key: a different binary / model may give a different result).
    121: Azure's carries the REST API version only when it differs from the one the earlier texts were read with."""
    if eng == "azure_di":
        api = str(_CFG["azure_di"].get("api_version") or _AZURE_FIRST_API)
        return "azure_di prebuilt-read" + ("" if api == _AZURE_FIRST_API else f" {api}")
    out = subprocess.run([native_exe(), "--version"], capture_output=True, text=True, timeout=30)
    first = ((out.stdout or "") + (out.stderr or "")).strip().splitlines()
    return (first[0] if first else "tesseract ?").strip()


# --- Azure Document Intelligence (121: directly; 279: the only route) -----------------------------------------------


def azure_limits() -> azure_di.Limits:
    """279: how an analysis is sent (`configs/ocr.json` `azure_di`), read when asked."""
    az = _CFG["azure_di"]
    return azure_di.Limits(timeout_s=float(az["timeout_s"]), poll_s=float(az.get("poll_interval_s", 2.0)),
                           retries=int(az.get("retries", 3)), retry_max_wait_s=float(az.get("retry_max_wait_s", 30.0)),
                           max_file_mb=float(az.get("max_file_mb", 500.0)))


def azure_api_version() -> str:
    return str(_CFG["azure_di"].get("api_version") or _AZURE_FIRST_API)


def azure_page_plan(path: Path) -> tuple[int, str | None]:
    """279 (the owner's decision of 2026-11-02): Azure reads at most as many pages as the local recognition
    (`max_pages`, 12). Returns the pages reserved at the Azure price and the page range sent (None: the whole
    document, when it has no more pages than that). A document whose page count cannot be read (an image file, a PDF
    the isolated reader cannot open) reserves the limit and sends the range; an image has one page, or a few frames."""
    cap = int(_CFG["max_pages"])
    known = len(page_sizes(path)) if Path(path).suffix.lower() == ".pdf" else 0
    if 0 < known <= cap:
        return known, None
    return cap, f"1-{cap}"


def azure_ready(path: Path) -> None:
    """279: before anything is reserved or sent: this installation has its endpoint and key (`not_configured`), and
    the file is one the service reads, within its size (`not_sendable`)."""
    if not azure_di.configured():
        raise AzureBlocked("not_configured")
    try:
        azure_di.check_sendable(path, azure_limits())
    except azure_di.AzureDiRefused as exc:
        log.warning("Azure cannot read %s: %s", Path(path).name, exc)
        raise AzureBlocked("not_sendable") from exc


def azure_words(path: Path, *, pages: str | None = None, numbered: bool = False
                ) -> tuple[list[list[dict[str, Any]]], list[float], dict[str, Any]]:
    """The word boxes of an Azure recognition, in points (inch × 72), with confidence on a 0-100 scale (the same
    signals as tesseract), directly over the REST API (`jav/documents/azure_di.py`). The original recognition is kept
    (123). 279: `pages` is the page range the service analyses and bills. 282: `numbered` adds each answered page's own
    number to the metadata (`page_numbers`), so a page list's answer is matched to its pages."""
    try:
        found = azure_di.analyze(path, model=AZURE_DI_MODEL, api_version=azure_api_version(), limits=azure_limits(),
                                 pages=pages)
    except azure_di.AzureDiRefused as exc:
        # 279: nothing was analysed, so nothing is billed: the call log settles the reservation at 0
        failure = OcrUnavailableError(f"azure_di: {exc}")
        failure.known_outcome = _calls().Outcome(response=None, model=AZURE_DI_MODEL, cost_usd=Decimal(0))  # type: ignore[attr-defined]
        raise failure from exc
    except (azure_di.AzureDiError, azure_di.AzureOutcomeUnknown, OSError, ValueError, http.client.InvalidURL) as exc:
        raise OcrUnavailableError(f"azure_di: {exc}") from exc
    except http.client.HTTPException as exc:  # 281: an answer the HTTP client could not read came after sending
        raise _billed_but_unread(path, "the answer could not be read", exc)  # its chain names the unknown outcome
    try:
        save_recognition(found)  # 123: the original, for a verifiable handover to the native reader
        words, confs, meta = azure_evidence_words(found)
        if numbered:
            meta = {**meta, "page_numbers": [_page_number(page.get("page_number")) for page in found["pages"]]}
        return words, confs, meta
    # 281: the analysis is billed by now; any failure here (a busy store, a word the reader cannot use) is uncertain
    except Exception as exc:  # noqa: BLE001 - converted with its cause and logged, never swallowed
        raise _billed_but_unread(path, "the recognition could not be kept or read", exc)  # its chain names the unknown outcome


def _page_number(value: Any) -> int | None:
    """282: an answered page's own number (None when the answer gives none); `ValueError` for any other value, which the
    billed answer's guard turns into an uncertain outcome."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("an answered page's number is no page number")
    return value


def _billed_but_unread(path: Path, what: str, exc: Exception) -> OcrUnavailableError:
    """281: an error after Azure accepted the analysis, as an unavailable recognition whose outcome is unknown: the call
    log reads it as uncertain (its maximum stays reserved and it is never sent again by itself). Logged with its cause,
    which the error keeps."""
    # the class only: a message can quote the answer (a confidence that is no number), which is no log's business
    log.warning("Azure recognition of %s after the analysis was accepted: %s (%s)", Path(path).name, what,
                type(exc).__name__)
    unknown = azure_di.AzureOutcomeUnknown(f"azure_di: {what} ({type(exc).__name__})")
    unknown.__cause__ = exc
    failure = OcrUnavailableError(str(unknown))
    failure.__cause__ = unknown
    return failure


def _ledger_row(store: Any, **row: Any) -> None:
    """281: a physical Azure call's ledger row. The analysis is billed by now, so a store too busy to write the row
    must not turn the call into a failure the worker repeats (and pays for again): the row is logged instead, with
    what it would have held, and the call log keeps the call's own outcome."""
    try:
        store.ledger_add(**row, config_hash=config_hash())  # the configuration's identity is read from the store, too
    except sqlite3.Error as exc:
        log.error("the ledger row of an Azure call could not be written (%s): run %s, model %s, cost %s USD, error %s",
                  type(exc).__name__, row.get("run_id"), row.get("model"), row.get("cost_usd"), row.get("error"))


def _calls():
    from jav.core import calls

    return calls


AZURE_PROVIDER = "azure_di"
# 121: `unavailable` (the call failed or its outcome is unknown); 279: `not_configured` (no endpoint and key here) and
# `not_sendable` (a file the service does not read); `unreachable` stays for the to-dos raised before 279
_ESCALATION_TODO = {"budget_exceeded", "uncertain_attempt", "unreachable", "unavailable", "no_budget",  # 265: no_budget
                    "not_configured", "not_sendable"}


def azure_recognise(path: Path) -> tuple[list[list[dict[str, Any]]], list[float], dict[str, Any]]:
    """075 (repeated security audit, S01): Azure DI through the shared call log. In a worker run
    (`jav.core.calls.current()`) the pages to be read are reserved at the Azure price from the run's Azure budget
    before the service is called; without an Azure budget, with too little of it, or after an attempt with an unknown
    outcome, the network is never reached (`AzureBlocked`). A repeated item gets the saved answer, not a second paid
    call. Every physical call also gets a ledger row, on the command-line path too (281: a row the store refuses is
    logged at error level with what it would have held, so a billed call never fails over it).
    279: an installation that switched the provider off is never sent anything (`switched_off`); at most `max_pages`
    pages are read (`azure_page_plan`); a start the service refused costs 0 in the call log."""
    ctx = _azure_allowed(path)
    n_pages, page_range = azure_page_plan(path)
    sha = _sha256(path)
    return _azure_call(path, ctx, n_pages=n_pages, page_range=page_range, step_id=f"{AZURE_PROVIDER}:ocr:{sha[:16]}",
                       request_hash=sha)


def _azure_allowed(path: Path) -> Any:
    """The checks before anything is reserved or sent (075, 265, 279): the provider switched on, a run with an Azure
    budget, this installation's endpoint and key, a file the service reads. Returns the run's context."""
    from jav.core import providers

    calls = _calls()
    if not providers.enabled(AZURE_PROVIDER):
        raise AzureBlocked("switched_off")
    ctx = calls.current()
    if ctx is not None and ctx.budget_scope is not None and not calls.has_budget(ctx.budget_scope, AZURE_PROVIDER):
        raise AzureBlocked("off")
    if ctx is None:  # 265 (code review TOOL-03): outside a run or a budgeted command Azure is never paid for
        raise AzureBlocked("no_budget")
    azure_ready(path)  # 279: no endpoint and key, or a file the service does not read: no reservation, no call-log row
    return ctx


def _azure_call(path: Path, ctx: Any, *, n_pages: int, page_range: str | None, step_id: str, request_hash: str,
                numbered: bool = False) -> tuple[list[list[dict[str, Any]]], list[float], dict[str, Any]]:
    """One Azure analysis through the call log: `n_pages` reserved at the Azure price from the run's Azure budget,
    `page_range` sent, a ledger row for the physical call; a repeated step (`step_id`) gets the saved answer."""
    from jav.core import store

    calls = _calls()
    ledger_run = ctx.budget_scope or "jav-ocr"

    def physical() -> calls.Outcome:
        t0 = observability.start()
        try:
            pages, confs, meta = azure_words(path, pages=page_range, numbered=numbered)
        except OcrUnavailableError as exc:
            _ledger_row(store, run_id=ledger_run, step="ocr_azure", provider=AZURE_PROVIDER, model=AZURE_DI_MODEL,
                        input_tokens=None, output_tokens=None, cost_usd=None, seconds=observability.since(t0),
                        error=type(exc).__name__)
            raise
        cost = AZURE_USD_PER_PAGE * len(pages)
        model = meta.get("model_id") or AZURE_DI_MODEL
        _ledger_row(store, run_id=ledger_run, step="ocr_azure", provider=AZURE_PROVIDER, model=model, input_tokens=None,
                    output_tokens=None, cost_usd=float(cost), seconds=observability.since(t0))
        return calls.Outcome(response={"pages": pages, "confs": confs, "meta": meta}, model=model, cost_usd=cost)

    max_cost = (AZURE_USD_PER_PAGE * n_pages).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    try:
        result = calls.invoke(run_id=ctx.budget_scope or "jav-ocr", step_id=step_id, provider=AZURE_PROVIDER,
                              model=AZURE_DI_MODEL, max_cost_usd=max_cost, budget_scope=ctx.budget_scope,
                              request_hash=request_hash, fn=physical)
    except calls.BudgetExceeded as exc:
        raise AzureBlocked("budget_exceeded") from exc
    except calls.UncertainAttempt as exc:
        raise AzureBlocked("uncertain_attempt") from exc
    out = result.response
    return out["pages"], out["confs"], out["meta"]


def escalation_review_reasons(signals: dict[str, Any] | None) -> list[str]:
    """075: a to-do when weak local text went on because the Azure escalation was blocked by the budget or by an
    uncertain earlier attempt; not when the recipe switch is off (the user chose local recognition). 121: also when
    Azure could not be reached for the document or the call failed."""
    reason = (signals or {}).get("escalation_blocked")
    return [f"ocr:escalation_blocked:{reason}"] if reason in _ESCALATION_TODO else []


AZURE_RECOGNITION_KIND = "azure_recognition"


def recognition_digest(evidence: dict[str, Any]) -> str:
    """123: the sha256 of an original Azure recognition's canonical JSON (sorted keys, no spaces)."""
    canonical = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def save_recognition(evidence: dict[str, Any]) -> str:
    """123: keep the original recognition (word polygons, page size, unit, angle) once, under its digest, so that a
    later step can verify where each recognised word came from. Returns the digest."""
    from jav.core import store

    sha = recognition_digest(evidence)
    store.save_artifact(AZURE_RECOGNITION_KIND, sha, evidence)
    return sha


def load_recognition(sha: str) -> dict[str, Any]:
    """123: a kept original recognition; KeyError when it is missing, ValueError when its content no longer matches
    its digest."""
    from jav.core import store

    evidence = store.load_artifact(AZURE_RECOGNITION_KIND, sha)
    if evidence is None:
        raise KeyError(sha)
    if recognition_digest(evidence) != sha:
        raise ValueError("The kept Azure recognition does not match its digest")
    return evidence


def azure_page_words(page: dict[str, Any]) -> list[dict[str, Any]]:
    """The words of one page of an Azure recognition, in points (281: one page at a time, so that the native reader can
    refuse only the page whose answer is broken). Raises `ValueError` for a position or a confidence that is no finite
    number."""
    scale = 72.0 if page.get("unit") == "inch" else 1.0
    words: list[dict[str, Any]] = []
    for w in page["words"]:
        poly = w.get("polygon") or []
        text = pdfmod.normalize_dashes((w.get("content") or "").strip())  # 066 Á33
        if len(poly) < 8 or not text:
            continue
        xs, ys = poly[0::2], poly[1::2]
        conf = float(w["confidence"]) * 100 if w.get("confidence") is not None else -1.0
        word = {"text": text, "x0": min(xs) * scale, "x1": max(xs) * scale, "top": min(ys) * scale,
                "bottom": max(ys) * scale, "conf": conf}
        # 281: a "NaN" text, or a value that overflows when scaled, would only fail when the answer is saved
        if not all(math.isfinite(word[k]) for k in ("x0", "x1", "top", "bottom", "conf")):
            raise ValueError("a recognised word's position or confidence is no finite number")
        words.append(word)
    return words


def azure_evidence_words(evidence: dict[str, Any]) -> tuple[list[list[dict[str, Any]]], list[float], dict[str, Any]]:
    pages = [azure_page_words(page) for page in evidence["pages"]]
    confs = [w["conf"] for words in pages for w in words if w["conf"] >= 0]
    meta = {"model_id": evidence.get("model_id"), "api_version": evidence.get("api_version"),
            "recognition_sha256": recognition_digest(evidence)}
    return pages, confs, meta


def _tesseract_args(psm: int | None = None) -> list[str]:
    return ["-l", _TESS["lang"], "--psm", str(psm if psm is not None else _TESS["psm"]), "--oem", str(_TESS["oem"]),
            "-c", "tessedit_create_tsv=1", "-c", "tessedit_create_txt=0"]


def tessdata_dir() -> Path:
    """The language data of the native recogniser: `JAV_TESSDATA_DIR` when set (153, review F2: a second checkout or a
    worktree has no `tools/tessdata` of its own), else the configured folder of this checkout."""
    return Path(os.environ["JAV_TESSDATA_DIR"]) if os.environ.get("JAV_TESSDATA_DIR") else PROJECT_ROOT / _TESS["tessdata_dir"]


def _run_tesseract(png: Path, out_base: Path, *, psm: int | None = None, eng: str = "native") -> str:
    """OCR of one page image with the native tesseract (`--tessdata-dir tools/tessdata`); returns the TSV text. 279:
    `eng` is kept for the callers' signature; the Docker engine is gone, so it is always the native one."""
    cmd = [native_exe(), str(png), str(out_base), "--tessdata-dir", str(tessdata_dir()), *_tesseract_args(psm)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=float(_TESS["timeout_s"]), check=True)
        return Path(str(out_base) + ".tsv").read_text(encoding="utf-8")
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError) as exc:
        # 265 (code review AI-02): a hung or failed engine is an unavailability (`ocr:unavailable:OcrEngineFailed`, the
        # item goes on with a to-do), not a general error retried twice
        raise OcrEngineFailed(f"the OCR engine ({eng}) failed on {png.name}: {type(exc).__name__}"
                              f"{_missing_packs_hint()}") from exc


def _missing_packs_hint() -> str:
    """278: a fresh installation's commonest cause of a failed native run, named in the failure."""
    lacking = tessdata.missing(tessdata_dir())
    if not lacking:
        return ""
    return (f"; the language pack(s) {', '.join(lacking)} are missing from {tessdata_dir()} "
            "(python -m jav.cli ocr --fetch-langs)")


# --- page images ------------------------------------------------------------------------------


def render_pages(path: str | Path, out_dir: Path, *, dpi: int = DPI, max_pages: int | None = None) -> list[Path]:
    """PDF -> page images (PNG) with pypdfium2 (no poppler). Greyscale by default, `dpi` resolution; at most
    `max_pages` pages. 077: rendered in the isolated PDF reader (`jav/documents/isolated_pdf.py`); over its time or memory limit
    `PdfRenderLimit` (a to-do, like `PageTooLarge`)."""
    max_pages = max_pages or int(_CFG["max_pages"])
    max_mp = pdfmod.input_limits().max_page_megapixels
    result = _render(path, out_dir, dpi=dpi, max_pages=max_pages, max_mp=max_mp)
    if "too_large" in result:
        page, w, h = result["too_large"]
        raise PageTooLarge(f"page {page} ({w:.0f} x {h:.0f} pt) is over {max_mp:g} MP at {dpi} dpi")
    return [Path(p) for p in result["pages"]]


def _render(path: str | Path, out_dir: Path, *, dpi: int, max_pages: int, max_mp: float, pages: list[int] | None = None
            ) -> dict[str, Any]:
    """The isolated renderer's call (`isolated_pdf.render_pages`), shared by the whole document's and a page list's
    rendering; over the reader's time or memory limit `PdfRenderLimit`."""
    from jav.documents import isolated_pdf

    listed = {} if pages is None else {"pages": list(pages)}
    try:
        return isolated_pdf.run(isolated_pdf.render_pages, kind="render", path=str(path), out_dir=str(out_dir), dpi=dpi,
                                max_pages=max_pages, grayscale=bool(_CFG.get("grayscale", True)), max_megapixels=max_mp,
                                **listed)
    except isolated_pdf.PdfReaderLimit as exc:
        raise PdfRenderLimit(str(exc)) from exc


class ListedPages(NamedTuple):
    """282: the rendered images of a page list, by page number, and the pages not rendered: over the pixel limit, and
    past the configured `max_pages`."""

    images: dict[int, Path]
    too_large: list[int]
    over_cap: list[int]


def render_some_pages(path: str | Path, out_dir: Path, pages: list[int], *, max_pages: int | None = None
                      ) -> ListedPages:
    """282: the images of some pages (1-based numbers, each once, in the order asked, at most `max_pages`, by default
    the configured one) at the recognition's resolution (`DPI`), rendered in the isolated PDF reader. A page over the
    pixel limit refuses only itself. A page the document does not have: `PagesOutsideDocument`, with nothing
    rendered; over the reader's limits `PdfRenderLimit`."""
    result = _render(path, out_dir, dpi=DPI, max_pages=max_pages or int(_CFG["max_pages"]),
                     max_mp=pdfmod.input_limits().max_page_megapixels, pages=pages)
    if "outside" in result:
        raise PagesOutsideDocument(f"pages {result['outside']} are outside the document's {result['page_count']} pages")
    return ListedPages(images={int(n): Path(p) for n, p in zip(result["numbers"], result["pages"], strict=True)},
                       too_large=[int(row[0]) for row in result["too_large"]],
                       over_cap=[int(n) for n in result["over_cap"]])


def page_sizes(path: str | Path) -> list[tuple[float, float]]:
    """Page sizes in points (pypdfium2), for normalising the word layer; the same reference for every OCR engine.
    Unreadable PDF (e.g. an image file, corrupt, or over the isolated reader's limits): [] — no word layer, the OCR
    result still stands."""
    from jav.documents import isolated_pdf

    try:
        sizes = isolated_pdf.run(isolated_pdf.page_sizes, kind="read", path=str(path))
    except (isolated_pdf.PdfReaderLimit, isolated_pdf.PdfReaderError) as exc:
        log.warning("no page sizes for %s: %s", Path(path).name, exc)
        return []
    return [tuple(s) for s in sizes] if sizes else []


# --- TSV -> word boxes (in points) ---------------------------------------------------------------


def parse_tsv(tsv_text: str, *, dpi: int = DPI) -> tuple[list[dict[str, Any]], list[float]]:
    """Tesseract TSV word rows (`level` 5) -> `{text, x0, x1, top, bottom, conf}` in points (72 / dpi), plus the
    confidences."""
    scale = 72.0 / dpi
    words: list[dict[str, Any]] = []
    confs: list[float] = []
    for r in csv.DictReader(io.StringIO(tsv_text), delimiter="\t", quoting=csv.QUOTE_NONE):
        if r.get("level") != _TSV_LEVEL_WORD:
            continue
        text = pdfmod.normalize_dashes((r.get("text") or "").strip())  # 066 Á33
        if not text:
            continue
        try:
            left, top, width, height, conf = int(r["left"]), int(r["top"]), int(r["width"]), int(r["height"]), float(r["conf"])
        except (KeyError, ValueError):
            continue
        words.append({"text": text, "x0": left * scale, "x1": (left + width) * scale, "top": top * scale, "bottom": (top + height) * scale, "conf": conf})
        if conf >= 0:
            confs.append(conf)
    return words, confs


def _recognise_images(pngs: list[Path], tmp_dir: Path, *, psm: int | None, eng: str
                      ) -> tuple[list[list[dict[str, Any]]], list[float]]:
    """The local engine's word boxes of each page image, in order, and every word's confidence."""
    pages: list[list[dict[str, Any]]] = []
    all_conf: list[float] = []
    for png in pngs:
        words, confs = parse_tsv(_run_tesseract(png, tmp_dir / png.stem, psm=psm, eng=eng))
        pages.append(words)
        all_conf.extend(confs)
    return pages, all_conf


def _signals(all_conf: list[float], pages: list[list[dict[str, Any]]], *, eng: str, psm: int | None, t0: float,
             extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """A recognition's quality signals: the confidences, the counts, the local engine's settings and the time taken."""
    local = eng != "azure_di"
    return {
        **confidence_signals(all_conf),
        "words": sum(len(p) for p in pages),
        "pages_ocr": len(pages),
        "dpi": DPI if local else None,
        "psm": (psm if psm is not None else int(_TESS["psm"])) if local else None,
        "seconds": round(time.perf_counter() - t0, 2),
        **(extra or {}),
    }


def confidence_signals(confs: list[float]) -> dict[str, float]:
    """The recognition's mean word confidence (0-1) and the share of weak words, from word confidences on 0-100."""
    return {"mean_conf": round(statistics.mean(confs) / 100.0, 4) if confs else 0.0,
            "low_conf_ratio": round(sum(1 for c in confs if c < LOW_CONF_WORD) / len(confs), 4) if confs else 1.0}


def line_tolerance(pages: list[list[dict[str, Any]]]) -> float:
    heights = [w["bottom"] - w["top"] for page in pages for w in page if w["bottom"] > w["top"]]
    if not heights:
        return 3.0
    return max(3.0, 0.45 * statistics.median(heights))  # skewed scans: line threshold ~ half the letter height


# --- cache + entry point -------------------------------------------------------------------------


def cache_key(path: Path, eng: str) -> str:
    ver = engine_version(eng).replace(" ", "_").replace("/", "_")[:40]
    return f"{_sha256(path)}_{CACHE_HASH}_{ver}"


def rekey_cache(old_conf: dict[str, Any], cache_dir: Path | None = None) -> int:
    """076: a one-off move of the cache files written under an older config's key (up to `ocr.json` 1.0.0 the key held
    the whole file's hash) to the current key. Allowed only when the older config's output settings equal the current
    ones: then the cached text is exactly what a new OCR would read, and nothing is read or paid for again. An existing
    file under the new key is never overwritten; a second run moves nothing. Returns the number of files moved. 279: a
    retired engine's section (`_RETIRED_SECTIONS`) is left out of the comparison, so dropping the Docker engine keeps
    every native and Azure text; the Docker engine's own texts are keyed by its version and are never read again."""

    def current(conf: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in output_settings(conf).items() if k not in _RETIRED_SECTIONS}

    if current(old_conf) != current(_CFG):
        raise ValueError("the older OCR config differs in a setting that changes the recognised text; its cache is not reused")
    cache_dir = CACHE_DIR if cache_dir is None else cache_dir
    whole = hashlib.sha256(("ocr" + cfg.canonical(old_conf)).encode("utf-8")).hexdigest()[: cfg.HASH_LEN]  # = cfg.config_hash
    moved = 0
    for old_key in (whole, output_hash(old_conf)):
        if old_key == CACHE_HASH:
            continue
        for f in sorted(cache_dir.glob(f"*_{old_key}_*.json")):
            target = f.with_name(f.name.replace(f"_{old_key}_", f"_{CACHE_HASH}_", 1))
            if not target.exists():
                f.rename(target)
                moved += 1
    return moved


def _to_pdftext(path: Path, data: dict[str, Any], *, cached: bool) -> PdfText:
    layout = [LineLayout.model_validate(ln) for ln in data["layout"]]
    lines = [ln.text for ln in layout]
    text = "\n".join(lines)
    ok = text_layer_ok(text)
    signals = {**data["signals"], "cached": cached, "engine": data["engine"], "engine_version": data["engine_version"], "config_hash": config_hash()}
    # 045: old cache files have no word or page-size data; the word layer is then empty (no boxes), same lines
    return PdfText(path=str(path), text=text, lines=lines, layout=layout, page_count=data["page_count"], has_text_layer=False,
                   text_source="ocr" if ok else None, ocr=signals, words=data.get("words") or [],
                   page_sizes=[tuple(s) for s in data.get("page_sizes") or []])


def _note_azure_reuse(path: Path, key: str) -> None:
    """082: in a worker run, text taken from an earlier Azure recognition is a ledger row at 0 USD under the item's
    flow identifier (`<run>:<fingerprint16>`; a document's identifier is its content fingerprint), so the cost view
    counts it among the answers reused from earlier, as it does an earlier JEV answer. Outside a run (measurements, the
    command line) nothing is written."""
    from jav.core import store
    from jav.core import calls

    ctx = calls.current()
    if ctx is None or ctx.budget_scope is None:
        return
    store.ledger_add(run_id=f"{ctx.budget_scope}:{_sha256(path)[:16]}", step="ocr_azure", provider=AZURE_PROVIDER,
                     model=AZURE_DI_MODEL, input_tokens=None, output_tokens=None, cost_usd=0.0, seconds=0.0, cached=True,
                     cache_key=key, config_hash=config_hash())


def ocr_pdf(
    path: str | Path, *, page_count: int | None = None, use_cache: bool = True, psm: int | None = None, engine_name: str | None = None,
    max_pages: int | None = None,
) -> PdfText:
    """OCR of one PDF: from the cache if present; otherwise page images + tesseract per page (or Azure DI, directly)
    + the shared layout builder. `has_text_layer` stays False (a fact), `text_source="ocr"` if the recognised
    text is usable; the `ocr` dict holds the quality signals. The engine is part of the cache key: a new engine means a
    new OCR."""
    path = Path(path)
    eng = engine(engine_name)  # OcrUnavailableError if there is no engine
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = cache_key(path, eng) + (f"_psm{psm}" if psm is not None and eng != "azure_di" else "")
    # 231 (U-A2): more pages than a processed document is recognised on is another result (its own cache entry)
    wider = max_pages is not None and max_pages > int(_CFG["max_pages"]) and eng != "azure_di"
    key += f"_pages{max_pages}" if wider else ""
    cache_file = CACHE_DIR / f"{key}.json"
    # 265 (code review AI-04): a broken cache file reads as missing (recognised again), never failing every later item
    cached = jsonfile.read_tolerant(cache_file) if use_cache else None
    if cached is not None and not _usable_entry(cached):  # 284 (W4): changed outside, still valid JSON
        log.warning("an unusable cache entry is recognised again: %s", cache_file.name)
        cached = None
    if isinstance(cached, dict):
        if not cached.get("words") and eng != "azure_di":
            cached = _backfill_words(path, cached, cache_file, psm=psm, eng=eng)
        if eng == "azure_di":
            _note_azure_reuse(path, key)
        return _to_pdftext(path, cached, cached=True)

    t0 = observability.start()  # the start of the result's own `seconds` figure; `_signals` gives the end
    extra: dict[str, Any] = {}
    if eng == "azure_di":
        pages, all_conf, extra = azure_recognise(path)
    else:
        with tempfile.TemporaryDirectory(prefix="jav_ocr_") as tmp:
            tmp_dir = Path(tmp)
            pngs = render_pages(path, tmp_dir, max_pages=max_pages if wider else None)
            pages, all_conf = _recognise_images(pngs, tmp_dir, psm=psm, eng=eng)
    layout = build_layout(pages, y_tol=line_tolerance(pages))
    signals = _signals(all_conf, pages, eng=eng, psm=psm, t0=t0, extra=extra)
    data = {
        "path": str(path), "page_count": page_count if page_count is not None else len(pages), "engine": eng,
        "engine_version": engine_version(eng), "config_hash": config_hash(), "signals": signals,
        "layout": [ln.model_dump() for ln in layout],
        "words": pages,  # 045: word boxes in points, with the line number (set by build_layout) - for the word layer
        "page_sizes": page_sizes(path),
    }
    if use_cache:
        jsonfile.write_atomic(cache_file, data)  # 265 (AI-04): whole or not at all
    return _to_pdftext(path, data, cached=False)


class RecognisedPages(NamedTuple):
    """282: the local recognition of a page list (`ocr_pages`): each recognised page's word boxes in points, by its own
    page number; the pages not recognised (over the pixel limit, past the page cap); the quality signals over the
    recognised pages (those of `ocr_pdf`); the engine, its version and the OCR settings' hash; whether it came from the
    cache."""

    pages: dict[int, list[dict[str, Any]]]
    too_large: list[int]
    over_cap: list[int]
    signals: dict[str, Any]
    engine: str
    engine_version: str
    config_hash: str
    cached: bool


def ocr_pages(path: str | Path, pages: list[int], *, page_count: int, use_cache: bool = True, psm: int | None = None,
              max_pages: int | None = None) -> RecognisedPages:
    """282: the local recognition of some pages of a PDF (the scanned pages behind a text document), by their own page
    numbers. Free and local: the paid engine is never asked here (no local engine: `NoOcrEngine`).

    Each page once; no page: `NoPageListed`; a page the document's `page_count` does not have: `PagesOutsideDocument`
    (checked before anything else). At most `max_pages` (by default the configured one; the lowest numbers) are
    recognised, the rest are `over_cap`; a page over the pixel limit is `too_large`; both are logged, and when no page could be rendered the
    result is `PageTooLarge`, as for a whole document. The cache entry is the document's key with the recognised page
    list (`_page_list_key`), written only for a whole result: a refused page depends on the input limits, which are not
    part of the key. A cache that cannot be written is logged and the result returned."""
    path = Path(path)
    wanted = sorted(dict.fromkeys(int(p) for p in pages))
    if not wanted:
        raise NoPageListed("no page to recognise")
    if outside := [p for p in wanted if not 1 <= p <= page_count]:
        raise PagesOutsideDocument(f"pages {outside} are outside the document's {page_count} pages")
    cap = max_pages or int(_CFG["max_pages"])
    taken, over_cap = wanted[:cap], wanted[cap:]
    if over_cap:
        log.warning("%s: pages %s are past the %d pages recognised (configs/ocr.json max_pages)", path.name, over_cap, cap)
    eng = engine("native")  # NoOcrEngine when the local engine is missing; never the paid one
    key = cache_key(path, eng) + _page_list_key(taken) + (f"_psm{psm}" if psm is not None else "")
    cache_file = CACHE_DIR / f"{key}.json"
    cached = _cached_pages(jsonfile.read_tolerant(cache_file), taken, cache_file, engine=eng) if use_cache else None
    if cached is not None:
        return cached._replace(over_cap=over_cap)
    t0 = observability.start()
    with tempfile.TemporaryDirectory(prefix="jav_ocr_") as tmp:
        tmp_dir = Path(tmp)
        rendered = render_some_pages(path, tmp_dir, taken, max_pages=cap)
        if rendered.too_large:
            log.warning("%s: pages %s are over the pixel limit and not recognised", path.name, rendered.too_large)
        if not rendered.images:
            raise PageTooLarge(f"pages {rendered.too_large} are over {pdfmod.input_limits().max_page_megapixels:g} MP"
                               f" at {DPI} dpi")
        numbers = sorted(rendered.images)
        words, all_conf = _recognise_images([rendered.images[n] for n in numbers], tmp_dir, psm=psm, eng=eng)
    result = RecognisedPages(pages=dict(zip(numbers, words, strict=True)), too_large=rendered.too_large,
                             over_cap=over_cap, signals=_signals(all_conf, words, eng=eng, psm=psm, t0=t0), engine=eng,
                             engine_version=engine_version(eng), config_hash=config_hash(), cached=False)
    if use_cache and not rendered.too_large:
        _keep_pages(cache_file, result, what=f"the recognition of pages {taken} of {path.name}")
    return result


def _keep_pages(cache_file: Path, result: RecognisedPages, *, what: str) -> None:
    """282: a page list's whole result as its cache entry (the entry `_cached_pages` reads back). A cache that cannot be
    written is logged: the result stands, it is only not kept for the next reading."""
    entry = {"pages": {str(n): w for n, w in result.pages.items()}, "too_large": [], "signals": result.signals,
             "engine": result.engine, "engine_version": result.engine_version}
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        jsonfile.write_atomic(cache_file, entry)  # 265 (AI-04): whole or not at all
    except OSError as exc:
        log.warning("%s was not cached: %s", what, exc)


def page_range(pages: list[int]) -> str:
    """282: a sorted page list as the service's page range: runs of consecutive pages joined (`[2, 4, 5, 6]` → "2,4-6")."""
    runs: list[list[int]] = []
    for n in pages:
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    return ",".join(str(r[0]) if len(r) == 1 else f"{r[0]}-{r[-1]}" for r in runs)


def azure_recognise_pages(path: str | Path, pages: list[int], *, use_cache: bool = True) -> RecognisedPages:
    """282: the paid Azure recognition of some pages of a PDF (a text document's weak scanned pages), those pages only.
    From the cache when the same page list was read before (in a run, a reuse row at 0 USD, as for a whole document);
    otherwise through the same checks and call log as a whole document (`azure_recognise`): the pages reserved at the
    Azure price from the run's Azure budget, the page list sent as the service's page range (`page_range`), a step and a
    request of its own for each page list, so that it is never confused with the whole document's call. The answer's
    pages are matched by their own numbers; a page the service did not answer is left out of the result, and only a
    whole result is cached (a cache that cannot be written is logged and the result returned)."""
    path = Path(path)
    taken = sorted(dict.fromkeys(int(p) for p in pages))
    if not taken:
        raise NoPageListed("no page to recognise")
    key = cache_key(path, AZURE_PROVIDER) + _page_list_key(taken)
    cache_file = CACHE_DIR / f"{key}.json"
    cached = _cached_pages(jsonfile.read_tolerant(cache_file), taken, cache_file, engine=AZURE_PROVIDER) if use_cache else None
    if cached is not None:
        _note_azure_reuse(path, key)
        return cached
    ctx = _azure_allowed(path)
    t0 = observability.start()
    sent = page_range(taken)
    sha = _sha256(path)
    words, _confs, meta = _azure_call(path, ctx, n_pages=len(taken), page_range=sent,
                                      step_id=f"{AZURE_PROVIDER}:ocr:{sha[:16]}{_page_list_key(taken)}",
                                      request_hash=hashlib.sha256(f"{sha}:{sent}".encode("ascii")).hexdigest(),
                                      numbered=True)
    meta = dict(meta)
    numbers = meta.pop("page_numbers", None) or []
    answered = {n: w for n, w in zip(numbers, words, strict=False) if n in taken}
    if missing := [n for n in taken if n not in answered]:
        log.warning("Azure did not answer pages %s of %s", missing, path.name)
    found = [answered[n] for n in sorted(answered)]
    confs = [w["conf"] for page in found for w in page if w["conf"] >= 0]
    eng = AZURE_PROVIDER
    result = RecognisedPages(pages={n: answered[n] for n in sorted(answered)}, too_large=[], over_cap=[],
                             signals=_signals(confs, found, eng=eng, psm=None, t0=t0, extra=meta), engine=eng,
                             engine_version=engine_version(eng), config_hash=config_hash(), cached=False)
    if use_cache and not missing:  # the recognition is paid for even when it cannot be kept
        _keep_pages(cache_file, result, what=f"the Azure recognition of pages {taken} of {path.name}")
    return result


def _escalate_pages(path: Path, local: RecognisedPages | None, taken: list[int], *, use_cache: bool
                    ) -> tuple[RecognisedPages | None, dict[str, Any], str | None]:
    """282: the escalation rule of a whole scan (`escalation_rule`) applied to a text document's scanned pages: weak
    local words (or no local engine at all, 279) asked of the paid engine for those pages only, within the run's Azure
    budget. Returns the recognition that goes on (the local one, the paid one, or None without either), what the
    decision read (traced with the document's save, as a whole scan's) and the reason a blocked attempt gives. Beside
    local words, a paid answer that left out a page asked is blocked as `unavailable`, as a failed call (the local
    words go on, with its to-do); without a local engine the pages it answered go on and the others stay unread."""
    first = local.signals if local is not None else {}
    inputs = {**escalation_inputs(local.engine if local is not None else None, first), "pages": taken}
    if not escalation_rule(inputs)["attempt"]:
        return local, inputs, None
    try:
        second = azure_recognise_pages(path, taken, use_cache=use_cache)
    except AzureBlocked as exc:  # 075: the local words go on; the flows raise a to-do for a block that is not the switch
        inputs["attempt"] = {"blocked": exc.reason}
        return local, inputs, exc.reason
    except (OcrUnavailableError, OSError) as exc:  # 121: the call failed or its outcome is unknown
        log.warning("OCR escalation of pages %s of %s unavailable: %s: %s", taken, path.name, type(exc).__name__, exc)
        inputs["attempt"] = {"blocked": "unavailable"}
        return local, inputs, "unavailable"
    if local is not None and set(second.pages) != set(taken):  # logged by `azure_recognise_pages`
        inputs["attempt"] = {"blocked": "unavailable"}
        return local, inputs, "unavailable"
    inputs["attempt"] = {"read": bool(second.pages), "mean_conf": second.signals.get("mean_conf")}
    return (second if escalation_rule(inputs)["text"] == "escalated" else local), inputs, None


# 282: a page list longer than this many characters is named by a digest in its cache entry's file name, so an
# every-page reading of a long scanned document stays within Windows' name length (255 characters)
READABLE_PAGE_LIST = 40


def _page_list_key(taken: list[int]) -> str:
    """282: a page list's part of its cache entry's name: the page numbers while short, else the first and last page,
    the count and a digest of the list (`_cached_pages` checks an entry's pages against the list anyway)."""
    plain = "-".join(map(str, taken))
    if len(plain) <= READABLE_PAGE_LIST:
        return f"_p{plain}"
    return f"_p{taken[0]}-{taken[-1]}x{len(taken)}-{hashlib.sha256(plain.encode('ascii')).hexdigest()[:16]}"


def read_scanned_pages(pdf: PdfText, path: str | Path, *, use_cache: bool = True, max_pages: int | None = None,
                       escalate: bool = False) -> PdfText:
    """282: the scanned pages behind a text document (`pdf.pages_without_text`) recognised locally (`ocr_pages`, at
    most `max_pages`, by default the configured page cap) and taken into the document by their own page numbers. Those pages' words are the
    recognition's (`recognised_pages`; `page_recognition` holds its signals); the lines are laid out again, each
    recognised page with the recognition's line tolerance, so the text pages' lines stay as they were; the text source
    stays the text layer. `pages_without_text` keeps only the pages still unread: not recognised (over the pixel limit,
    past the page cap) or recognised without usable text (`text_layer_ok`, the same test as a text page's).

    Every page may be a scan when the text layer is only stamps over them (an electronic signature's lines on each
    page): those pages are recognised too. Any other document comes back as it is: without a text layer (the whole
    document goes to `ocr_pdf`) or without a scanned page. When the local recognition cannot run - no engine or a
    failed one (`OcrUnavailableError`), a renderer that cannot open a file whose text layer was read
    (`isolated_pdf.PdfReaderError`) or counts fewer pages (`PagesOutsideDocument`), or the local machine's files and
    commands (`OSError`, `subprocess.SubprocessError`) - the document comes back as it was read, its scanned pages
    unread with their to-do as before 282, and `page_recognition_failed` names the cause (logged too).

    282 (V3): with `escalate` (the flows' reading, `pdf_input.read_source`) the pages follow a whole scan's
    escalation rule (`_escalate_pages`): weak local words, or no local engine at all, are asked of the paid engine for
    those pages only, within the run's Azure budget; `page_recognition` keeps what the decision read (`escalation`), a
    block's reason (`escalation_blocked`) and, for the paid words, `escalated_from`. Only within the regular page cap
    (any `max_pages` with it is `EscalationOverPageCap`): the paid engine reads at most as many pages as the local one. The
    documents reader (`pdf.read_document`: the evals, the every-page reading) stays local, as for a whole scan."""
    from jav.documents.isolated_pdf import PdfReaderError

    if escalate and max_pages is not None:
        raise EscalationOverPageCap("the scanned pages escalate within the regular page cap only")
    scans = list(pdf.pages_without_text)
    if not pdf.has_text_layer or not scans:
        return pdf
    try:
        try:
            local: RecognisedPages | None = ocr_pages(path, scans, page_count=pdf.page_count, use_cache=use_cache,
                                                      max_pages=max_pages)
        except NoOcrEngine as exc:
            if not escalate:
                raise
            local, missing = None, exc  # 279: no local engine; a whole scan's rule may still ask the paid one
        if local is not None:
            taken, left_out = sorted(local.pages), set(local.too_large) | set(local.over_cap)
        else:  # only within the regular cap (`escalate`): the paid engine reads at most as many pages as the local one
            wanted, cap = sorted(dict.fromkeys(scans)), int(_CFG["max_pages"])
            taken, left_out = wanted[:cap], set(wanted[cap:])  # `ocr_pages` logged them before it looked for the engine
        inputs: dict[str, Any] | None = None
        blocked: str | None = None
        got = local
        if escalate and taken:
            got, inputs, blocked = _escalate_pages(Path(path), local, taken, use_cache=use_cache)
        if got is None:  # as `_without_local`: the reason goes to the log, the missing engine stands (its to-do)
            log.warning("no local OCR engine, and Azure could not stand in for pages %s of %s: %s", taken,
                        Path(path).name, (inputs or {}).get("attempt"))
            raise missing
    except (OcrUnavailableError, PdfReaderError, PagesOutsideDocument, OSError, subprocess.SubprocessError) as exc:
        log.warning("the scanned pages %s of %s were not recognised: %s: %s", scans, Path(path).name,
                    type(exc).__name__, exc)
        return replace(pdf, page_recognition_failed=type(exc).__name__)
    words = [[dict(w) for w in page] for page in pdf.words]  # copies: the layout numbers the lines of its own words
    words += [[] for _ in range(pdf.page_count - len(words))]
    for number, page_words in got.pages.items():
        words[number - 1] = [dict(w) for w in page_words]
    tolerance = line_tolerance(list(got.pages.values()))  # as for a whole scan: from the recognised words' height
    layout = build_layout(words, page_y_tol={number: tolerance for number in got.pages})
    lines = [ln.text for ln in layout]
    without_text = {n for n in got.pages if not text_layer_ok("\n".join(ln.text for ln in layout if ln.page == n))}
    recognition = {**got.signals, "engine": got.engine, "engine_version": got.engine_version,
                   "config_hash": got.config_hash, "cached": got.cached}
    if inputs is not None:
        recognition["escalation"] = inputs
        if blocked is not None:
            recognition["escalation_blocked"] = blocked
        if got is not local:
            recognition["escalated_from"] = local.engine if local is not None else None
    unanswered = set(taken) - set(got.pages)  # without a local engine, pages the paid answer left out
    return replace(pdf, text="\n".join(lines), lines=lines, layout=layout, words=words,
                   pages_without_text=sorted(without_text | left_out | unanswered), recognised_pages=sorted(got.pages),
                   page_recognition=recognition)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _usable_words(pages: Any) -> bool:
    """284 (W4): a cache entry's recognised pages, each a list of words with their text and a finite number for each
    side of the box (and for the confidence, when the word has one). An entry changed outside, still valid JSON, failed
    every later reading on a missing key; such an entry is recognised again instead."""
    for page in pages:
        if not isinstance(page, list):
            return False
        for word in page:
            if not (isinstance(word, dict) and isinstance(word.get("text"), str)
                    and all(_number(word.get(side)) for side in ("x0", "x1", "top", "bottom"))
                    and ("conf" not in word or _number(word["conf"]))):
                return False
    return True


def _usable_signals(signals: Any) -> bool:
    """284 (W4): the quality signals a weak recognition's to-dos are decided by (`mean_conf`, `low_conf_ratio`); an
    entry without them would have gone on without those to-dos."""
    return isinstance(signals, dict) and all(_number(signals.get(k)) for k in ("mean_conf", "low_conf_ratio"))


def _usable_entry(cached: Any) -> bool:
    """284 (W4): a whole document's cache entry `_to_pdftext` can read: its lines, its signals, its engine, its page
    count (a whole number), its page sizes (pairs of numbers above 0) and its words when it keeps them (an entry from before
    045 keeps neither and gets them back filled in)."""
    if not isinstance(cached, dict):
        return False
    words, sizes, count = cached.get("words") or [], cached.get("page_sizes") or [], cached.get("page_count")
    if not (isinstance(cached.get("layout"), list) and _usable_signals(cached.get("signals"))
            and isinstance(cached.get("engine"), str) and isinstance(cached.get("engine_version"), str)
            and isinstance(count, int) and not isinstance(count, bool) and count >= 0
            and isinstance(sizes, list) and all(isinstance(s, list) and len(s) == 2
                                                and all(_number(side) and side > 0 for side in s) for s in sizes)
            and isinstance(words, list) and _usable_words(words)):
        return False
    try:
        for line in cached["layout"]:
            LineLayout.model_validate(line)
    except ValidationError:
        return False
    return True


def _cached_pages(cached: Any, taken: list[int], cache_file: Path, *, engine: str) -> RecognisedPages | None:
    """282: a page list's cache entry as a result, or None when there is none or it is not the whole result of exactly
    these pages by this `engine` (265, AI-04: a broken entry reads as missing and is recognised again, never failing
    every later call; V3: the key names the engine by its version line, so an entry of another engine is refused too).
    The key holds the settings that change the recognised text and the engine's version; the result reports the
    engine's version line the entry keeps and, as `ocr_pdf` does, the hash of the OCR settings loaded now."""
    if cached is None:
        return None
    pages = cached.get("pages") if isinstance(cached, dict) else None
    if not (isinstance(pages, dict) and set(pages) == {str(n) for n in taken}
            and _usable_words(pages.values()) and cached.get("too_large") == []
            and _usable_signals(cached.get("signals")) and cached.get("engine") == engine
            and isinstance(cached.get("engine_version"), str)):
        log.warning("an unusable cache entry is recognised again: %s", cache_file.name)
        return None
    return RecognisedPages(pages={int(n): w for n, w in pages.items()}, too_large=[], over_cap=[],
                           signals=cached["signals"], engine=cached["engine"], engine_version=cached["engine_version"],
                           config_hash=config_hash(), cached=True)


def _backfill_words(path: Path, cached: dict[str, Any], cache_file: Path, *, psm: int | None, eng: str) -> dict[str, Any]:
    """048: a pre-045 cache entry has no word or page-size data, so such a document had no word layer (no boxes, no
    paging to the fields in the UI). The local engine is free and deterministic: we rerun it and write the word data
    into the entry ONLY if the re-read lines match the stored ones letter for letter - so the text (and with it the
    cache key of the earlier JEV requests) does not change. On a mismatch the entry stays unchanged."""
    fresh = ocr_pdf(path, page_count=cached.get("page_count"), use_cache=False, psm=psm, engine_name=eng)
    if fresh.lines != [ln["text"] for ln in cached["layout"]]:
        return cached
    cached = {**cached, "words": fresh.words, "page_sizes": [list(s) for s in fresh.page_sizes], "words_backfilled": True}
    jsonfile.write_atomic(cache_file, cached)  # 265 (AI-04)
    return cached


# 227 (plan R3b): the escalation is a decision rule, read through the loader when it applies (`cfg.Section`); the
# engine's own settings above stay as loaded (they change the text and its cache key)
ESCALATION = cfg.Section("ocr", "escalation")


def ocr_with_escalation(path: str | Path, *, page_count: int | None = None, use_cache: bool = True) -> tuple[PdfText, bool]:
    """The flow's OCR step: the default engine (auto / env); if the result is weak by the policy's `ocr.escalate_*`
    thresholds and escalation is enabled (configs/ocr.json), the text of the more accurate, paid engine (`azure_di`)
    goes on. Returns (PdfText, whether escalated). If escalation is unavailable, the local result stays; 121: the
    reason is kept in the signals (`escalation_blocked`), and the flow raises a to-do for it (`escalation_review_reasons`).
    279: with no local engine on the machine, Azure stands in when the rule allows it (`_without_local`). 281 (O1): an
    unknown engine name (`UnknownOcrEngine`) is not a missing engine; it goes back to the caller and never to Azure."""
    try:
        first = ocr_pdf(path, page_count=page_count, use_cache=use_cache)
    except NoOcrEngine as missing:
        return _without_local(path, page_count=page_count, use_cache=use_cache, missing=missing)
    if first.ocr is None:
        return first, False
    # 218 (P3b): what the decision reads goes with the text that goes on (`escalation`), traced with the document's save
    inputs = escalation_inputs(first.ocr.get("engine"), first.ocr)
    first.ocr["escalation"] = inputs
    if not escalation_rule(inputs)["attempt"]:
        return first, False
    try:
        second = ocr_pdf(path, page_count=page_count, use_cache=use_cache, engine_name=ESCALATION["engine"])
    except AzureBlocked as exc:  # 075: kept in the signals; the flow raises a to-do for a budget or uncertainty block
        first.ocr["escalation_blocked"] = exc.reason
        inputs["attempt"] = {"blocked": exc.reason}
        return first, False
    except OcrUnavailableError as exc:  # 121: the call failed or its outcome is unknown; before 121 this was silent
        log.warning("OCR escalation of %s unavailable: %s: %s", Path(path).name, type(exc).__name__, exc)  # 281
        first.ocr["escalation_blocked"] = "unavailable"
        inputs["attempt"] = {"blocked": "unavailable"}
        return first, False
    inputs["attempt"] = {"read": bool(second.ocr), "mean_conf": second.ocr.get("mean_conf") if second.ocr else None}
    if escalation_rule(inputs)["text"] == "escalated":
        second.ocr["escalated_from"] = first.ocr.get("engine")
        second.ocr["escalation"] = inputs
        if not second.words and first.words:
            # 049: the old Azure cache has no word data (calling it again is paid). The text stays Azure's; the word
            # layer (boxes, paging to the field) is built from the local OCR's word positions; anything not found there
            # gets no box.
            second.words, second.page_sizes = first.words, first.page_sizes
            second.ocr["words_from"] = first.ocr.get("engine")
        return second, True
    return first, False


def escalation_inputs(first_engine: str | None, first: dict[str, Any]) -> dict[str, Any]:
    """What the escalation's decision reads (`escalation_rule`) before its attempt: whether an engine is forced, the
    switch and the paid engine (`configs/ocr.json` `escalation`), and the first recognition's engine (None: no local
    engine, 279) and confidences. 282: one place for a whole scan and for a text document's scanned pages."""
    return {"forced": bool(os.environ.get(ENGINE_ENV)), "enabled": bool(ESCALATION.get("enabled")),
            "engine": ESCALATION.get("engine"), "attempt": None,
            "first": {"engine": first_engine, "mean_conf": first.get("mean_conf"),
                      "low_conf_ratio": first.get("low_conf_ratio")}}


def _without_local(path: str | Path, *, page_count: int | None, use_cache: bool, missing: NoOcrEngine) -> tuple[PdfText, bool]:
    """279: no local engine on this machine. A missing local text is the weakest there is, so the rule asks the paid
    engine at once when it would escalate at all (escalation on, no engine forced), within the run's Azure budget as
    always. If Azure is blocked or fails, the missing engine stands (an `ocr:unavailable:NoOcrEngine` to-do) and the
    block's reason goes to the log."""
    inputs = escalation_inputs(None, {})
    if not escalation_rule(inputs)["attempt"]:
        raise missing
    try:
        second = ocr_pdf(path, page_count=page_count, use_cache=use_cache, engine_name=ESCALATION["engine"])
    except OcrUnavailableError as exc:
        log.warning("no local OCR engine, and Azure could not stand in for %s: %s", Path(path).name, exc)
        raise missing from exc
    inputs["attempt"] = {"read": bool(second.ocr), "mean_conf": second.ocr.get("mean_conf") if second.ocr else None}
    if second.ocr is not None:
        second.ocr["escalated_from"] = None
        second.ocr["escalation"] = inputs
    return second, True


# --- 218 (plan P3 P3b): the escalation as a pure rule, traced with the document's save --------------------------------

ESCALATION_POINT = "ocr.escalation"


def quality_limits() -> dict[str, float]:
    """The OCR quality thresholds (`configs/policy.json` `ocr`: the to-dos of weak text, the escalation), read when
    asked. 227 (plan R3c): this section of the shared rule file is read here only; the decision rules
    (`jav.ai.policy.ocr_review_reasons`) ask this module."""
    return {k: float(v) for k, v in cfg.load("policy").get("ocr", {}).items()}


def ocr_should_escalate(mean_conf: float | None, low_conf_ratio: float | None) -> bool:
    """Weak local OCR (below / above the policy's `ocr.escalate_*` thresholds) -> switch to the more accurate, paid
    engine (configs/ocr.json `escalation`); the decision is data, the signals stay raw in the state. 227 (plan R3c):
    this layer's rule (until then the AI layer's)."""
    limits = quality_limits()
    if mean_conf is not None and mean_conf < limits.get("escalate_min_mean_conf", 0.0):
        return True
    return low_conf_ratio is not None and low_conf_ratio > limits.get("escalate_max_low_conf_ratio", 1.0)


def escalation_rule(inputs: dict[str, Any]) -> dict[str, Any]:
    """Whether a document's local OCR text is asked of the more accurate, paid engine, and which text goes on: not
    when an engine is forced for a measurement (`forced`), escalation is off (`configs/ocr.json` `escalation`) or the
    local text came from the paid engine already; otherwise when the local text is weak by the policy's
    `ocr.escalate_*` thresholds. The attempt's outcome is an input (`attempt`): blocked (the run's budget, an uncertain
    earlier attempt, unreachable: the local text goes on, with a to-do for a block that is not the recipe switch), or
    read: the paid text goes on unless it is weaker. `text` is None when the rule asks for an attempt that was not made
    (a changed rule replayed on a document the earlier one did not escalate). 279: no local text at all (no local
    engine on the machine, `first.engine` None) is asked like a weak one."""
    first, tried = inputs["first"], inputs["attempt"]
    no_local = first["engine"] is None
    attempt = (not inputs["forced"] and inputs["enabled"]
               and (no_local or (first["engine"] != inputs["engine"]
                                 and ocr_should_escalate(first["mean_conf"], first["low_conf_ratio"]))))
    if not attempt:
        return {"attempt": False, "text": "local", "reasons": []}
    if tried is None:
        return {"attempt": True, "text": None, "reasons": []}
    if "blocked" in tried:
        return {"attempt": True, "text": "local", "reasons": escalation_review_reasons({"escalation_blocked": tried["blocked"]})}
    better = tried["read"] and (tried["mean_conf"] or 0) >= (first["mean_conf"] or 0)
    return {"attempt": True, "text": "escalated" if better else "local", "reasons": []}


ESCALATION_KEYS = {"ocr.json": ("escalation.enabled", "escalation.engine"),
                   "policy.json": ("ocr.escalate_min_mean_conf", "ocr.escalate_max_low_conf_ratio")}


def trace_escalation(c: Any, inputs: dict[str, Any] | None, *, doc_id: str, run_id: str | None) -> None:
    """The escalation's decision in the caller's write transaction (the document's save); nothing for a text that was
    not recognised here (a text layer, no engine, or a state recognised before the trace)."""
    if inputs is not None:
        trace.record_in(c, ESCALATION_POINT, subject=("document", doc_id), inputs=inputs, outcome=escalation_rule(inputs),
                        keys=ESCALATION_KEYS, run_id=run_id)


trace.register(trace.Point(
    ESCALATION_POINT, owner=__name__, files=("ocr.json", "policy.json"), rule=escalation_rule,
    what="whether a document's weak local OCR text is asked of the more accurate, paid engine, which text goes on, and "
         "the to-do of an escalation the run's budget or an uncertain earlier attempt blocked",
    not_for="the recognition itself (the engines' confidences are inputs) or the to-dos of the text that goes on (weak "
            "words, pages left out: the extraction's earlier to-dos)"))


AZURE_CHECK_FILE = RUNS_DIR / "azure-check.json"  # 279: the last free check of the endpoint and key (no secret in it)


def check_azure() -> dict[str, Any]:
    """279: the free check of this installation's Azure endpoint and key (`azure_di.check`: the resource's details,
    nothing analysed, not billed, not in the call log); its outcome is kept for the status views. A provider switched
    off is not asked."""
    from datetime import datetime, timezone

    from jav.core import providers

    if not providers.enabled(AZURE_PROVIDER):
        found = azure_di.CheckResult(False, "switched_off", azure_di.endpoint_host())
    else:
        found = azure_di.check(api_version=azure_api_version(), timeout_s=float(_CFG["azure_di"].get("check_timeout_s", 15)))
    out = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": found.ok, "reason": found.reason,
           "host": found.host, "custom_models": found.custom_models}
    jsonfile.write_atomic(AZURE_CHECK_FILE, out)
    log.info("Azure check: %s", "ok" if found.ok else found.reason)
    return out


def azure_status() -> dict[str, Any]:
    """279: this installation's Azure state, without a call and without the key: whether the endpoint and key are
    set, whether the provider is switched on, the endpoint's host, the model, the API version, the page limit, the
    price and the last free check (`check_azure`; None before the first)."""
    from jav.core import providers

    last = jsonfile.read_tolerant(AZURE_CHECK_FILE)
    return {"configured": azure_di.configured(), "enabled": providers.enabled(AZURE_PROVIDER),
            "host": azure_di.endpoint_host(), "model": AZURE_DI_MODEL, "api_version": azure_api_version(),
            "max_pages": int(_CFG["max_pages"]), "usd_per_page": str(AZURE_USD_PER_PAGE),
            "escalation": bool(ESCALATION.get("enabled")), "last_check": last if isinstance(last, dict) else None}


def status() -> dict[str, Any]:
    """Admin / preflight: which engine, version, language packs, cache size; 279: and the Azure state."""
    out: dict[str, Any] = {"config_version": cfg.version("ocr"), "config_hash": config_hash(), "native_exe": native_exe(),
                           "azure_direct": azure_di.configured(),  # 121: kept for its readers; the same as azure.configured
                           "azure": azure_status(), "engine_env": os.environ.get(ENGINE_ENV)}
    try:
        out["engine"] = engine()
        out["engine_version"] = engine_version(out["engine"])
    except OcrUnavailableError as exc:
        out["engine"] = None
        out["error"] = str(exc)
        out["error_kind"] = type(exc).__name__  # 281: a mistyped engine name is no missing installation
    packs = tessdata.state(tessdata_dir())  # 278: the required ones missing, and pinned ones that differ
    out["tessdata"] = packs["present"]
    out["tessdata_dir"] = packs["folder"]
    out["tessdata_missing"] = packs["missing"]
    out["tessdata_differs"] = packs["differs"]
    out["cache_files"] = len(list(CACHE_DIR.glob("*.json"))) if CACHE_DIR.exists() else 0
    return out


if __name__ == "__main__":  # quick manual test: python -m jav.documents.ocr <pdf>
    r = ocr_pdf(sys.argv[1], use_cache=False)
    print(json.dumps(r.ocr, ensure_ascii=False))
    print("\n".join(r.lines[:80]))
