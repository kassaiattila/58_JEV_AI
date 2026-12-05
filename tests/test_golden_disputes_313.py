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


def test_the_fields_and_the_sets_a_dispute_takes() -> None:
    """Review round 2: written out, so a shortened list is noticed (the tests below are built from them)."""
    assert goldens.DISPUTE_FIELDS == ("set", "case", "label", "decided", "why")
    assert goldens.DISPUTABLE == ("types", "intents", "quotes:intents")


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
    assert out.stale_disputes == (f"{HU_SCAN} (not in the set now)",)
    assert goldens._result_text(goldens.get("types"), out).endswith(
        f", a dispute that no longer holds (configs/golden_disputes.json): {HU_SCAN} (not in the set now)")
    assert goldens._case_outcome([], "types").stale_disputes == ()  # no case found (no legacy project): nothing to say


def test_a_case_labelled_otherwise_now_counts_again_and_its_dispute_is_said() -> None:
    """Review round 1: a dispute holds only while the case keeps the label it disputes."""
    out = goldens._case_outcome([_row(HU_SCAN, "receipt", "invoice_foreign"), _row("corpus/a", "receipt", "receipt")],
                                "types")
    assert (out.right, out.scored, out.disputed) == (1, 2, ())
    assert out.stale_disputes == (f"{HU_SCAN} (labelled receipt now, the dispute names invoice_hu; counted)",)


GOOD = {"set": "types", "case": "x", "label": "y", "decided": "2026-12-05", "why": "z"}


@pytest.mark.parametrize(("disputes", "said"), [
    ([{**GOOD, "set": "datapoints:foldgaz_szamla:S"}], "the set datapoints:foldgaz_szamla:S takes no dispute"),
    *[([{k: v for k, v in GOOD.items() if k != field}], f"lacks {field} ") for field in goldens.DISPUTE_FIELDS],
    ([{**GOOD, "label": " "}], "lacks label "),  # an empty text is missing too
    ([{**GOOD, "case": ["x"]}], "lacks case "),  # every field is a text
    (["types x"], "is not an object"),
    ([GOOD, {**GOOD, "label": "w"}], "the case x of the set types is disputed twice"),
    # an entry of another set is checked too, whichever set is asked
    ([{**GOOD, "set": "intents", "why": ""}], "lacks why "),
])
def test_a_dispute_that_does_not_fit_refuses_the_round_by_name(monkeypatch, disputes, said) -> None:
    _with(monkeypatch, disputes)
    with pytest.raises(goldens.DisputeInvalid, match=said):
        goldens.disputes("types")
    with pytest.raises(goldens.RoundRefused, match=said):
        goldens._check([goldens.get("reconcile:pairs")], goldens.Options())


def test_a_file_without_a_list_of_disputes_is_refused(monkeypatch) -> None:
    real = cfg.load
    for data in ({"meta": {"name": "golden_disputes"}}, {"disputes": {"types": "x"}}, ["x"]):
        monkeypatch.setattr(cfg, "load", lambda name, d=data: d if name == "golden_disputes" else real(name))
        with pytest.raises(goldens.DisputeInvalid, match="holds no list of disputes"):
            goldens.disputes("types")


def test_detect_golden_refuses_a_list_that_does_not_fit_before_measuring(monkeypatch, capsys) -> None:
    """Review round 1: the standalone type measurement checks the disputes before it runs (and pays), not after."""
    import argparse

    from jav.cli import measure_cli

    _with(monkeypatch, [{**GOOD, "why": ""}])
    ran: list[bool] = []
    monkeypatch.setattr(evals_detect, "detect_golden", lambda **_: ran.append(True) or [])
    args = argparse.Namespace(cases=None, store=None, no_cache=False, engine=None, keys_only=False, budget_usd="0.10")
    assert measure_cli.cmd_detect_golden(args) == 2 and ran == []
    assert "detect-golden refused: a dispute in configs/golden_disputes.json lacks why" in capsys.readouterr().err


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
    evals_detect.print_detect_report(rows, "cases")  # a local case list is not the golden set: nothing is marked
    assert not any("disputed" in line for line in capsys.readouterr().out.splitlines())


def test_the_type_report_says_a_dispute_that_no_longer_holds_as_measure_counts_it(capsys) -> None:
    """Review round 2: a case labelled otherwise now is counted by `measure`, and the report says so."""
    evals_detect.print_detect_report([{"status": "done", "case_id": HU_SCAN, "expected": "receipt",
                                       "got": "invoice_foreign", "confidence": 0.77, "top3": []}])
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith(f"  - {HU_SCAN}:"))
    assert line.endswith(" - its dispute names invoice_hu, a label it no longer has: counted by `measure`")
    assert "not counted" not in line


