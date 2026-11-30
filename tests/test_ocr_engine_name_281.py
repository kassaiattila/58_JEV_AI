"""O1 (281, the gate calibration): a mistyped OCR engine name is its own named error, not "no local engine".

Until O1 `engine` raised `NoOcrEngine` for any name it did not know, and the escalation read that as a machine without
the native tesseract: it handed every scan to the paid Azure service (within the run's Azure budget), even with
tesseract installed. Now an unknown name is `UnknownOcrEngine`, whose message names the allowed values, and only a
truly missing local engine (`auto` or `native` with no native executable) hands a scan over. No real OCR runs and
nothing reaches the network: the Azure service is a fake (`tests/azure_fake.py`), the local engine is never started.
"""

from __future__ import annotations

import copy
import dataclasses
from decimal import Decimal
from unittest.mock import patch

import pytest

from jav.core import calls, store
from jav.documents import azure_di, ocr, pdf_input
from tests.azure_fake import ENDPOINT, FakeAzure
from tests.pdfgen import INVOICE_LINES, write_text_pdf

ALLOWED = ("auto", "native", "azure_di")
SOURCES = ("parameter", "environment", "config")
TYPO = "nativ"


@pytest.fixture(autouse=True)
def fresh_engine(monkeypatch):
    """`engine` is cached (`lru_cache`): every case starts and ends with an empty cache and no forced engine."""
    monkeypatch.delenv(ocr.ENGINE_ENV, raising=False)
    ocr.engine.cache_clear()
    yield
    ocr.engine.cache_clear()


def _name_from(source: str, name: str, monkeypatch) -> str | None:
    """Puts `name` where `engine` reads it from (the parameter, the environment or `configs/ocr.json` `engine`) and
    returns the parameter to pass."""
    if source == "parameter":
        return name
    if source == "environment":
        monkeypatch.setenv(ocr.ENGINE_ENV, name)
        return None
    conf = copy.deepcopy(ocr._CFG)
    conf["engine"] = name
    monkeypatch.setattr(ocr, "_CFG", conf)
    return None


# --- the engine's name ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("native", ["tesseract.exe", None], ids=["tesseract installed", "no tesseract"])
@pytest.mark.parametrize("source", SOURCES)
def test_an_unknown_engine_name_is_its_own_error_from_every_source(monkeypatch, source, native):
    monkeypatch.setattr(ocr, "native_exe", lambda: native)
    with pytest.raises(ocr.UnknownOcrEngine) as err:
        ocr.engine(_name_from(source, TYPO, monkeypatch))
    assert not isinstance(err.value, ocr.NoOcrEngine)  # so the escalation never reads it as a missing local engine
    # still a recognition that could not run: the flow raises a to-do naming it and the status view shows it
    assert isinstance(err.value, ocr.OcrUnavailableError)
    message = str(err.value)
    assert repr(TYPO) in message and all(allowed in message for allowed in ALLOWED)


@pytest.mark.parametrize("name", ["auto", "native"])
@pytest.mark.parametrize("source", SOURCES)
def test_a_missing_local_engine_is_still_no_ocr_engine(monkeypatch, source, name):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    with pytest.raises(ocr.NoOcrEngine) as err:
        ocr.engine(_name_from(source, name, monkeypatch))
    assert not isinstance(err.value, ocr.UnknownOcrEngine)


@pytest.mark.parametrize("source", SOURCES)
def test_the_allowed_names_still_choose_their_engine(monkeypatch, source):
    monkeypatch.setattr(ocr, "native_exe", lambda: "tesseract.exe")
    for name, chosen in (("auto", "native"), ("native", "native"), ("azure_di", "azure_di")):
        ocr.engine.cache_clear()
        assert ocr.engine(_name_from(source, name, monkeypatch)) == chosen


def test_the_docker_engine_is_an_unknown_name_with_its_own_message(monkeypatch):
    monkeypatch.setattr(ocr, "native_exe", lambda: "tesseract.exe")
    with pytest.raises(ocr.UnknownOcrEngine, match="removed in 279") as err:
        ocr.engine("docker")
    assert not isinstance(err.value, ocr.NoOcrEngine)  # the retired name is never read as a missing local engine
    assert "allowed values" not in str(err.value)


# --- the status view and the start-up check ---------------------------------------------------------------------------


def test_the_status_and_the_start_up_check_name_a_mistyped_engine_as_a_typo(monkeypatch):
    from jav.devtools import preflight

    monkeypatch.setattr(ocr, "native_exe", lambda: "tesseract.exe")
    _name_from("config", TYPO, monkeypatch)
    state = ocr.status()
    assert state["engine"] is None and state["error_kind"] == "UnknownOcrEngine"
    assert all(allowed in state["error"] for allowed in ALLOWED)
    ok, msg = preflight.ocr_status()
    assert ok and "correct the engine name" in msg and "install Tesseract" not in msg  # a notice, as before


def test_the_start_up_check_still_asks_for_tesseract_when_it_is_missing(monkeypatch):
    from jav.devtools import preflight

    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    state = ocr.status()
    assert state["engine"] is None and state["error_kind"] == "NoOcrEngine"
    ok, msg = preflight.ocr_status()
    assert ok and "install Tesseract 5" in msg and "correct the engine name" not in msg


