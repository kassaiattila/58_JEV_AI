"""320 (batch scan split): the code's boundary suggestion from each page's signals, and its golden sets' measurement.
Invented page texts and PDFs only."""

import json
from pathlib import Path

import pytest

from jav.ai import page_boundaries
from jav.core import config
from jav.evals import goldens, split_golden
from tests.pdfgen import write_mixed_pdf


def _invoice(number: str, tax: str, page: str = "") -> str:
    return "\n".join(x for x in [
        "SZÁMLA",
        f"Számla sorszáma: {number}",
        f"Adószám: {tax}",
        "Teljesítés dátuma: 2026.11.03.",
        page,
        "Osszesen: 12 700 Ft",
    ] if x)


def test_a_new_document_number_and_issuer_start_a_document_for_sure() -> None:
    s = page_boundaries.suggest({1: _invoice("MINTA-001", "24681353-1-43"), 2: _invoice("MINTA-002", "28642099-2-42")}, 2)
    assert s.parts == ((1,), (2,))
    assert s.several and s.sure
    assert s.boundaries[0].starts and s.boundaries[0].sure
    assert any(r.startswith("number_changed") for r in s.boundaries[0].reasons)
    assert any(r.startswith("issuer_changed") for r in s.boundaries[0].reasons)


def test_page_numbers_keep_a_document_together_and_start_the_next() -> None:
    pages = {1: "Page 1 of 2\nINVOICE", 2: "Page 2 of 2\nline items", 3: "Page 1 of 1\nINVOICE"}
    s = page_boundaries.suggest(pages, 3)
    assert s.parts == ((1, 2), (3,))
    assert [b.sure for b in s.boundaries] == [True, True]
    assert s.sure
    assert [r.split(" ")[0] for r in s.boundaries[0].reasons] == ["numbered_later", "before_last_page"]


def test_a_bare_page_number_counts_less_than_a_worded_one() -> None:
    s = page_boundaries.suggest({1: "1/2\nSZAMLA", 2: "2/2\ntetelek", 3: "1/1\nSZAMLA"}, 3)
    assert s.parts == ((1, 2), (3,))
    later, first = s.boundaries
    assert later.score <= -2 and later.sure  # "2/2" after "1/2"
    assert first.starts and first.score == 3  # "1/1" (+2) after a last page (+1)


def test_a_summary_page_listing_every_number_does_not_cut() -> None:
    summary = "\n".join(["ÖSSZESÍTŐ"] + [f"Számla sorszáma: MINTA-{i:03d}" for i in range(1, 9)])
    s = page_boundaries.suggest({1: summary, 2: "Számla sorszáma: MINTA-900\nrészletek"}, 2)
    assert len(s.readings[0].numbers) == 8 and s.readings[1].numbers == {"MINTA-900"}
    assert s.parts == ((1, 2),)  # eight numbers on the summary: not its own, so no "number changed"
    assert not s.boundaries[0].starts


def test_a_page_with_nothing_to_go_on_continues_but_is_not_sure() -> None:
    s = page_boundaries.suggest({1: "SZÁMLA\nSzámla sorszáma: MINTA-001", 2: "tételek folytatása"}, 2)
    assert s.parts == ((1, 2),)
    assert not s.several and not s.sure


def test_an_unread_page_leaves_the_suggestion_to_a_person() -> None:
    s = page_boundaries.suggest({1: _invoice("MINTA-001", "24681353-1-43"), 3: _invoice("MINTA-003", "28642099-2-42")}, 3,
                                unread={2})
    assert s.unread == (2,)
    assert not s.sure
    assert len({p for part in s.parts for p in part}) == 3  # every page in one part, the unread one too


def test_a_single_page_is_one_document_and_dates_are_not_page_numbers() -> None:
    s = page_boundaries.suggest({1: "SZAMLA 12/05"}, 1)
    assert s.parts == ((1,),) and not s.several and s.sure
    assert page_boundaries.read_page(1, "Kelt: 12/05").numbering is None  # 12 of 5: not a page number


def test_the_rules_are_a_versioned_file_and_the_switch_is_off() -> None:
    conf = page_boundaries.rules()
    assert conf["meta"]["version"] and conf["auto_split"] is False  # the owner decides on it with the numbers
    assert page_boundaries.suggest({1: "x"}, 1).rules_version == conf["meta"]["version"]


# --- the golden sets ----------------------------------------------------------------------------------------------------


