"""281 (D1, backlog Q-kelt-helyi-nap): the offer's and the quote's date is the local calendar day of their approval.

Stored times stay in UTC; the day a document prints is the day the approval fell on beside the machine's own clock, so
an approval shortly before or after midnight no longer prints the UTC day. A stamp without an offset is read as UTC,
the form every stored time has. Each test fixes the zone; synthetic data, a stand-in for the case's kept records; no
paid call.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from jav.app import product_rules, rated_offer
from jav.core import clock
from jav.domains.quotes import quote_document

EAST = timezone(timedelta(hours=1))  # Budapest in winter
WEST = timezone(timedelta(hours=-5))
BEFORE_MIDNIGHT = "2026-10-21T23:30:00+00:00"
AFTER_MIDNIGHT = "2026-10-22T00:30:00+00:00"


def _zone(monkeypatch, tz: timezone) -> None:
    """The machine's local zone, as `local_day` reads it by default, fixed for one test."""
    real = clock.local_day

    def fixed(stamp: str | None = None, zone: timezone | None = None) -> str:
        return real(stamp, zone or tz)

    monkeypatch.setattr(clock, "local_day", fixed)


# --- the helper -------------------------------------------------------------------------------------------------------


def test_a_stamp_shortly_before_midnight_utc_is_the_next_day_east_of_utc():
    assert clock.local_day(BEFORE_MIDNIGHT, EAST) == "2026-10-22"
    assert clock.local_day(BEFORE_MIDNIGHT, timezone.utc) == "2026-10-21"


def test_a_stamp_shortly_after_midnight_utc_is_the_day_before_west_of_utc():
    assert clock.local_day(BEFORE_MIDNIGHT, WEST) == "2026-10-21"
    assert clock.local_day(AFTER_MIDNIGHT, WEST) == "2026-10-21"
    assert clock.local_day(AFTER_MIDNIGHT, EAST) == "2026-10-22"


def test_a_stamp_without_an_offset_is_read_as_utc_and_a_z_is_utc_too():
    assert clock.local_day("2026-10-21T23:30:00", EAST) == "2026-10-22"
    assert clock.local_day("2026-10-21T23:30:00Z", EAST) == "2026-10-22"
    assert clock.local_day("2026-10-21 23:30:00", WEST) == "2026-10-21"


def test_a_stamp_with_another_offset_is_its_moment_not_its_written_day():
    assert clock.local_day("2026-10-22T00:30:00+02:00", timezone.utc) == "2026-10-21"


def test_a_text_that_is_no_time_stamp_is_refused():
    with pytest.raises(ValueError):
        clock.local_day("yesterday", EAST)
    with pytest.raises(ValueError):
        clock.local_day("2026-13-40", WEST)  # date-shaped, but no date


def test_a_date_alone_stays_the_day_it_names_in_every_zone():
    # the slice's gate (tests and failures lenses): read as UTC midnight it moved to the day before west of UTC
    assert [clock.local_day("2026-10-22", zone) for zone in (EAST, WEST, timezone.utc)] == ["2026-10-22"] * 3


def test_no_stamp_is_the_current_moment_and_no_zone_is_the_machine_s(monkeypatch):
    monkeypatch.setattr(clock, "utc_now", lambda: datetime(2026, 10, 21, 23, 30, tzinfo=timezone.utc))
    assert clock.local_day(tz=EAST) == "2026-10-22" and clock.local_day(None, WEST) == "2026-10-21"
    machine = datetime.fromisoformat(BEFORE_MIDNIGHT).astimezone().date().isoformat()
    assert clock.local_day(BEFORE_MIDNIGHT) == machine
    assert "local_day" in clock.__all__


# --- the quote --------------------------------------------------------------------------------------------------------


def _quote() -> dict:
    return {"header": {"customer_name": "Példa Kft."}, "language": "hu", "currency": "HUF", "vat_percent": "27",
            "lines": [{"sku": "HW-MON-24", "name": "24 colos monitor", "quantity": "1", "unit": "db",
                       "list_price": "54900", "unit_price": "54900", "discount_percent": "0", "net": "54900"}],
            "totals": {"net": "54900", "vat": "14823", "gross": "69723"}}


def _quote_date(**kwargs) -> str:
    values = {v.key: v.value for v in quote_document.data(_quote(), package="Office", **kwargs).values}
    return values["quote_date"]


def test_the_quote_approved_shortly_before_midnight_utc_is_dated_the_local_day(monkeypatch):
    _zone(monkeypatch, EAST)
    assert _quote_date(version=2, approved_by="anna", approved_at=BEFORE_MIDNIGHT) == "2026-10-22"
    _zone(monkeypatch, WEST)
    assert _quote_date(version=2, approved_by="anna", approved_at=AFTER_MIDNIGHT) == "2026-10-21"


def test_the_quote_s_draft_is_dated_the_local_day_of_now(monkeypatch):
    monkeypatch.setattr(quote_document, "_now", lambda: BEFORE_MIDNIGHT)
    _zone(monkeypatch, EAST)
    assert _quote_date() == "2026-10-22"


# --- the rated offer --------------------------------------------------------------------------------------------------


@pytest.fixture()
def kept(monkeypatch):
    """A stand-in for the premium record, the evaluation and the checked input a case kept, and for the product."""
    premium = {"content": {"total": {"amount": "487000", "currency": "HUF"}, "subtotal": {"amount": "487000"},
                           "tariff_ref": "tariff", "total_steps": [], "modules": ["fire"],
                           "module_totals": {"fire": {"total": {"amount": "487000"}}}}}
    evaluation = {"content": {"product": "property", "verdict": None}}
    checked = SimpleNamespace(units=[SimpleNamespace(parent_id=None, facts={"company_name": "Minta Kft."})],
                              cover_start=date(2026, 11, 1))
    fire = SimpleNamespace(code="fire", name="Tűz")
    product = SimpleNamespace(product=SimpleNamespace(name="Vagyonbiztosítás", modules=[fire]), documents=[])
    monkeypatch.setattr(rated_offer, "_kept", lambda case_id, content: (premium, evaluation, checked))
    monkeypatch.setattr(product_rules, "product_at", lambda ref: product)
    monkeypatch.setattr(product_rules, "resolve", lambda kind, ref: {"content": {"factors": {}}})


def _offer_date(**kwargs) -> str:
    values = {v.key: v.value for v in rated_offer.data({}, case_id="c-281", package="Minta Kft.", **kwargs).values}
    return values["offer_date"]


def test_the_offer_approved_shortly_before_midnight_utc_is_dated_the_local_day(kept, monkeypatch):
    _zone(monkeypatch, EAST)
    assert _offer_date(version=2, approved_by="Minta Bela", approved_at=BEFORE_MIDNIGHT) == "2026-10-22"
    _zone(monkeypatch, WEST)
    assert _offer_date(version=2, approved_by="Minta Bela", approved_at=AFTER_MIDNIGHT) == "2026-10-21"


def test_the_offer_s_draft_is_dated_the_local_day_of_now(kept, monkeypatch):
    monkeypatch.setattr(rated_offer, "_now", lambda: BEFORE_MIDNIGHT)
    _zone(monkeypatch, EAST)
    assert _offer_date() == "2026-10-22"
