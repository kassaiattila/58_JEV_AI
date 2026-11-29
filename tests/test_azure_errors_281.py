"""281 (the gate calibration's findings in released code): Azure Document Intelligence's error paths.

A start that could not be made (`URLError`) is repeated like a throttled one, within the repeats and the waits the
limits allow, and then settles at cost 0 in the call log, as does one stopped by the time limit; the error keeps its
cause. The free check of the endpoint and the key tells an answer that is not JSON, or too large, (`bad_answer`) from a
service that could not be reached (`unreachable`), and keeps the cause in its detail. A key a request header cannot
carry (a line break, a letter outside Latin-1) is refused before anything is built or sent, and no message, log line or
error chain ever holds it. The service is a fake (`tests/azure_fake.py`); no network, no paid call.
"""

from __future__ import annotations

import http.client
import io
import logging
import sqlite3
import traceback
import urllib.error
from unittest.mock import patch

import pytest

from jav.core import applog, store
from jav.documents import azure_di, ocr
from tests.azure_fake import ENDPOINT, HOST, INFO, FakeAzure, Reply, http_error, result
from tests.test_azure_standalone_279 import _escalate, _invocations, scan  # noqa: F401 (`scan` is the fixture)

KEY = "test-key-not-real"
# 281: keys a request header cannot carry. Shorter than the masking helper's shortest secret (`ENV_SECRET_MIN_LEN`),
# so only the code's own care keeps them out of a message, not the mask; each is looked for by its two halves.
UNSENDABLE = {"line_break": "Zq7\nWv4", "outside_latin1": "Zq7\u0151Wv4", "space": "Zq7 Wv4", "tab": "Zq7\tWv4",
              "latin1_letter": "Zq7\u00e9Wv4", "delete": "Zq7\x7fWv4"}  # 281: visible ASCII only, as Azure keys are
HALVES = ("Zq7", "Wv4")
SENDABLE_SHORT = "Zq7xWv4"  # a key the header can carry, for an error raised inside the HTTP client
MARKER = "answer-marker-Kq9Zt"  # a distinctive text in an answer's body, which must never be logged or kept


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, KEY)


@pytest.fixture
def fresh_secrets():
    """The masking helper reads the secret values once; a test that sets its own key reads them again."""
    applog.reset_secrets()
    yield
    applog.reset_secrets()


@pytest.fixture
def doc(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"%PDF-1.4 a scan")
    return path


@pytest.fixture
def nothing_sent():
    """`urlopen` fails the test if it is ever reached: the request must stop before anything leaves this machine."""
    reached: list = []

    def urlopen(request, timeout=None):
        reached.append(request)
        pytest.fail("a request with a key a header cannot carry reached urlopen")

    with patch("jav.documents.azure_di._urlopen", urlopen):
        yield reached


def _refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(10061, "the target machine actively refused it"))


def _analyze(doc, limits: azure_di.Limits, fake, sleeps: list[float] | None = None) -> dict:
    """`analyze` against the fake; the waits go into `sleeps` instead of being slept."""
    waits = sleeps if sleeps is not None else []
    with patch("jav.documents.azure_di._urlopen", fake), patch.object(azure_di.time, "sleep", side_effect=waits.append):
        return azure_di.analyze(doc, model="prebuilt-read", api_version="2024-11-30", limits=limits)


def _cost_rows() -> list[tuple]:
    with store.connect() as c:
        return [tuple(r) for r in c.execute("SELECT status, cost_usd, cost_known FROM invocations WHERE provider='azure_di'")]


def _stored_text() -> str:
    """Everything the call log and the ledger keep about Azure, as one text."""
    with store.connect() as c:
        rows = [*c.execute("SELECT * FROM invocations WHERE provider='azure_di'"),
                *c.execute("SELECT * FROM ledger WHERE provider='azure_di'")]
    return " ".join(str(tuple(r)) for r in rows)


def _whole_error(exc: BaseException) -> str:
    """The error as Python prints it: its message and every error it was raised from."""
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def _holds_key(*texts: str) -> bool:
    return any(half in text for text in texts for half in HALVES)


