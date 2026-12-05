"""316 (R7-uto-281): a mailbox download's temporary receiver holds its port for itself, and a refusal says where.

Plain-language summary: in the full test run, a download of the invented mailbox was once refused by the local email
receiver (401) without a cause anyone could show. A receiver on a free port now binds it for itself alone on Windows
(the standard server lets another local socket bind the same port and take its requests, the key with them); a fixed
port keeps the standard behaviour, so a restart is not held up. The receiver's refusal line names its port and whether
a key came at all (never the key), and the invented bridge's error names the port that answered and what it said.
Synthetic requests only; no model is asked.
"""

from __future__ import annotations

import socket
import threading
import urllib.error
import urllib.request

import pytest

from jav.domains.email import ingest_server, mailbox_examples

KEY = "k" * 24
EXCLUSIVE = hasattr(socket, "SO_EXCLUSIVEADDRUSE")


@pytest.fixture()
def receiver(tmp_path):
    httpd = ingest_server.make_server(0, inbox_root=tmp_path / "inbox", token=KEY)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _post(port: int, key: str | None, *, auth: str | None = None, origin: str | None = None) -> int:
    auth = auth or (f"Bearer {key}" if key else None)
    headers = {"Content-Type": "application/json", **({"Authorization": auth} if auth else {}),
               **({"Origin": origin} if origin else {})}
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/intake-batches", data=b'{"name": "x"}', method="POST",
                                     headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


@pytest.mark.skipif(not EXCLUSIVE, reason="exclusive port use is a Windows socket option")
def test_a_free_port_receiver_holds_its_port_for_itself(receiver) -> None:
    port = receiver.server_address[1]
    other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):  # the standard server's reuse would let this bind, and take the requests
            other.bind(("127.0.0.1", port))
    finally:
        other.close()
    assert _post(port, KEY) == 200  # and the receiver still takes its own requests
    # turning reuse off already refuses a socket of the same account; exclusive use refuses every other one as well
    assert receiver.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE) == 1


def test_only_a_free_port_receiver_is_exclusive(tmp_path) -> None:
    """A fixed port goes without exclusive use, so a restart is not held up by the closed connections before it; 317
    (S-port-kizarolagos): it does not share its port either (no address reuse on Windows)."""
    assert issubclass(ingest_server._OwnPortServer, ingest_server._UnsharedPortServer)
    assert ingest_server._UnsharedPortServer.allow_reuse_address is (not EXCLUSIVE)
    fixed = ingest_server.make_server(_free_port(), inbox_root=tmp_path / "inbox", token=KEY)
    try:
        assert type(fixed) is ingest_server._UnsharedPortServer
        if EXCLUSIVE:
            assert fixed.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE) == 0
            other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                with pytest.raises(OSError):  # the standard server would let this bind, and take the requests
                    other.bind(("127.0.0.1", fixed.server_address[1]))
            finally:
                other.close()
    finally:
        fixed.server_close()


@pytest.mark.skipif(not EXCLUSIVE, reason="the restart case is about Windows sockets")
def test_a_fixed_port_receiver_starts_again_at_once_after_a_request(tmp_path) -> None:
    """317: a closed connection of the receiver before does not hold up a restart on the same port."""
    port = _free_port()
    first = ingest_server.make_server(port, inbox_root=tmp_path / "inbox", token=KEY)
    threading.Thread(target=first.serve_forever, daemon=True).start()
    assert _post(port, KEY) == 200
    first.shutdown()
    first.server_close()
    again = ingest_server.make_server(port, inbox_root=tmp_path / "inbox", token=KEY)
    again.server_close()


@pytest.mark.parametrize(("auth", "said"), [(None, "no key sent"), ("Basic eDp5", "no key sent"),
                                           ("Bearer " + "x" * 24, "a key that is not this receiver's")])
def test_a_refusal_names_its_port_and_whether_a_key_came(receiver, capsys, auth, said) -> None:
    port = receiver.server_address[1]
    assert _post(port, None, auth=auth) == 401
    out = capsys.readouterr().out
    assert f"[refused] 401 on port {port}: {said}" in out
    assert KEY not in out and "x" * 24 not in out  # never a key


def test_the_invented_bridge_names_the_port_that_refused_and_its_answer(receiver) -> None:
    port = receiver.server_address[1]
    with pytest.raises(OSError, match=rf"the receiver at {port} answered 401 \(.*unauthorized.*\)") as refused:
        mailbox_examples._post(f"http://127.0.0.1:{port}/api/intake-batches", {"name": "x"}, "x" * 24)
    assert isinstance(refused.value.__cause__, urllib.error.HTTPError)  # an OSError, as a download expects of a bridge
    assert "\n" not in str(refused.value)  # one line


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_browser_refusal_is_not_logged_as_a_key_refusal(receiver, capsys) -> None:
    """316 review: only the 401 says which port refused and whether a key came; a browser's 403 does not."""
    assert _post(receiver.server_address[1], KEY, origin="http://evil.example") == 403
    assert "[refused]" not in capsys.readouterr().out


def test_the_invented_bridge_names_the_reason_when_the_reply_is_empty(monkeypatch) -> None:
    """317 (T-uto-316): a refusal without a body still says why (the status line's reason)."""
    import io

    class Refusing:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", None, io.BytesIO(b""))

    monkeypatch.setattr(mailbox_examples.urllib.request, "build_opener", lambda *handlers: Refusing())
    with pytest.raises(OSError, match=r"^the receiver at 8931 answered 401 \(Unauthorized\)$"):
        mailbox_examples._post("http://127.0.0.1:8931/api/intake-batches", {"name": "x"}, "x" * 24)
