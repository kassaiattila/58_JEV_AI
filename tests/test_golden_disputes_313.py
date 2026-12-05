"""313 (the owner's decision of 2026-12-05): a disputed golden label.

Plain-language summary: the owner may dispute the label of a golden case (the type recognition's corpus/hu_scan_28,
labelled a Hungarian invoice although its text holds no Hungarian sign). The label is not changed; a measurement round
shows the case apart and counts it neither right nor wrong, says a dispute naming a case the set no longer holds, and
refuses a dispute that does not fit before anything is measured. Invented rows; no model is asked.
"""

from __future__ import annotations

import pytest

from jav.core import cfg
from jav.evals import evals_detect, goldens

HU_SCAN = "corpus/hu_scan_28"


def _row(case: str, expected: str, got: str | None) -> dict:
    return {"case_id": case, "expected": expected, "got": got}


def _with(monkeypatch, disputes: list[dict]) -> None:
    real = cfg.load
    fake = {"meta": {"name": "golden_disputes", "version": "9.9.9", "changelog": [{"version": "9.9.9"}]},
            "disputes": disputes}
    monkeypatch.setattr(cfg, "load", lambda name: fake if name == "golden_disputes" else real(name))


def test_the_owner_s_dispute_is_the_type_recognition_s_hu_scan_28() -> None:
    assert [(d["set"], d["case"], d["label"], d["decided"]) for d in cfg.load("golden_disputes")["disputes"]] == [
        ("types", HU_SCAN, "invoice_hu", "2026-12-05")]
    assert set(goldens.disputes("types")) == {HU_SCAN} and goldens.disputes("intents") == {}


def test_a_disputed_case_is_shown_apart_and_counted_neither_right_nor_wrong() -> None:
    rows = [_row("corpus/a", "invoice_hu", "invoice_hu"), _row("corpus/b", "receipt", "receipt"),
            _row(HU_SCAN, "invoice_hu", "invoice_foreign")]
    out = goldens._case_outcome(rows, "types")
    assert (out.cases, out.answered, out.right, out.scored, out.without_result) == (3, 3, 2, 2, 0)
    assert out.disputed == (f"{HU_SCAN} (labelled invoice_hu, got invoice_foreign)",) and out.stale_disputes == ()
    golden = goldens.get("types")
    assert goldens._result_text(golden, out) == (
        f"types: 3 cases, 2/2 cases as expected = 100.0%, 1 disputed label(s) not counted: {HU_SCAN} (labelled "
        "invoice_hu, got invoice_foreign)")


def test_a_disputed_case_without_a_result_is_still_without_one() -> None:
    out = goldens._case_outcome([_row("corpus/a", "invoice_hu", "invoice_hu"), _row(HU_SCAN, "invoice_hu", None)], "types")
    assert (out.answered, out.scored, out.without_result) == (1, 1, 1)
    assert out.disputed == (f"{HU_SCAN} (labelled invoice_hu, got no result)",)


def test_the_disputed_label_also_matching_counts_nowhere() -> None:
    """A disputed case the system now labels as the golden set does is still apart: the owner decided the label."""
    out = goldens._case_outcome([_row(HU_SCAN, "invoice_hu", "invoice_hu")], "types")
    assert (out.right, out.scored) == (0, 0) and out.disputed


def test_another_set_is_counted_as_before() -> None:
    rows = [_row(HU_SCAN, "invoice_hu", "invoice_foreign")]  # the same id in a set without a dispute
    out = goldens._case_outcome(rows, "intents")
    assert (out.right, out.scored, out.disputed) == (0, 1, ())


def test_a_dispute_naming_a_case_the_set_does_not_hold_is_said() -> None:
    out = goldens._case_outcome([_row("corpus/a", "invoice_hu", "invoice_hu")], "types")
    assert out.stale_disputes == (HU_SCAN,)
    assert goldens._result_text(goldens.get("types"), out).endswith(
        f", disputed but not in the set now (configs/golden_disputes.json): {HU_SCAN}")
    assert goldens._case_outcome([], "types").stale_disputes == ()  # no case found (no legacy project): nothing to say


@pytest.mark.parametrize(("dispute", "said"), [
    ({"set": "datapoints:foldgaz_szamla:S", "case": "x", "label": "y", "decided": "2026-12-05", "why": "z"},
     "the set datapoints:foldgaz_szamla:S takes no dispute"),
    ({"set": "types", "case": "x", "label": "y", "decided": "2026-12-05"}, "lacks why"),
])
def test_a_dispute_that_does_not_fit_refuses_the_round_by_name(monkeypatch, dispute, said) -> None:
    _with(monkeypatch, [dispute])
    with pytest.raises(goldens.DisputeInvalid, match=said):
        goldens.disputes("types")
    with pytest.raises(goldens.RoundRefused, match=said):
        goldens._check([goldens.get("reconcile:pairs")], goldens.Options())


def test_the_type_report_says_the_disputed_case_beside_it(capsys) -> None:
    rows = [{"status": "done", "case_id": HU_SCAN, "expected": "invoice_hu", "got": "invoice_foreign",
             "confidence": 0.77, "top3": []},
            {"status": "done", "case_id": "corpus/a", "expected": "receipt", "got": "invoice_hu", "confidence": 0.9,
             "top3": []}]
    evals_detect.print_detect_report(rows)
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith(f"  - {HU_SCAN}: expected invoice_hu") and line.endswith(
        "- a disputed label, not counted by `measure` (configs/golden_disputes.json)") for line in lines)
    assert any(line.startswith("  - corpus/a: expected receipt") and "disputed" not in line for line in lines)


def test_each_case_level_set_reads_its_own_disputes(monkeypatch) -> None:
    """The type recognition, the email intent and the quote intent each pass their own set's name."""
    from jav.evals import evals_email, evals_quotes

    _with(monkeypatch, [{"set": key, "case": f"case-{key}", "label": "x", "decided": "2026-12-05", "why": "invented"}
                        for key in goldens.DISPUTABLE])
    rows = {key: [_row(f"case-{key}", "x", "y"), _row("other", "x", "x")] for key in goldens.DISPUTABLE}
    monkeypatch.setattr(evals_detect, "detect_golden", lambda **_: rows["types"])
    monkeypatch.setattr(evals_email, "email_golden", lambda **_: rows["intents"])
    monkeypatch.setattr(evals_quotes, "quote_intents", lambda **_: rows["quotes:intents"])
    for key in goldens.DISPUTABLE:
        out = goldens.get(key).measure(goldens.Options())
        assert out.disputed == (f"case-{key} (labelled x, got y)",) and (out.right, out.scored) == (1, 1), key