# --- a start that could not be made -------------------------------------------------------------------------------------


def test_a_start_that_could_not_connect_is_repeated_and_then_succeeds(keys, doc):
    fake, sleeps = FakeAzure(post=[_refused(), _refused()]), []
    found = _analyze(doc, azure_di.Limits(timeout_s=60, retries=3), fake, sleeps)
    assert found["provider"] == "azure_di" and found["pages"]
    assert len(fake.post_requests) == 3 and sleeps[:2] == [1.0, 2.0]


def test_a_start_that_could_not_connect_is_repeated_and_paid_once(scan):  # noqa: F811
    fake = FakeAzure(post=[_refused(), _refused()])
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert escalated and len(fake.post_requests) == 3
    assert [s for s, *_ in _invocations()] == ["succeeded"]


def test_a_start_that_never_connects_is_refused_with_its_cause(keys, doc):
    fake = FakeAzure(post=[_refused()] * 4)
    with pytest.raises(azure_di.AzureDiRefused) as raised:
        _analyze(doc, azure_di.Limits(timeout_s=60, retries=3), fake)
    assert len(fake.post_requests) == 4  # the first and three repeats
    assert "could not be reached" in str(raised.value) and "ConnectionRefusedError" in str(raised.value)
    assert isinstance(raised.value.__cause__, urllib.error.URLError)


def test_a_start_whose_connection_fails_with_a_text_reason_names_it(keys, doc):
    fake = FakeAzure(post=[urllib.error.URLError("no host given")] * 2)
    with pytest.raises(azure_di.AzureDiRefused) as raised:
        _analyze(doc, azure_di.Limits(timeout_s=60, retries=1), fake)
    assert "URLError" in str(raised.value) and "no host given" in str(raised.value)


def test_a_start_that_never_connects_costs_nothing(scan):  # noqa: F811
    fake = FakeAzure(post=[_refused()] * 4)
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 4
    assert _cost_rows() == [("failed", "0", 1)]
    assert ocr.escalation_review_reasons(pdf.ocr) == ["ocr:escalation_blocked:unavailable"]


@pytest.mark.parametrize("failure", [_refused, lambda: http_error(503)], ids=["could_not_connect", "throttled"])
def test_the_wait_before_a_repeat_never_exceeds_its_limit(keys, doc, failure):
    fake, sleeps = FakeAzure(post=[failure() for _ in range(5)]), []
    _analyze(doc, azure_di.Limits(timeout_s=1000, retries=5, retry_max_wait_s=3.0), fake, sleeps)
    assert len(fake.post_requests) == 6 and sleeps[:5] == [1.0, 2.0, 3.0, 3.0, 3.0]


# --- the time limit ---------------------------------------------------------------------------------------------------


def test_a_start_that_cannot_connect_before_the_time_limit_is_refused_with_its_cause(keys, doc):
    fake, sleeps = FakeAzure(post=[_refused()] * 4), []
    with pytest.raises(azure_di.AzureDiRefused) as raised:
        _analyze(doc, azure_di.Limits(timeout_s=0.5, retries=3), fake, sleeps)  # the first wait (1 s) is past the limit
    assert len(fake.post_requests) == 1 and sleeps == []
    message = str(raised.value)
    assert "time limit" in message and "could not be reached" in message and "ConnectionRefusedError" in message
    assert isinstance(raised.value.__cause__, urllib.error.URLError)


def test_a_throttled_start_at_the_time_limit_names_the_refusal(keys, doc):
    fake = FakeAzure(post=[http_error(503)] * 4)
    with pytest.raises(azure_di.AzureDiRefused) as raised:
        _analyze(doc, azure_di.Limits(timeout_s=0.5, retries=3), fake)
    assert "time limit" in str(raised.value) and "HTTP 503" in str(raised.value)
    assert isinstance(raised.value.__cause__, urllib.error.HTTPError)


def test_a_start_stopped_by_the_time_limit_costs_nothing(scan, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ocr, "_CFG", {**ocr._CFG, "azure_di": {**ocr._CFG["azure_di"], "timeout_s": 0}})
    fake = FakeAzure(post=[_refused()] * 4)
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert _cost_rows() == [("failed", "0", 1)]


