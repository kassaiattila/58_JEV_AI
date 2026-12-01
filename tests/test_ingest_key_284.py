"""284 (W6): the temporary email receiver's one-off key never begins with a dash, so a download is never refused.

A mailbox download starts its own receiver with a one-off key and hands the key to the bridge on its command line
(`-ApiToken <key>`). The key was drawn from the URL-safe alphabet, whose dash began about one key in 64; a command
line takes such a word for a switch (the Outlook script's PowerShell, and the invented bridge that stands in for it),
so the bridge sent no key and the receiver refused the download as unauthorised. The test of an invented download
failed so now and then, under load or not. The key is now hexadecimal. Invented data; no AI call.
"""

from __future__ import annotations

import re

from jav.domains.email import ingest_server, mailbox, mailbox_bridge, mailbox_examples
from tests.test_mailbox_examples_231 import _request, env  # noqa: F401 - a fixture


def test_a_one_off_key_is_hexadecimal_and_the_bridge_reads_it_as_its_value() -> None:
    for _ in range(500):
        key = ingest_server.new_key()
        assert re.fullmatch(r"[0-9a-f]{48}", key)
        argv = mailbox_bridge._argv(_request(), "fetch", OrchUrl="http://127.0.0.1:1/ingest/email", ApiToken=key)
        assert mailbox_examples._args(argv)["ApiToken"] == key


def test_a_key_with_a_leading_dash_was_read_as_a_switch() -> None:
    """Why the alphabet matters: the bridge reads a word after `-ApiToken` that begins with a dash as the next switch."""
    argv = mailbox_bridge._argv(_request(), "fetch", OrchUrl="http://127.0.0.1:1/ingest/email", ApiToken="-dashed")
    assert mailbox_examples._args(argv)["ApiToken"] is True


def test_a_configured_key_beginning_with_a_dash_is_refused_at_start_up(monkeypatch) -> None:
    """A person's key (the environment's or `--token`) goes to the bridge's command line too; it is never printed."""
    import pytest

    monkeypatch.setenv(ingest_server.TOKEN_ENV, "-configured-by-hand")
    with pytest.raises(ingest_server.IngestKeyError, match="begins with a dash") as refused:
        ingest_server.make_server(0)
    assert "configured-by-hand" not in str(refused.value)
    monkeypatch.delenv(ingest_server.TOKEN_ENV)
    with pytest.raises(ingest_server.IngestKeyError):
        ingest_server.make_server(0, token="-given")
    server = ingest_server.make_server(0, token="given-without-a-dash")
    server.server_close()


def test_the_receiver_command_refuses_such_a_key_with_a_message(monkeypatch, capsys) -> None:
    from jav.cli import main

    monkeypatch.setenv(ingest_server.TOKEN_ENV, "-configured-by-hand")
    assert main(["email-ingest-server", "--port", "0"]) == 2
    out = capsys.readouterr().out
    assert "refused: the receiver's key begins with a dash" in out and "configured-by-hand" not in out
    assert "Traceback" not in out


def test_a_download_goes_through_whatever_the_url_safe_alphabet_would_draw(env, monkeypatch) -> None:  # noqa: F811
    """The download no longer draws its key from the URL-safe alphabet: one that began with a dash is not used."""
    monkeypatch.setattr("secrets.token_urlsafe", lambda n=None: "-" + "d" * 31)
    result = mailbox.fetch(_request(), actor="Minta Anna", inbox_root=env["inbox"])
    assert (result["stored"], result["exit_code"]) == (4, 0)
    monkeypatch.delenv(ingest_server.TOKEN_ENV, raising=False)
    server = ingest_server.make_server(0)  # the receiver started without a key of its own gets a hexadecimal one too
    try:
        assert re.fullmatch(r"[0-9a-f]{48}", server.RequestHandlerClass.token)
    finally:
        server.server_close()