def test_the_estimates_refuse_a_list_that_does_not_fit_before_running(monkeypatch, tmp_path) -> None:
    """Review round 2: the free estimates check the disputes first too, instead of failing after their runs."""
    from jav.evals import jev_estimate, measure_estimate

    _with(monkeypatch, [{**GOOD, "why": ""}])
    with pytest.raises(measure_estimate.EstimateRefused, match="lacks why"):
        measure_estimate.estimate_round([goldens.get("types")], store_path=tmp_path / "none.sqlite", out=tmp_path / "e")
    assert not (tmp_path / "e").exists()  # nothing was run or written
    with pytest.raises(goldens.DisputeInvalid, match="lacks why"):
        jev_estimate.estimate(["detect-golden"], tmp_path / "j")
    assert not (tmp_path / "j").exists()


def test_the_state_snapshot_says_a_disputed_label_beside_the_score(monkeypatch) -> None:
    """Review round 1: the generated state snapshot never shows a score with a left-out case unexplained."""
    from jav.devtools import admin

    result = {"cases": 3, "answered": 3, "right": 2, "scored": 2, "unit": "cases", "receipt": "r_measure.jsonl",
              "commit": "abc", "clean": True, "engine": "jev",
              "disputed": [f"{HU_SCAN} (labelled invoice_hu, got invoice_foreign)"]}
    monkeypatch.setattr(goldens, "latest_results", lambda *_a, **_k: {"types": result, "intents": {**result, "disputed": []}})
    lines = admin.golden_set_lines()
    types = next(line for line in lines if line.startswith("| types |"))
    intents = next(line for line in lines if line.startswith("| intents |"))
    assert "2/2 = 100.0% cases, 1 disputed label(s) not counted |" in types
    assert "disputed" not in intents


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


def test_the_same_case_may_be_disputed_in_two_sets(monkeypatch) -> None:
    """315 (the 313 review's minor 1): the duplicate check looks at the (set, case) pair, not at the case alone."""
    _with(monkeypatch, [GOOD, {**GOOD, "set": "intents", "label": "w"}])
    assert goldens.disputes("types")["x"]["label"] == "y"
    assert goldens.disputes("intents")["x"]["label"] == "w"


def test_the_narrowed_runs_go_ahead_with_a_list_that_does_not_fit(monkeypatch, tmp_path) -> None:
    """315 (the 313 review's minor 2): the check stays off where the disputes are not read: `detect-golden --cases`
    reports its own case list, and an estimate without the type step runs no type report."""
    import argparse

    from jav.cli import measure_cli
    from jav.evals import jev_estimate

    _with(monkeypatch, [{**GOOD, "why": ""}])
    ran: list[str | None] = []
    monkeypatch.setattr(evals_detect, "load_case_file", lambda path: [{"case_id": "a"}])
    monkeypatch.setattr(evals_detect, "detect_golden", lambda **kw: ran.append(kw["label"]) or [])
    args = argparse.Namespace(cases="cases.json", store=None, no_cache=False, engine=None, keys_only=False, budget_usd="0")
    assert measure_cli.cmd_detect_golden(args) == 0 and ran == ["cases"]
    steps: list[str] = []
    monkeypatch.setattr(jev_estimate, "concrete_model", lambda *_a: "jev-invented")
    monkeypatch.setattr(jev_estimate, "run_step", lambda step, out: steps.append(step))
    # 315 review: a case-list step runs the type report with its own cases, which reads no dispute either
    jev_estimate.estimate(["email-golden", "detect-cases:cases.json"], tmp_path / "j")
    assert steps == ["email-golden", "detect-cases:cases.json"]


def test_the_jev_estimate_checks_the_type_step_by_its_kind(monkeypatch, tmp_path) -> None:
    """315 (the 313 review's minor 4): `detect-golden:<anything>` runs the type report too, so it is checked first."""
    from jav.evals import jev_estimate

    _with(monkeypatch, [{**GOOD, "why": ""}])
    steps: list[str] = []
    monkeypatch.setattr(jev_estimate, "run_step", lambda step, out: steps.append(step))
    with pytest.raises(goldens.DisputeInvalid, match="lacks why"):
        jev_estimate.estimate(["email-golden", "detect-golden:x"], tmp_path / "j")
    assert steps == [] and not (tmp_path / "j").exists()