def test_a_start_whose_answer_was_lost_is_uncertain_not_free(scan):  # noqa: F811
    # the boundary: only a start that could not be made (URLError) or was refused is known to cost nothing; a time-out
    # while waiting for the answer comes after the document was sent, so it is neither repeated nor settled at 0
    fake = FakeAzure(post=[TimeoutError("the read timed out")])
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]


@pytest.mark.parametrize("lost", [lambda: http.client.RemoteDisconnected("Remote end closed connection"),
                                  lambda: ConnectionResetError(10054, "an existing connection was forcibly closed"),
                                  lambda: http.client.BadStatusLine("garbled")],
                         ids=["remote_disconnected", "connection_reset", "bad_status_line"])
def test_a_start_whose_answer_broke_off_after_sending_is_uncertain_and_not_repeated(scan, lost):  # noqa: F811
    """281 (the A1 gate, pre-existing): urllib wraps only a failure while connecting or sending in URLError; a reset or
    a broken status line comes while the answer is awaited, after the document was sent, so Azure may have accepted
    it. It is an unknown outcome (never repeated by itself, never settled at 0), not a definite failure."""
    fake = FakeAzure(post=[lost()])
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]


def test_a_start_whose_address_cannot_be_used_is_refused_and_costs_nothing(scan):  # noqa: F811
    fake = FakeAzure(post=[http.client.InvalidURL("nonnumeric port: 'x'")])  # raised before any connection
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert not escalated and _cost_rows() == [("failed", "0", 1)] and len(fake.post_requests) == 1  # not repeated


@pytest.mark.parametrize("error, unknown", [(http.client.BadStatusLine("garbled"), True),
                                            (http.client.InvalidURL("bad address"), False)], ids=["after_sending", "not_sent"])
def test_an_http_client_error_out_of_azure_is_an_unavailable_recognition(doc, monkeypatch, error, unknown):
    """281 (the stage gate): the recognition step wraps every error out of the Azure adapter as an unavailable
    recognition, also one of the HTTP client that is no OSError, so it gets its call-log row and never escapes. Such
    an error, but for an address that could not be built, came after sending: the call log reads it as uncertain."""
    from jav.core import calls

    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(azure_di, "analyze", broken)
    with pytest.raises(ocr.OcrUnavailableError, match="^azure_di: ") as raised:
        ocr.azure_words(doc)
    assert (calls.outcome_unknown(raised.value), calls.never_sent(raised.value)) == (unknown, not unknown)
    if not unknown:  # the address arm, not the one for an answer after sending
        assert str(raised.value) == "azure_di: bad address"


WRONG_SHAPES = {
    "null": None, "list": [], "text": "running", "number": 7,
    "result_list": {"status": "succeeded", "analyzeResult": ["a"]},
    "pages_number": {"status": "succeeded", "analyzeResult": {"pages": 3}},
    "page_text": {"status": "succeeded", "analyzeResult": {"pages": ["a"]}},
    "words_text": {"status": "succeeded", "analyzeResult": {"pages": [{"words": "ab"}]}},
    # read by the adapter, then not by the recognition step: the local handling after the billed analysis; the value
    # is quoted by the reader's error message, which must reach no log
    "confidence_text": {"status": "succeeded", "analyzeResult": {"pages": [{"unit": "inch", "words": [
        {"content": "Payable", "polygon": [1, 1, 2, 1, 2, 2, 1, 2], "confidence": MARKER}]}]}},
    # numbers that are no finite number once read and scaled; the answer could not be saved with them
    "confidence_nan": {"status": "succeeded", "analyzeResult": {"pages": [{"unit": "inch", "words": [
        {"content": "Payable", "polygon": [1, 1, 2, 1, 2, 2, 1, 2], "confidence": "NaN"}]}]}},
    "polygon_overflow": {"status": "succeeded", "analyzeResult": {"pages": [{"unit": "inch", "words": [
        {"content": "Payable", "polygon": [1e307, 1, 2, 1, 2, 2, 1, 2], "confidence": 0.9}]}]}},
    "nested_too_deep": b"[" * 100_000 + b"]" * 100_000,  # JSON the parser gives up on (RecursionError)
    # billed for the pages Azure analysed: a succeeded answer that lists none is never settled at 0
    "no_result": {"status": "succeeded"},
    "no_pages": {"status": "succeeded", "analyzeResult": {"pages": []}},
}


