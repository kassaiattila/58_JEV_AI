"""289 (S3): the overall budget's addresses of the local service: read it, set it (a stale page refused), correct what
is spent; a person's name is needed for a change, and a refusal comes in the interface's language. Invented amounts."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from jav.core import overall_budget
from jav.service import api
from tests.test_api import HUMAN

URL = "/api/settings/overall-budget"


@pytest.fixture()
def client(tmp_path) -> TestClient:
    return TestClient(api.create_app(store_path=tmp_path / "w.sqlite"), base_url="http://127.0.0.1")


def _row(c: TestClient, budget: str) -> dict:
    return next(r for r in c.get(URL).json()["budgets"] if r["budget"] == budget)


def test_it_is_read_set_and_corrected(client) -> None:
    assert _row(client, "openai")["total_usd"] is None and _row(client, "openai")["left_usd"] is None
    assert _row(client, "openai")["reserved_for_runs_usd"] == "0"  # 298: what the open runs hold, as text
    assert client.put(f"{URL}/openai", json={"usd": "20", "note": "an invented amount"}).status_code == 422  # nobody
    saved = client.put(f"{URL}/openai", headers=HUMAN, json={"usd": "20", "note": "an invented amount",
                                                              "expected_version": 0})
    assert saved.status_code == 200, saved.text
    row = saved.json()["budget"]
    assert (row["total_usd"], row["version"], row["left_usd"]) == ("20", 1, "20")
    assert row["history"][0]["by"] == HUMAN["X-Actor"] and row["history"][0]["note"] == "an invented amount"
    fixed = client.post(f"{URL}/openai/corrections", headers=HUMAN, json={"usd": "0,25", "note": "a deleted copy"})
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["budget"]["left_usd"] == "19.75" and fixed.json()["budget"]["corrections"][0]["usd"] == "0.25"
    assert overall_budget.left("openai") == Decimal("19.75")  # the work store's account


def test_a_page_read_before_another_change_cannot_overwrite_it(client) -> None:
    assert client.put(f"{URL}/jev", headers=HUMAN, json={"usd": "20", "note": "first", "expected_version": 0}).status_code == 200
    stale = client.put(f"{URL}/jev", headers=HUMAN, json={"usd": "30", "note": "late", "expected_version": 0})
    assert stale.status_code == 409 and stale.json()["template"] == "the overall budget changed meanwhile; reload it"
    assert _row(client, "jev")["total_usd"] == "20"
    assert client.put(f"{URL}/jev", headers=HUMAN, json={"usd": "30", "note": "raised", "expected_version": 1}).status_code == 200


@pytest.mark.parametrize(("path", "body", "status", "template"), [
    ("openai", {"usd": "-1", "note": "x"}, 422, "an overall budget cannot be negative: {{value}}"),
    ("openai", {"usd": "nine", "note": "x"}, 422, "not an amount: {{value}}"),
    ("openai", {"usd": "1.000", "note": "x"}, 422, "{{value}} can be read two ways: write the amount without a thousands separator (1000) or with two decimals (1.00)"),
    ("openai", {"usd": "1", "note": "   "}, 422, "say why it changes"),
    ("openai/corrections", {"usd": "0", "note": "x"}, 422, "a correction of 0 changes nothing"),
    ("gemini", {"usd": "1", "note": "x"}, 404, None),
    ("Open AI", {"usd": "1", "note": "x"}, 422, None),
])
def test_a_wrong_change_is_refused_and_named(client, path, body, status, template) -> None:
    send = client.post if path.endswith("corrections") else client.put
    r = send(f"{URL}/{path}", headers=HUMAN, json=body)
    assert r.status_code == status, r.text
    if template:
        assert r.json()["template"] == template
