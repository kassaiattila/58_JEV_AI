"""281: a redirect from the Azure resource is refused, never followed. urllib's default opener copies a request's
headers onto the redirected one, so the key would reach the host named in `Location`, even over plain http, and the
answer would come from a host the endpoint check never saw. These tests run the module's real opener against two
local servers: the resource, which redirects, and the host it redirects to, which records whatever reaches it."""

from __future__ import annotations

import ast
import http.server
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from jav.documents import azure_di
from tests.azure_fake import FakeAzure, http_error
from tests.test_azure_standalone_279 import _escalate, _invocations, scan  # noqa: F401 (`scan` is the fixture)

KEY = "test-key-not-real"
KEY_HEADER = "ocp-apim-subscription-key"


class _Server(http.server.ThreadingHTTPServer):
    """A local server that answers with `answer` and keeps what reached it in `seen`."""

    def __init__(self, answer: tuple[int, dict[str, str]]) -> None:
        super().__init__(("127.0.0.1", 0), _Recorder)
        self.answer = answer
        self.seen: list[tuple[str, str, dict[str, str]]] = []


class _Recorder(http.server.BaseHTTPRequestHandler):
    """Answers every request with the server's `answer` (a status and headers) and records the method, the path and
    the headers (names in lower case) of what came in."""

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        server = cast(_Server, self.server)
        server.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))
        status, headers = server.answer
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST = _answer

    def log_message(self, format, *args) -> None:  # the base class's signature; keeps the test output quiet
        return


@contextmanager
def _server(status: int, headers: dict[str, str] | None = None) -> Iterator[_Server]:
    server = _Server((status, headers or {}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _url(server: _Server, path: str) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}{path}"


REDIRECTS = (301, 302, 303, 307, 308)


@pytest.fixture(autouse=True)
def _direct(monkeypatch) -> None:
    """The local servers are reached directly even where this machine names an http proxy (281: these tests used to
    skip there). urllib reads the proxies when an opener is built, and the Azure client builds one for each request."""
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})


@contextmanager
def _redirecting(status: int = 302) -> Iterator[tuple[_Server, _Server]]:
    """The resource redirects every request to a second host on plain http."""
    with _server(200) as elsewhere, _server(status, {"Location": _url(elsewhere, "/elsewhere")}) as resource:
        yield resource, elsewhere


@pytest.mark.parametrize("status", REDIRECTS)
def test_a_redirect_is_an_http_error_and_the_key_reaches_no_other_host(status):
    with _redirecting(status) as (resource, elsewhere):
        with pytest.raises(urllib.error.HTTPError) as raised:
            azure_di._urlopen(azure_di._request(_url(resource, "/documentintelligence/info"), KEY), timeout=5)
        raised.value.close()
    assert raised.value.code == status
    assert [(method, headers.get(KEY_HEADER)) for method, _, headers in resource.seen] == [("GET", KEY)]
    assert elsewhere.seen == []  # urllib's default opener sends the GET, with the key, to this host


@pytest.mark.parametrize("status", REDIRECTS)
def test_a_start_redirected_elsewhere_is_answered_once_and_nothing_follows_it(status):
    """A redirect of the start is a refusal naming its status, except 303 ("see other": the action was carried out),
    which may have been billed and is an unknown outcome."""
    expected = azure_di.AzureOutcomeUnknown if status == 303 else azure_di.AzureDiRefused
    with _redirecting(status) as (resource, elsewhere):
        with pytest.raises(expected, match=rf"HTTP {status}") as raised:
            azure_di._start(_url(resource, "/analyze"), b"%PDF-1.4 test", KEY, azure_di.Limits(timeout_s=10),
                            time.monotonic() + 10)
        if raised.value.__cause__ is not None:
            raised.value.__cause__.close()
    if status != 303:  # 281: the message says it was a redirect and how to set the endpoint
        assert "redirected the analysis" in str(raised.value) and "final address" in str(raised.value)
    assert [method for method, _, _ in resource.seen] == ["POST"]  # a redirect is no load refusal: not repeated
    assert elsewhere.seen == []  # urllib's default opener turns the POST into a GET there, with the key


def test_the_local_servers_are_reached_even_where_a_proxy_is_named(monkeypatch):
    """281: the fixture above, not the machine, decides: a proxy named in the environment is not used."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)  # the machine's own list of addresses that bypass a proxy
    monkeypatch.delenv("no_proxy", raising=False)
    with _redirecting(302) as (resource, _elsewhere):
        with pytest.raises(urllib.error.HTTPError) as raised:
            azure_di._urlopen(azure_di._request(_url(resource, "/documentintelligence/info"), KEY), timeout=5)
        raised.value.close()
    assert raised.value.code == 302 and len(resource.seen) == 1


def test_a_redirect_to_an_address_urllib_cannot_parse_is_still_the_answer_it_is():
    """The answer came: it is a refusal naming the status, not "the request could not be built; nothing was sent"
    (urllib would raise ValueError while reading such a `Location`, had a handler read it)."""
    with _server(302, {"Location": "http://[x/"}) as resource:
        with pytest.raises(azure_di.AzureDiRefused, match=r"HTTP 302") as raised:
            azure_di._start(_url(resource, "/analyze"), b"%PDF-1.4 test", KEY, azure_di.Limits(timeout_s=10),
                            time.monotonic() + 10)
        raised.value.__cause__.close()
    assert [method for method, _, _ in resource.seen] == ["POST"]


def test_a_start_answered_with_see_other_is_uncertain_and_never_sent_again(scan):  # noqa: F811
    fake = FakeAzure(post=[http_error(303, {"Location": "http://elsewhere.example/result"})])
    with patch("jav.documents.azure_di._urlopen", fake):
        _pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [status for status, *_ in _invocations()] == ["uncertain"]
    again = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", again):
        _pdf, escalated = _escalate(scan)
    assert not escalated and not again.requests


def test_a_redirected_read_of_the_result_is_an_unknown_outcome_never_sent_again(scan):  # noqa: F811
    """After the start was accepted, a redirect while the result is read is no refusal: Azure may bill the analysis,
    so the call stays uncertain (reserved, not settled at 0) and the same document is not sent again by itself."""
    fake = FakeAzure([http_error(302, {"Location": "http://elsewhere.example/result"})])
    with patch("jav.documents.azure_di._urlopen", fake):
        _pdf, escalated = _escalate(scan)
    assert not escalated and len(fake.post_requests) == 1
    assert [status for status, *_ in _invocations()] == ["uncertain"]
    again = FakeAzure()
    with patch("jav.documents.azure_di._urlopen", again):
        _pdf, escalated = _escalate(scan)
    assert not escalated and not again.requests


def test_the_module_opens_every_request_through_the_refusing_opener():
    tree = ast.parse(Path(azure_di.__file__).read_text(encoding="utf-8"))
    direct = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "urlopen"]
    assert direct == [], f"urllib's own urlopen follows redirects; use _urlopen (lines {direct})"