@pytest.mark.parametrize("answer", WRONG_SHAPES.values(), ids=WRONG_SHAPES.keys())
def test_a_result_answer_of_the_wrong_shape_is_uncertain_and_not_repeated(scan, caplog, answer):  # noqa: F811
    """281 (the stage gate's second round): the analysis was accepted and may be billed before its result is read; a
    result answer of a shape nothing can read is an unknown outcome, never a failure the worker sends and pays again."""
    caplog.set_level(logging.INFO)
    fake = FakeAzure([answer])
    with patch("jav.documents.azure_di._urlopen", fake):
        _, escalated = _escalate(scan)
        _escalate(scan)  # the same scan again: the uncertain attempt is never sent a second time
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]
    assert MARKER not in caplog.text


@pytest.mark.parametrize("error", [MemoryError, RecursionError])
def test_a_succeeded_result_too_large_to_turn_into_evidence_is_uncertain_and_not_repeated(scan, monkeypatch,  # noqa: F811
                                                                                          error):
    """281: the analysis was billed; a result that runs out of memory (or nests too deep) while it becomes evidence is
    an unknown outcome, never a failure the worker sends and pays again."""
    def too_large(result):
        raise error()

    monkeypatch.setattr(azure_di, "evidence", too_large)
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        _, escalated = _escalate(scan)
        _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]


def test_a_result_address_that_cannot_be_read_is_uncertain_and_not_repeated(scan):  # noqa: F811
    """281 (the stage gate's third round): the start was accepted before its result address is read, so an address the
    parser refuses (an unbalanced bracket) is an unknown outcome as well; the key is never sent there."""
    fake = FakeAzure(operation="https://[unbalanced/documentintelligence/documentModels/prebuilt-read/analyzeResults/1")
    with patch("jav.documents.azure_di._urlopen", fake):
        _, escalated = _escalate(scan)
        _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1 and len(fake.requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]


def test_a_paid_analysis_whose_ledger_row_cannot_be_written_still_succeeds_once(scan, monkeypatch, caplog):  # noqa: F811
    """281 (the stage gate's third round): the ledger row is written after the service answered; a store too busy for
    it must not make the billed analysis a failure the worker repeats. The row is logged instead."""
    real = store.ledger_add

    def busy(**row):
        if row.get("provider") == "azure_di":
            raise sqlite3.OperationalError("database is locked")
        return real(**row)

    monkeypatch.setattr(store, "ledger_add", busy)
    caplog.set_level(logging.ERROR, logger="jav.documents.ocr")
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        _, escalated = _escalate(scan)
        _escalate(scan)
    assert escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["succeeded"]
    assert "the ledger row of an Azure call could not be written (OperationalError)" in caplog.text


def test_a_ledger_row_whose_configuration_cannot_be_read_is_logged_not_raised(monkeypatch, caplog):
    """281 (the stage gate's fourth round): the configuration's identity is read from the store as well, so reading it
    is guarded with the row's write."""
    def busy() -> str:
        raise sqlite3.OperationalError("database is locked")

    written: list[dict] = []

    class Store:
        @staticmethod
        def ledger_add(**row) -> None:
            written.append(row)

    monkeypatch.setattr(ocr, "config_hash", busy)
    caplog.set_level(logging.ERROR, logger="jav.documents.ocr")
    ocr._ledger_row(Store, run_id="r1", step="ocr_azure", provider="azure_di", model="prebuilt-read", input_tokens=None,
                    output_tokens=None, cost_usd=0.0015, seconds=1.0)
    assert written == []
    assert "the ledger row of an Azure call could not be written (OperationalError): run r1" in caplog.text