@pytest.fixture()
def legacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An invented legacy project with one batch of three documents and one with two, in the legacy manifests' form."""
    root = tmp_path / "legacy"
    golden = root / "flows" / "doc-segment-bare" / "golden"
    golden.mkdir(parents=True)
    write_mixed_pdf(root / "a.pdf", [("text", ["SZAMLA", "Adoszam: 24681353-1-43"]),
                                     ("text", ["SZAMLA", "Adoszam: 28642099-2-42"]),
                                     ("text", ["Page 1 of 1", "LEVEL"])])
    write_mixed_pdf(root / "b.pdf", [("text", ["Page 1 of 2", "INVOICE"]), ("text", ["Page 2 of 2", "items"])])
    manifest = {"cases": [
        {"id": "invented/a", "input_ref": "\\a.pdf", "expected": {"documents": [
            {"pages": [0]}, {"pages": [1]}, {"pages": [2]}]}},
        {"id": "invented/b", "input_ref": "\\b.pdf", "expected": {"documents": [{"pages": [0]}, {"pages": [1]}]}},
        {"id": "invented/missing", "input_ref": "\\nowhere.pdf", "expected": {"documents": [{"pages": [0]}]}},
        {"id": "invented/broken", "input_ref": "\\broken.pdf", "expected": {"documents": [{"pages": [0]}]}},
    ]}
    (root / "broken.pdf").write_bytes(b"%PDF-1.4 not a whole file")
    (golden / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(config, "OLD_PROJECT_ROOT", root)
    return root


def test_the_split_golden_set_compares_the_suggestion_with_the_marked_documents(legacy, capsys) -> None:
    assert [c.id for c in split_golden.cases("composites")] == ["invented/a", "invented/b", "invented/broken"]
    assert split_golden.missing("composites") == ["invented/missing"]  # a missing PDF: no case, named
    assert split_golden.cases("statements") == []  # no manifest: no case
    golden = goldens.get("split:composites")
    assert golden.engines == () and golden.suggests and golden.layer == "type"
    outcome = golden.measure(goldens.Options())
    assert (outcome.cases, outcome.answered, outcome.right, outcome.scored) == (3, 2, 1, 2)  # the broken PDF: not read
    assert outcome.failures[0] == "invented/b: marked [[1], [2]], suggested [[1, 2]] (sure)"  # the invented b is marked
    assert outcome.failures[1].startswith("invented/broken: not read (") and len(outcome.failures) == 2
    # apart on purpose: a sure suggestion that is wrong is counted, the case the owner's switch is decided on
    printed = capsys.readouterr().out
    assert "split:composites: 1/2 batches split as marked; sure 2 (wrong 1); page pairs as marked 50.0%" in printed
    assert "not measured, the PDF is missing: invented/missing" in printed


def test_a_suggestion_set_s_misses_are_figures_not_a_failure_of_the_code() -> None:
    def result(golden: goldens.Golden, right: int) -> goldens.Result:
        return goldens.Result(golden, goldens.Outcome(cases=2, answered=2, right=right, scored=2), (), 0.0)

    split = goldens.get("split:statements")
    reconcile = goldens.get("reconcile:pairs")
    assert goldens._exit_code([result(split, 1)]) == 0
    assert goldens._exit_code([result(reconcile, 1)]) == 1  # a code-only check's miss still fails


def test_pair_agreement_counts_page_pairs_put_together_or_apart_alike() -> None:
    assert split_golden.pair_agreement(3, ((1, 2), (3,)), ((1, 2), (3,))) == 1.0
    assert split_golden.pair_agreement(2, ((1, 2),), ((1,), (2,))) == 0.0
    assert split_golden.pair_agreement(1, ((1,),), ((1,),)) == 1.0


def test_a_repeated_number_continues_the_document_for_sure_and_a_repeated_tax_number_leans_to_it() -> None:
    same = page_boundaries.suggest({1: _invoice("MINTA-001", "24681353-1-43"), 2: _invoice("MINTA-001", "24681353-1-43")}, 2)
    assert same.parts == ((1, 2),) and same.sure
    assert any(r.startswith("number_same") for r in same.boundaries[0].reasons)
    issuer = page_boundaries.suggest({1: "SZÁMLA\nSzámla sorszáma: MINTA-001\nAdószám: 24681353-1-43",
                                      2: "Adószám: 24681353-1-43\nfolytatás"}, 2)
    assert issuer.parts == ((1, 2),) and not issuer.sure  # a repeated tax number alone is a hint, not proof
    assert [r for r in issuer.boundaries[0].reasons if r.startswith("issuer_same")]


def test_a_changed_document_type_adds_to_a_new_document() -> None:
    s = page_boundaries.suggest({1: "SZÁMLA\nSzámla sorszáma: X1", 2: "DÍJBEKÉRŐ\nfizetendő"}, 2)
    assert any(r.startswith("type_changed") for r in s.boundaries[0].reasons)
    plain = page_boundaries.suggest({1: "SZÁMLA\nSzámla sorszáma: X1", 2: "SZÁMLA\nfizetendő"}, 2)
    assert s.boundaries[0].score == plain.boundaries[0].score + page_boundaries.rules()["evidence"]["type_changed"]
