"""287 (T-futasazonosito-fajlnev-286): a run id never carries a document's or a message's name.

The type recognition built its run id from the document's file name, so a real document's name reached the command's
output and the call log (2026-12-01). A run id now carries a short tag of the name: the same name gives the same tag,
and the name itself never appears. The invented documents of the measurements keep their own readable ids.
"""

from __future__ import annotations

import re

from jav.core import digest
from jav.domains.email import flow_email
from jav.domains.email.emails import EmailMessage
from jav.flows import flow_detect

NAME = "Szamla_Kovacs_Janos_2026.pdf"  # an invented name of the kind a real document has


def test_a_name_tag_is_short_stable_and_says_nothing_of_the_name() -> None:
    tag = digest.name_tag(NAME)
    assert re.fullmatch(r"[0-9a-f]{12}", tag) and tag == digest.name_tag(NAME)
    assert tag == digest.text_sha256(NAME)[:12] and digest.name_tag("Other.pdf") != tag


def test_the_type_recognitions_run_id_carries_no_file_name() -> None:
    run_id = flow_detect.build_app(f"C:/inbox/{NAME}").state["run_id"]
    assert re.fullmatch(rf"detect-{digest.name_tag(NAME)}-[0-9a-f]{{8}}", run_id)
    assert "Kovacs" not in run_id and "Szamla" not in run_id
    assert flow_detect.build_app(f"C:/inbox/{NAME}", run_id="given-1").state["run_id"] == "given-1"  # a given id stays


def test_the_email_flows_run_id_carries_no_folder_name_or_message_id() -> None:
    run_id = flow_email.build_app(source_dir="C:/mail/Invoice from Kovacs").state["run_id"]
    assert re.fullmatch(rf"email-{digest.name_tag('C:/mail/Invoice from Kovacs')}-[0-9a-f]{{8}}", run_id)
    message = EmailMessage(message_id="<invoice.kovacs@invented.example>", subject="Invoice", sender="a@invented.example",
                           body="invented")
    run_id = flow_email.build_app(message=message).state["run_id"]
    assert run_id.startswith(f"email-{digest.name_tag('<invoice.kovacs@invented.example>')}-")
    assert "kovacs" not in run_id and "invented" not in run_id