def test_an_answers_identities_that_are_no_text_never_reach_the_call_log(scan):  # noqa: F811
    """281 (the stage gate's fourth round): the model and API version an answer names are written to the call log's
    columns; a list or an object there would fail to bind and then fail every recovery, so only text is kept."""
    answer = result()
    answer["analyzeResult"].update(modelId=["prebuilt-read", "x"], apiVersion={"v": 1})
    fake = FakeAzure([answer])
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert escalated and len(fake.post_requests) == 1
    with store.connect() as c:
        rows = c.execute("SELECT status, model_actual FROM invocations WHERE provider='azure_di'").fetchall()
    assert [tuple(r) for r in rows] == [("succeeded", "prebuilt-read")]
    assert pdf.ocr["api_version"] is None  # the reading's signals name no identity the answer did not give as text
    found = azure_di.evidence({"modelId": 7, "apiVersion": ["2024-11-30"], "pages": []})
    assert (found["model_id"], found["api_version"]) == (None, None)


def test_a_failed_azure_call_whose_ledger_row_cannot_be_written_keeps_its_own_outcome(scan, monkeypatch,  # noqa: F811
                                                                                     caplog):
    """281 (the stage gate's third round): the failed call's ledger row, too; a store error there must not replace the
    recognition's error (which the escalation catches, and whose chain holds the unknown outcome)."""
    def busy(**row):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "ledger_add", busy)
    caplog.set_level(logging.ERROR, logger="jav.documents.ocr")
    fake = FakeAzure([None])  # accepted, then a result answer that is no object
    with patch("jav.documents.azure_di._urlopen", fake):
        _, escalated = _escalate(scan)
        _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]
    assert "the ledger row of an Azure call could not be written (OperationalError)" in caplog.text


def test_a_failed_analysis_whose_error_is_no_object_is_still_a_definite_failure(doc, keys):
    fake = FakeAzure([{"status": "failed", "error": "InvalidRequest"}])
    with pytest.raises(azure_di.AzureDiError, match=r"the analysis failed \(unknown\)"):
        _analyze(doc, azure_di.Limits(timeout_s=60, retries=1), fake)


def test_a_recognition_that_cannot_be_kept_after_the_analysis_is_uncertain_and_not_repeated(scan, monkeypatch,  # noqa: F811
                                                                                          caplog):
    """281 (the stage gate's second round): the original recognition is kept after the service answered, so a busy
    store there must not make the billed analysis a failure to repeat; it is uncertain, with its ledger row."""
    def busy(evidence):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ocr, "save_recognition", busy)
    caplog.set_level(logging.WARNING, logger="jav.documents.ocr")
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        _, escalated = _escalate(scan)
        _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]
    assert ("after the analysis was accepted: the recognition could not be kept or read (OperationalError)"
            in caplog.text and "database is locked" not in caplog.text)  # the class, never the message
    with store.connect() as c:
        rows = c.execute("SELECT error FROM ledger WHERE provider='azure_di' AND step='ocr_azure'").fetchall()
    assert [r["error"] for r in rows] == ["OcrUnavailableError"]


@pytest.mark.parametrize("broken", [lambda: http.client.BadStatusLine("garbled"),
                                    lambda: http.client.IncompleteRead(b'{"status": "runn', 40),
                                    lambda: http.client.LineTooLong("header line"),
                                    lambda: MemoryError()],  # an answer too large to be held while it is parsed
                         ids=["bad_status_line", "incomplete_read", "line_too_long", "memory_error"])
def test_a_result_poll_whose_answer_is_broken_is_uncertain_and_not_repeated(scan, broken):  # noqa: F811
    """281 (the stage gate): the analysis was accepted before the result is polled; an answer the HTTP client cannot
    read there (not an OSError) is an unknown outcome as well, kept in the call log and never sent again by itself."""
    fake = FakeAzure([broken()])
    with patch("jav.documents.azure_di._urlopen", fake):
        pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [s for s, *_ in _invocations()] == ["uncertain"]


# --- a key a request header cannot carry ------------------------------------------------------------------------------


