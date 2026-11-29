"""Azure Document Intelligence called directly over its REST API (121; 279: the only route).

The document's bytes are sent straight to the service: one request starts the analysis, then its result is read until
it is ready. Since 279 nothing else reaches Azure: the legacy sidecar route is gone, so the framework needs only its own
endpoint and key (`AZURE_DI_ENDPOINT`, `AZURE_DI_KEY` in `.env`).

Reuse (CLAUDE.md §3): ported from the legacy sidecar (`10_AIFLOW_V4/sidecar/app/providers/azure_di.py`, which uses the
azure-ai-documentintelligence 1.0.2 SDK, and `sidecar/app/ocr_evidence.py` `capture_azure`, @4256cba). The standard
library's HTTP client replaces the SDK, and the result becomes the same evidence dictionary, so `jav/documents/ocr.py`
`azure_evidence_words` reads both the texts kept from before 279 and new ones. 279 adds what the legacy code lacked: a
page range (`pages`, the service bills only the pages it analyses), a size and format check before anything is sent,
repeating a refused or throttled start (429 and 5xx, the service's advice on throttling), and a free check of the
endpoint and key (`check`, the resource details: `GET /documentintelligence/info`). The cost, the budget and the call
log stay in `jav/documents/ocr.py` `azure_recognise`.

Errors: `AzureDiError` is a definite failure (not configured, refused, an error answer, a failed analysis); the
service did not produce a result to pay for. `AzureDiRefused` is the subset where the service refused to start the
analysis (or the request never left this machine): nothing was analysed, so nothing is billed. `AzureOutcomeUnknown`
means the analysis was accepted, so it may be billed, but its result could not be read; the call log records it as
uncertain and it is never repeated automatically.

281: no message, log line or error chain holds the key. A key a request header cannot carry (a line break left by a
value written over several lines, a letter outside Latin-1) is refused before any request is built, naming only its
variable, and an error the HTTP client raises while it builds the request is named by its class alone, as its message
may quote the header. Every other cause that reaches a message or the check's detail is masked
(`jav.core.applog.redact`).
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jav.core.applog import error_line, redact
from jav.core.config import AZURE_DI_ENV_VARS

log = logging.getLogger("jav.documents.azure_di")

ENDPOINT_ENV, KEY_ENV = AZURE_DI_ENV_VARS
_KEY_HEADER = "Ocp-Apim-Subscription-Key"
_UNSENDABLE_KEY = f"{KEY_ENV} holds a character a request header cannot carry"
_CAUSE_CHARS = 200
MAX_RESPONSE_BYTES = 64 * 1024 * 1024  # a 12-page result is far below; a larger answer is refused, not read into memory
_MAX_POLL_S = 10.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
"""279: a start the service refused for load or a passing fault (the service's advice: repeat with a growing wait);
any other refusal (400 bad document, 401 wrong key, 404 wrong address or model) is final."""

# 279: the inputs the service reads (Microsoft Learn, "Service quotas and limits", v4.0, read 2026-11-02): PDF and the
# image formats; the Office formats are read by this framework's own readers and never sent. The bytes go as
# `application/octet-stream`, as they always did (the service recognises the format itself).
SUFFIXES = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".heif", ".heic"})
_CONTENT_TYPE = "application/octet-stream"


class AzureDiError(RuntimeError):
    """A definite failure: the request was refused or not sent, or the analysis failed."""


class AzureDiRefused(AzureDiError):
    """279: the analysis never started: the document was not sent (too large, a format the service does not read, no
    connection) or the service refused to start it. Nothing was analysed, so nothing is billed."""


class AzureOutcomeUnknown(RuntimeError):
    """The analysis was accepted but its result could not be read (lost answer, time limit, unexpected address)."""


@dataclass(frozen=True)
class Limits:
    """279: how one analysis is sent (`configs/ocr.json` `azure_di`): the whole call's time limit, the wait between
    two reads of the result, how often a refused start is repeated and the longest wait before it, the largest file."""

    timeout_s: float
    poll_s: float = 2.0
    retries: int = 3
    retry_max_wait_s: float = 30.0
    max_file_mb: float = 500.0


def configured() -> bool:
    """Whether the endpoint and the key are both set (the local `.env`; never printed or logged)."""
    return bool(os.environ.get(ENDPOINT_ENV, "").strip() and os.environ.get(KEY_ENV, "").strip())


def endpoint_host() -> str | None:
    """279: the endpoint's host name, for the status views (an address, not a secret); None when it is not set or not
    an https address."""
    try:
        return _endpoint().hostname
    except AzureDiError:
        return None


def _endpoint() -> urllib.parse.SplitResult:
    raw = os.environ.get(ENDPOINT_ENV, "").strip()
    if not raw or not os.environ.get(KEY_ENV, "").strip():
        raise AzureDiRefused(f"azure_di: {ENDPOINT_ENV} and {KEY_ENV} are not both set")
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname:
        raise AzureDiRefused(f"azure_di: {ENDPOINT_ENV} must be an https address")
    return parts


def _base() -> tuple[urllib.parse.SplitResult, str]:
    endpoint = _endpoint()
    return endpoint, urllib.parse.urlunsplit((endpoint.scheme, endpoint.netloc, endpoint.path.rstrip("/"), "", ""))


def _read_json(resp: Any) -> dict[str, Any]:
    body = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise AzureOutcomeUnknown("azure_di: the result is larger than the allowed size")
    return json.loads(body.decode("utf-8"))


def _retry_after(resp: Any, default: float, cap: float = _MAX_POLL_S) -> float:
    try:
        return min(cap, max(0.0, float(resp.headers.get("Retry-After"))))
    except (TypeError, ValueError, AttributeError):
        return default


def _backoff(attempt: int, limits: Limits) -> float:
    """281: the wait before a repeated start when the service names none: 1, 2, 4… s, never over the limit's longest
    wait (`retry_max_wait_s`)."""
    return min(limits.retry_max_wait_s, 2.0 ** attempt)


def _cause(exc: BaseException) -> str:
    """281: an error's class and message, for an error message or the check's detail. A `URLError` that wraps the
    socket's error is named by that error. Masked first, then cut (`applog.error_line`). Only for errors raised after the
    request was built: those carry no key."""
    inner = exc.reason if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException) else exc
    return error_line(inner, limit=_CAUSE_CHARS)


def _request(url: str, key: str, body: bytes | None = None) -> urllib.request.Request:
    """281: a request to the service with the key header (a POST when it has a body). A key with anything but visible
    ASCII characters (a line break, a letter outside Latin-1) would make the HTTP client fail with the whole key in its
    message; it is refused here, before anything is built or sent, naming only its variable (`AzureDiRefused`)."""
    if not key or not all("!" <= ch <= "~" for ch in key):
        raise AzureDiRefused(f"azure_di: {_UNSENDABLE_KEY}; nothing was sent")
    headers = {_KEY_HEADER: key, **({"Content-Type": _CONTENT_TYPE} if body is not None else {})}
    return urllib.request.Request(url, data=body, method="POST" if body is not None else "GET", headers=headers)


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """281: a redirect is answered as the HTTP error it is, never followed. urllib copies a request's headers onto the
    redirected one, so the key would reach the host named in `Location`, even over plain http; and the answer would
    come from a host the endpoint check never saw. Every 3xx handler declines before urllib reads `Location` (an
    address it cannot parse would raise `ValueError` there, which reads as "nothing was sent"), so urllib raises the
    answer's `HTTPError`."""

    def http_error_302(self, req, fp, code, msg, headers):  # urllib's signature; every argument unused
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _urlopen(request: urllib.request.Request, timeout: float) -> Any:
    """281: every request to the service goes through an opener that refuses redirects (`_RefuseRedirect`). It is
    built for each request, so it reads the proxy settings in force at that moment, as urllib's shared opener does
    after `install_opener(None)`: the before/after replay closes the network that way."""
    return urllib.request.build_opener(_RefuseRedirect).open(request, timeout=timeout)


def check_format(path: Path) -> None:
    """279: `AzureDiRefused` for a file the service does not read (by its extension)."""
    if Path(path).suffix.lower() not in SUFFIXES:
        raise AzureDiRefused(f"azure_di: the service does not read {Path(path).suffix or 'extensionless'} files")


def check_sendable(path: Path, limits: Limits) -> None:
    """279: before any reservation or call: the format is one the service reads and the file is within its size."""
    check_format(path)
    size_mb = Path(path).stat().st_size / (1024 * 1024)
    if size_mb > limits.max_file_mb:
        raise AzureDiRefused(f"azure_di: the file is {size_mb:.1f} MB, over the {limits.max_file_mb:g} MB the service takes")


def _start(url: str, body: bytes, key: str, limits: Limits, deadline: float) -> Any:
    """The analysis request, repeated while the service refuses it for load (`RETRY_STATUSES`) or the connection
    cannot be made, at most `limits.retries` more times, waiting as the service asks (`Retry-After`) or 1, 2, 4… s,
    never longer than `limits.retry_max_wait_s`. 281: the last refusal's cause stays in the error's message and chain,
    also when the time limit leaves no room for another repeat. A request that cannot be built (a key a header cannot
    carry, or an error the HTTP client raises while building it) is refused at once, as nothing was sent, and its
    message names the error's class only: the HTTP client's message may quote the key. An answer lost after the
    document was sent (a reset, a broken status line) is an unknown outcome, never repeated by itself."""
    attempt = 0
    while True:
        request = _request(url, key, body)  # 281: a key a header cannot carry stops here, before anything is sent
        unbuilt = None
        try:
            return _urlopen(request, timeout=max(1.0, deadline - time.monotonic()))
        except urllib.error.HTTPError as exc:
            if exc.code == 303:  # 281: "see other" answers a request whose action was carried out: it may be billed
                exc.close()
                raise AzureOutcomeUnknown("azure_di: the analysis was answered with a pointer elsewhere (HTTP 303); "
                                          "it may have been accepted") from None
            failure, why = exc, f"the service refused the analysis (HTTP {exc.code})"
            if 300 <= exc.code < 400:  # 281: a redirect is never followed, so the key stays with the configured resource
                why = (f"the service redirected the analysis to another address (HTTP {exc.code}), which is never "
                       "followed; set the endpoint to the resource's final address")
            if exc.code not in RETRY_STATUSES or attempt >= limits.retries:
                raise AzureDiRefused(f"azure_di: {why}") from exc
            wait = _retry_after(exc, _backoff(attempt, limits), cap=limits.retry_max_wait_s)
        except urllib.error.URLError as exc:
            failure, why = exc, f"the service could not be reached ({_cause(exc)})"
            if attempt >= limits.retries:
                raise AzureDiRefused(f"azure_di: {why}") from exc
            wait = _backoff(attempt, limits)
        except (ValueError, http.client.InvalidURL) as exc:  # 281: raised while the request is built: nothing was sent
            unbuilt = type(exc).__name__
        except (OSError, http.client.HTTPException) as exc:
            # 281: urllib wraps only a failure while connecting or sending in URLError; an error here came while the
            # answer was awaited (a reset, a broken status line), after the document was sent: Azure may have accepted
            # it, so the outcome is unknown and a later run must not send it again by itself
            lost = type(exc).__name__
            raise AzureOutcomeUnknown(f"azure_di: the start's answer was lost ({lost}); the analysis may have been "
                                      "accepted") from None
        if unbuilt is not None:  # raised outside the handler, so that no error in its chain carries the key
            raise AzureDiRefused(f"azure_di: the analysis request could not be built ({unbuilt}); nothing was sent")
        attempt += 1
        if time.monotonic() + wait >= deadline:
            raise AzureDiRefused(f"azure_di: {why}, and the time limit leaves no room to repeat the start") from failure
        time.sleep(wait)


def analyze(path: Path, *, model: str, api_version: str, limits: Limits, pages: str | None = None) -> dict[str, Any]:
    """Recognise the text of `path` with `model`; returns the evidence dictionary (pages, words with polygons in the
    page's unit, confidence 0-1, the model and API version). `limits.timeout_s` bounds the whole call, repeats and
    polling included. 279: `pages` (for example "1-12") is the page range the service analyses and bills."""
    check_sendable(path, limits)
    endpoint, base = _base()
    key = os.environ[KEY_ENV].strip()
    query = {"api-version": api_version, **({"pages": pages} if pages else {})}
    url = f"{base}/documentintelligence/documentModels/{urllib.parse.quote(model)}:analyze?{urllib.parse.urlencode(query)}"
    deadline = time.monotonic() + float(limits.timeout_s)
    with _start(url, Path(path).read_bytes(), key, limits, deadline) as resp:
        operation = resp.headers.get("Operation-Location")
        wait = _retry_after(resp, limits.poll_s)
    # From here the analysis is accepted and may be billed: every failure is an unknown outcome, raised without its
    # transport cause, so that the call log does not read a later connection error as "never sent".
    try:
        op = urllib.parse.urlsplit(operation or "")
        trusted = op.scheme == "https" and op.hostname == endpoint.hostname
    except ValueError:  # 281: an address that cannot be read (an unbalanced bracket, say) is no result address either
        trusted = False
    if not trusted:
        raise AzureOutcomeUnknown("azure_di: the result address is missing or on another host; the key is not sent there")
    while True:
        if time.monotonic() >= deadline:
            raise AzureOutcomeUnknown(f"azure_di: no result within {limits.timeout_s} s")
        time.sleep(wait)
        poll = _request(operation, key)  # 281: the one builder of a request carrying the key
        try:
            with _urlopen(poll, timeout=max(1.0, deadline - time.monotonic())) as resp:
                answer = _read_json(resp)
                wait = _retry_after(resp, limits.poll_s)
        except urllib.error.HTTPError as exc:
            if exc.code in RETRY_STATUSES:  # 279: a throttled read of the result is read again, within the time limit
                wait = _retry_after(exc, limits.poll_s * 2, cap=limits.retry_max_wait_s)
                continue
            raise AzureOutcomeUnknown(f"azure_di: the result could not be read (HTTP {exc.code})") from None
        except AzureOutcomeUnknown:
            raise
        # 281: or a broken or cut answer, or one too deeply nested to be parsed
        except (OSError, ValueError, http.client.HTTPException, RecursionError, MemoryError) as exc:
            raise AzureOutcomeUnknown(f"azure_di: the result could not be read ({type(exc).__name__})") from None
        if not isinstance(answer, dict):  # 281: valid JSON, but no answer object
            raise AzureOutcomeUnknown(f"azure_di: the result answer is no object ({type(answer).__name__})")
        status = answer.get("status")
        if status == "succeeded":
            try:
                found = evidence(answer.get("analyzeResult") or {})
            # 281: a succeeded result of a shape the reader cannot use, or one too large to turn into evidence
            except (AttributeError, TypeError, RecursionError, MemoryError) as exc:
                raise AzureOutcomeUnknown(f"azure_di: the succeeded result could not be read ({type(exc).__name__})"
                                          ) from None
            if not found["pages"]:  # 281: billed for the pages it analysed, so never settled at 0 as an empty result
                raise AzureOutcomeUnknown("azure_di: the succeeded result holds no page")
            return found
        if status == "failed":
            error = answer.get("error")
            code = (error.get("code") if isinstance(error, dict) else None) or "unknown"
            raise AzureDiError(f"azure_di: the analysis failed ({code})")
        if status not in ("notStarted", "running"):
            raise AzureOutcomeUnknown(f"azure_di: unexpected analysis status {status!r}")


def analyze_read(path: Path, *, model: str, api_version: str, timeout_s: float, poll_s: float) -> dict[str, Any]:
    """121's entry point, kept for its callers: `analyze` with the default limits and no page range."""
    return analyze(path, model=model, api_version=api_version, limits=Limits(timeout_s=timeout_s, poll_s=poll_s))


@dataclass(frozen=True)
class CheckResult:
    """279: the outcome of the free check. `ok`: the endpoint answered and accepted the key. `reason`: why not
    (`not_configured`, also for a key a request header cannot carry or a request the HTTP client could not build;
    `not_https`, `refused_key` for 401/403, `not_found` for 404, `http_<code>`, `unreachable` when no answer came,
    `bad_answer` for an answer that is not JSON, too large or without the resource's details). `custom_models`: what
    the resource reported (its custom-model count and limit), as a sign that the answer came from a Document
    Intelligence resource. 281: `detail`, the cause of a failed check (the error's class and, after the request was
    built, its message; or what the answer lacked), masked; never the answer itself or the key."""

    ok: bool
    reason: str | None = None
    host: str | None = None
    custom_models: dict[str, Any] | None = None
    detail: str | None = None


def check(*, api_version: str, timeout_s: float = 15.0) -> CheckResult:
    """279: a free check of the endpoint and the key: the resource's details (`GET /documentintelligence/info`, the
    SDK's `get_resource_details`), which analyse nothing and are not billed. The key is sent only to the configured
    https host; the answer is never logged. 281: every failed check is logged with its cause, which its `detail`
    keeps."""
    if not configured():
        return _check_failed("not_configured", None, f"{ENDPOINT_ENV} and {KEY_ENV} are not both set")
    try:
        endpoint, base = _base()
    except AzureDiError:
        return _check_failed("not_https", None, f"{ENDPOINT_ENV} must be an https address")
    host = endpoint.hostname
    url = f"{base}/documentintelligence/info?{urllib.parse.urlencode({'api-version': api_version})}"
    try:
        request = _request(url, os.environ[KEY_ENV].strip())
    except AzureDiRefused:  # 281: a key that cannot be sent is no usable configuration; nothing was built
        return _check_failed("not_configured", host, _UNSENDABLE_KEY)
    try:
        resp = _urlopen(request, timeout=timeout_s)
    except urllib.error.HTTPError as exc:
        reason = "refused_key" if exc.code in (401, 403) else "not_found" if exc.code == 404 else f"http_{exc.code}"
        return _check_failed(reason, host, _cause(exc))
    except OSError as exc:  # no answer: the connection, the TLS handshake or the sending failed
        return _check_failed("unreachable", host, _cause(exc))
    except ValueError as exc:  # 281: the HTTP client could not build the request: nothing was sent, and no answer came
        return _check_failed("not_configured", host, f"the request could not be built ({type(exc).__name__})")
    except http.client.InvalidURL as exc:  # 281: the endpoint's address cannot be used (a port that is no number)
        return _check_failed("not_configured", host, f"the endpoint's address cannot be used ({type(exc).__name__})")
    except http.client.HTTPException as exc:  # 281: no usable answer (a broken status line, a header too long)
        return _check_failed("unreachable", host, _cause(exc))
    with resp:
        try:
            answer = _read_json(resp)
        except (OSError, http.client.HTTPException) as exc:  # the answer broke off while it was read (281: or was cut)
            return _check_failed("unreachable", host, _cause(exc))
        # 281: an answer came, but not JSON (or UTF-8), too large, or too deeply nested
        except (ValueError, AzureOutcomeUnknown, RecursionError) as exc:
            return _check_failed("bad_answer", host, _cause(exc))
    models = answer.get("customDocumentModels") if isinstance(answer, dict) else None
    if not isinstance(models, dict):
        return _check_failed("bad_answer", host, "the answer has no customDocumentModels object")
    return CheckResult(True, None, host, {k: models.get(k) for k in ("count", "limit")})


def _check_failed(reason: str, host: str | None, detail: str) -> CheckResult:
    """281: a failed check, logged with its cause. The cause is masked (`redact`) and never holds the answer or the
    key."""
    detail = redact(detail)
    log.warning("Azure check failed: %s (%s)", reason, detail)
    return CheckResult(False, reason, host, detail=detail)


def evidence(result: dict[str, Any]) -> dict[str, Any]:
    """The REST `analyzeResult` as the evidence dictionary (the legacy sidecar's `capture_azure` shape): the original
    words, polygons and confidences, unchanged."""
    pages = []
    for page in result.get("pages") or []:
        words = [{"content": w.get("content"), "polygon": w.get("polygon"), "confidence": w.get("confidence"),
                  "span": w.get("span")} for w in page.get("words") or []]
        pages.append({"page_number": page.get("pageNumber"), "width": page.get("width"), "height": page.get("height"),
                      "unit": page.get("unit"), "angle": page.get("angle"), "words_present": page.get("words") is not None,
                      "words": words, "lines": [ln.get("content") for ln in page.get("lines") or []]})
    return {"provider": "azure_di", "content": result.get("content"), "model_id": _text(result.get("modelId")),
            "api_version": _text(result.get("apiVersion")), "pages": pages}


def _text(value: Any) -> str | None:
    """281: an identity the answer names (its model, its API version) is kept only as text: it is written to the call
    log's columns, where a list or an object would fail to bind, and then fail every recovery of the call."""
    return value if isinstance(value, str) else None