def test_a_document_read_without_its_ocr_logs_why(tmp_path, monkeypatch, caplog):
    from jav.documents import pdf as pdf_module

    source = tmp_path / "scan.pdf"
    write_text_pdf(source, INVOICE_LINES)
    textless = dataclasses.replace(pdf_module.read_pdf(source), has_text_layer=False)  # read as a scan
    monkeypatch.setattr(pdf_module, "read_pdf", lambda _path: textless)

    def refused(*_args, **_kwargs):
        raise ocr.UnknownOcrEngine("unknown OCR engine 'nativ'")

    monkeypatch.setattr(ocr, "ocr_pdf", refused)
    with caplog.at_level("WARNING", logger="jav.documents.pdf"):
        found = pdf_module.read_document(source)
    # the document goes on without its recognised text, as before; 284 (W4): naming the cause
    assert found == dataclasses.replace(textless, page_recognition_failed="UnknownOcrEngine")
    assert any(r.getMessage() == "OCR of scan.pdf unavailable: UnknownOcrEngine: unknown OCR engine 'nativ'"
               for r in caplog.records if r.name == "jav.documents.pdf")


# --- the escalation, with the real `ocr_pdf` --------------------------------------------------------------------------


@pytest.fixture
def scan(tmp_path, monkeypatch):
    """A scan, escalation on, this installation's Azure endpoint and key (fake), a fresh store and the real `ocr_pdf`.
    The local engine is never started: a native run fails the case."""
    source = tmp_path / "scan.pdf"
    write_text_pdf(source, INVOICE_LINES)
    monkeypatch.setenv(azure_di.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(azure_di.KEY_ENV, "test-key-not-real")
    monkeypatch.delenv("JAV_PROVIDERS_OFF", raising=False)
    monkeypatch.setattr(ocr, "ESCALATION", {"enabled": True, "engine": "azure_di"})
    monkeypatch.setattr(ocr, "CACHE_DIR", tmp_path / "ocr-cache")
    monkeypatch.setattr(ocr, "page_sizes", lambda path: [(612.0, 792.0)])

    def no_local_run(*args, **kwargs):
        raise AssertionError("the local OCR engine was started")

    monkeypatch.setattr(ocr, "render_pages", no_local_run)
    monkeypatch.setattr(ocr, "_run_tesseract", no_local_run)
    with store.use_store(tmp_path / "w.sqlite"), patch.object(azure_di.time, "sleep"):
        yield source


def _escalate(source, *, budget: str | None = "0.02", scope: str = "run-o1"):
    """The flow's OCR step in a worker run with (or without) an Azure budget; the exception it raised, if any."""
    if budget is not None:
        calls.set_budget(scope, "azure_di", Decimal(budget))
    with calls.use_run(budget_scope=scope):
        try:
            return ocr.ocr_with_escalation(source, use_cache=False)
        except ocr.OcrUnavailableError as exc:
            return exc


def _azure_invocations() -> list[str]:
    with store.connect() as c:
        return [r[0] for r in c.execute("SELECT status FROM invocations WHERE provider='azure_di'")]


def test_with_no_local_engine_the_real_ocr_pdf_hands_the_scan_to_azure(scan, monkeypatch):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        outcome = _escalate(scan)
    assert isinstance(outcome, tuple), outcome
    pdf, escalated = outcome
    assert escalated and pdf.ocr["engine"] == "azure_di" and pdf.ocr["escalated_from"] is None
    assert len(fake.post_requests) == 1 and _azure_invocations() == ["succeeded"]


def test_with_no_local_engine_and_no_azure_budget_the_missing_engine_stands(scan, monkeypatch):
    monkeypatch.setattr(ocr, "native_exe", lambda: None)
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        outcome = _escalate(scan, budget=None)
        found = pdf_input.recognise(str(scan), None, "doc-o1", None)
    assert isinstance(outcome, ocr.NoOcrEngine)
    assert found.pdf is None and found.unavailable == "ocr:unavailable:NoOcrEngine"
    assert not fake.requests and _azure_invocations() == []


@pytest.mark.parametrize("name", [TYPO, "docker"])
@pytest.mark.parametrize("native", ["tesseract.exe", None], ids=["tesseract installed", "no tesseract"])
@pytest.mark.parametrize("source", ["environment", "config"])
def test_an_unknown_engine_name_never_reaches_azure(scan, monkeypatch, source, native, name):
    monkeypatch.setattr(ocr, "native_exe", lambda: native)
    _name_from(source, name, monkeypatch)
    fake = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", fake):
        outcome = _escalate(scan)
        # the flow's own step, in a run with an Azure budget too: outside a run Azure is refused anyway
        calls.set_budget("run-o1-flow", "azure_di", Decimal("0.02"))
        with calls.use_run(budget_scope="run-o1-flow"):
            found = pdf_input.recognise(str(scan), None, "doc-o1", None)
    assert not fake.requests, "a mistyped engine name sent the scan to the paid Azure service"
    assert _azure_invocations() == []
    assert isinstance(outcome, ocr.UnknownOcrEngine), outcome
    assert found.pdf is None and found.unavailable == "ocr:unavailable:UnknownOcrEngine"