@pytest.mark.parametrize("key", UNSENDABLE.values(), ids=UNSENDABLE.keys())
def test_a_key_a_header_cannot_carry_is_refused_by_the_check_without_printing_it(monkeypatch, caplog, nothing_sent, key):
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, key)
    found = azure_di.check(api_version="2024-11-30", timeout_s=5)
    assert (found.ok, found.reason, found.host) == (False, "not_configured", HOST)  # a code the settings card knows
    assert azure_di.KEY_ENV in (found.detail or "") and "not_configured" in caplog.text
    assert not _holds_key(found.detail or "", caplog.text, repr(found)) and not nothing_sent


@pytest.mark.parametrize("key", UNSENDABLE.values(), ids=UNSENDABLE.keys())
def test_a_key_a_header_cannot_carry_is_refused_at_the_start_without_printing_it(monkeypatch, caplog, doc, nothing_sent,
                                                                                  key):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, key)
    with pytest.raises(azure_di.AzureDiRefused) as raised:  # nothing was sent: the call log settles it at 0
        azure_di.analyze(doc, model="prebuilt-read", api_version="2024-11-30", limits=azure_di.Limits(timeout_s=60))
    assert azure_di.KEY_ENV in str(raised.value) and "nothing was sent" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None  # no error in its chain holds the key
    assert not _holds_key(str(raised.value), _whole_error(raised.value), caplog.text) and not nothing_sent


@pytest.mark.parametrize("key", UNSENDABLE.values(), ids=UNSENDABLE.keys())
def test_a_key_a_header_cannot_carry_costs_nothing_and_is_stored_nowhere(scan, monkeypatch, caplog, nothing_sent,  # noqa: F811
                                                                         key):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(azure_di.KEY_ENV, key)
    pdf, escalated = _escalate(scan)
    assert not escalated and not nothing_sent
    assert _cost_rows() == [("failed", "0", 1)]
    assert ocr.escalation_review_reasons(pdf.ocr) == ["ocr:escalation_blocked:unavailable"]
    assert not _holds_key(caplog.text, _stored_text(), str(pdf.ocr))


def _client_error(key: str) -> list[ValueError]:
    """The errors the HTTP client raises for a header value it cannot send, with the value in their message."""
    return [ValueError(f"Invalid header value {key.encode()!r}"),
            UnicodeEncodeError("latin-1", f"{key} {key}", 3, 4, f"ordinal not in range(256) in {key}")]


@pytest.mark.parametrize("error", _client_error(SENDABLE_SHORT), ids=["ValueError", "UnicodeEncodeError"])
def test_a_request_the_http_client_cannot_build_is_named_by_its_class_only_in_the_check(monkeypatch, caplog, error):
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, SENDABLE_SHORT)
    with patch("jav.documents.azure_di._urlopen", side_effect=error):
        found = azure_di.check(api_version="2024-11-30", timeout_s=5)
    assert (found.ok, found.reason) == (False, "not_configured")  # no answer came, so it is no bad_answer
    assert type(error).__name__ in (found.detail or "")
    assert not _holds_key(found.detail or "", caplog.text)


@pytest.mark.parametrize("error", _client_error(SENDABLE_SHORT), ids=["ValueError", "UnicodeEncodeError"])
def test_a_request_the_http_client_cannot_build_is_named_by_its_class_only_at_the_start(monkeypatch, caplog, doc, error):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, SENDABLE_SHORT)
    with patch("jav.documents.azure_di._urlopen", side_effect=error) as urlopen, pytest.raises(azure_di.AzureDiRefused) as raised:
        azure_di.analyze(doc, model="prebuilt-read", api_version="2024-11-30", limits=azure_di.Limits(timeout_s=60))
    assert urlopen.call_count == 1  # not repeated: the same request would fail the same way
    assert type(error).__name__ in str(raised.value) and "nothing was sent" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert not _holds_key(str(raised.value), _whole_error(raised.value), caplog.text)


# --- the free check ---------------------------------------------------------------------------------------------------


