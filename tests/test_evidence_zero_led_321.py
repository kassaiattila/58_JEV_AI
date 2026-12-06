"""321 (the line evidence's leading zero): the source verification's own line search takes no account number's or IBAN's
zero-led group ("00000000", "0000", "0123") as a printed amount, as the source finder does since 319: a 0 amount
found only there is not on the document, so its "not on the document" to-do is raised. Invented lines, no call."""

from jav.ai import grounding
from jav.ai.jev_verify import find_evidence
from jav.documents.layout import LineLayout


def _lines(texts: list[str]) -> list[LineLayout]:
    return [LineLayout(no=i + 1, page=1, text=t) for i, t in enumerate(texts)]


ACCOUNT = ["Bankszamlaszam: 11773016-01234567-00000000", "IBAN: HU42 1177 3016 0000 0000 0123"]


def test_an_account_number_s_zero_group_is_no_evidence_for_a_zero_amount() -> None:
    assert find_evidence("discount", "0", _lines([*ACCOUNT, "Fizetendo: 12 700 Ft"]), kind="money") == []
    assert find_evidence("discount", "123", _lines(ACCOUNT), kind="money") == []  # "0123" is no amount either


def test_a_printed_zero_and_other_amounts_are_still_found() -> None:
    lines = _lines([*ACCOUNT, "Kedvezmeny: 0 Ft", "Fizetendo: 12 700 Ft", "Kerekites: 0,05 Ft"])
    assert find_evidence("discount", "0", lines, kind="money") == ["L03: Kedvezmeny: 0 Ft"]
    assert find_evidence("gross_total", "12700", lines, kind="money") == ["L04: Fizetendo: 12 700 Ft"]
    assert find_evidence("rounding", "0.05", lines, kind="money") == ["L05: Kerekites: 0,05 Ft"]


def test_a_quantity_keeps_its_own_reading() -> None:
    lines = _lines(["Fogyasztas: 0,5 m3", "Meroora: 000123"])
    assert find_evidence("quantity", "0.5", lines, kind="number") == ["L01: Fogyasztas: 0,5 m3"]
    assert find_evidence("meter", "123", lines, kind="number") == ["L02: Meroora: 000123"]  # the rule is money's only


def test_the_rule_is_the_source_finder_s() -> None:
    assert grounding.zero_led("00000000") and grounding.zero_led("0123") and grounding.zero_led("sz. 0000")
    assert not grounding.zero_led("0") and not grounding.zero_led("0,00") and not grounding.zero_led(",05")


def test_the_digit_exact_search_takes_no_zero_led_group_either() -> None:
    lines = _lines(["Ugyfelkod: 000", "Fizetendo: 12 700 Ft"])
    assert find_evidence("discount", "0.00", lines, kind="money") == []
    assert find_evidence("discount", "0.00", _lines(["Kedvezmeny: 0,00 Ft"]), kind="money") == ["L01: Kedvezmeny: 0,00 Ft"]