def _answering(body: bytes):
    """A fake whose resource details are `body` (200), for answers `FakeAzure` cannot give (not JSON)."""
    fake = FakeAzure()

    def urlopen(request, timeout=None):
        if "/documentintelligence/info" in request.full_url:
            fake.requests.append(request)
            return Reply(body)
        return fake(request, timeout)

    return urlopen


def _check() -> azure_di.CheckResult:
    return azure_di.check(api_version="2024-11-30", timeout_s=5)


@pytest.mark.parametrize(("body", "cause"), [(b"<html>a captive portal</html>", "JSONDecodeError"),
                                             (b"\xff\xfe not utf-8", "UnicodeDecodeError"),
                                             (b"[" * 100_000 + b"]" * 100_000, "RecursionError")],
                         ids=["html", "not_utf8", "nested_too_deep"])
def test_a_check_answered_with_something_other_than_json_is_a_bad_answer(keys, body, cause):
    with patch("jav.documents.azure_di._urlopen", _answering(body)):
        found = _check()
    assert not found.ok and found.reason == "bad_answer" and found.host == HOST
    assert found.detail and found.detail.startswith(cause)


def test_a_check_answered_with_too_much_is_a_bad_answer(keys, monkeypatch):
    monkeypatch.setattr(azure_di, "MAX_RESPONSE_BYTES", 8)
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=INFO)):
        found = _check()
    assert not found.ok and found.reason == "bad_answer"
    assert found.detail and found.detail.startswith("AzureOutcomeUnknown") and "larger" in found.detail


def test_a_check_answered_without_the_resource_details_is_a_bad_answer_that_says_so(keys):
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info={"error": "not a Document Intelligence resource"})):
        found = _check()
    assert not found.ok and found.reason == "bad_answer" and "customDocumentModels" in (found.detail or "")


@pytest.mark.parametrize(("error", "cause"), [(OSError("no route to host"), "OSError: no route to host"),
                                              (_refused(), "ConnectionRefusedError"),
                                              (urllib.error.URLError("no host given"),
                                               "URLError: <urlopen error no host given>"),
                                              (TimeoutError("timed out"), "TimeoutError: timed out")],
                         ids=["os_error", "socket_error", "text_reason", "time_out"])
def test_a_check_that_reaches_nothing_is_unreachable_and_names_why(keys, error, cause):
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=error)):
        found = _check()
    assert not found.ok and found.reason == "unreachable" and cause in (found.detail or "")


def test_a_long_cause_is_cut_to_200_characters(keys):
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=OSError("x" * 500))):
        found = _check()
    assert found.reason == "unreachable" and found.detail == ("OSError: " + "x" * 500)[:200]


def test_a_cause_is_masked_before_it_is_cut(keys, caplog, fresh_secrets):
    # the key sits across the 200-character cut: masked first, no part of it survives the cut
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=OSError("y" * 185 + KEY))):
        found = _check()
    assert found.reason == "unreachable" and "***" in (found.detail or "")
    assert KEY[:6] not in (found.detail or "") and KEY[:6] not in caplog.text


def test_an_error_answer_keeps_its_reason_and_names_its_cause(keys):
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=http_error(401))):
        found = _check()
    assert (found.ok, found.reason) == (False, "refused_key") and "401" in (found.detail or "")


@pytest.mark.parametrize("answer", [lambda: _answering(f"<html>{MARKER}</html>".encode()),
                                    lambda: _answering(b"\xff" + MARKER.encode()),
                                    lambda: FakeAzure(info={"error": MARKER}),
                                    lambda: _answering(f'{{"customDocumentModels": "{MARKER}"}}'.encode())],
                         ids=["not_json", "not_utf8", "no_details", "details_not_an_object"])
def test_an_answers_body_is_neither_logged_nor_kept(keys, caplog, answer):
    caplog.set_level(logging.DEBUG)
    with patch("jav.documents.azure_di._urlopen", answer()):
        found = _check()
    assert found.reason == "bad_answer" and found.detail
    assert MARKER not in found.detail and MARKER not in caplog.text and MARKER not in repr(found)


def test_an_error_answers_body_is_neither_logged_nor_kept(keys, caplog):
    caplog.set_level(logging.DEBUG)
    body = io.BytesIO(f'{{"error": {{"message": "{MARKER}"}}}}'.encode())
    refusal = urllib.error.HTTPError(ENDPOINT, 401, "refused", {}, body)  # type: ignore[arg-type]
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=refusal)):
        found = _check()
    assert found.reason == "refused_key" and MARKER not in (found.detail or "") and MARKER not in caplog.text


def test_a_failed_check_is_logged_with_its_cause(keys, caplog):
    # (the key's absence is proven by the short keys above: this path's errors could never hold it)
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    with patch("jav.documents.azure_di._urlopen", _answering(b"not json")):
        found = _check()
    assert "bad_answer" in caplog.text and "JSONDecodeError" in caplog.text and found.reason == "bad_answer"


def test_a_key_of_visible_ascii_at_both_ends_of_the_range_is_sent(monkeypatch):
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, "!Zq7Wv4~")
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        found = _check()
    assert found.ok and [r.get_header("Ocp-apim-subscription-key") for r in fake.requests] == ["!Zq7Wv4~"]


class _BreaksOff(Reply):
    def __init__(self, error: BaseException) -> None:
        super().__init__(b"")
        self.error = error

    def read(self, *args):
        raise self.error


@pytest.mark.parametrize(("error", "cause"), [(TimeoutError("the read timed out"), "TimeoutError: the read timed out"),
                                              (ConnectionResetError(10054, "reset"), "ConnectionResetError"),
                                              (http.client.IncompleteRead(b"{\"cust", 40), "IncompleteRead")],
                         ids=["time_out", "reset", "incomplete_read"])
def test_a_check_whose_answer_breaks_off_while_read_is_unreachable(keys, error, cause):
    """281 (the A1 gate): the answer is read outside the request's own handler, so an answer that breaks off (or is
    cut, `IncompleteRead`) while it is read is no answer: `unreachable`, never `bad_answer`, and never an error out of
    the check."""
    def urlopen(request, timeout=None):
        return _BreaksOff(error)

    with patch("jav.documents.azure_di._urlopen", urlopen):
        found = _check()
    assert (found.ok, found.reason) == (False, "unreachable") and cause in (found.detail or "")


@pytest.mark.parametrize(("error", "reason"), [(http.client.InvalidURL("nonnumeric port: 'x'"), "not_configured"),
                                               (http.client.BadStatusLine("garbled"), "unreachable"),
                                               (http.client.LineTooLong("header line"), "unreachable")],
                         ids=["invalid_url", "bad_status_line", "line_too_long"])
def test_a_check_whose_http_client_fails_outside_os_errors_is_logged_not_raised(keys, caplog, error, reason):
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    with patch("jav.documents.azure_di._urlopen", FakeAzure(info=error)):
        found = _check()
    assert (found.ok, found.reason) == (False, reason) and type(error).__name__ in (found.detail or "")
    assert reason in caplog.text


def test_a_check_without_an_endpoint_and_key_is_logged_with_its_cause(caplog):
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    found = _check()
    assert (found.ok, found.reason) == (False, "not_configured")
    assert azure_di.ENDPOINT_ENV in (found.detail or "") and "not_configured" in caplog.text


def test_a_check_of_an_address_that_is_not_https_is_logged_with_its_cause(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="jav.documents.azure_di")
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT.replace("https://", "http://"))
    monkeypatch.setenv(azure_di.KEY_ENV, KEY)
    with patch("jav.documents.azure_di._urlopen") as urlopen:
        found = _check()
    assert (found.ok, found.reason) == (False, "not_https") and not urlopen.called
    assert "https" in (found.detail or "") and "not_https" in caplog.text


def test_a_check_that_passes_has_no_detail(keys):
    with patch("jav.documents.azure_di._urlopen", FakeAzure()):
        found = _check()
    assert found.ok and found.reason is None and found.detail is None


def test_the_check_reason_reaches_the_kept_outcome(scan):  # noqa: F811
    with patch("jav.documents.azure_di._urlopen", _answering(b"not json")):
        found = ocr.check_azure()
    assert not found["ok"] and found["reason"] == "bad_answer"
