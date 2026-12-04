"""306 (T-release-uto-303): the 303 review's leftovers.

Plain-language summary: a measurement round in which a golden set found no case (the legacy golden sets out of reach)
measured nothing for it, so that round does not replace the set's earlier measured result, and the round names such a
set on its own line instead of suggesting a paid round that would find no case either. The language guard passes over
a nested repository even once it has been added (git then lists it as a reference, not as its files). Invented sets,
receipts and repositories only.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from jav.devtools import lang_guard
from jav.evals import goldens

MEASURED = {"cases": 3, "answered": 3, "right": 3, "scored": 3, "unit": "cases", "refused": None, "error": None}


def _receipt(folder: Path, stamp: str, commit: str, *rows: dict) -> None:
    head = {"receipt": "measure", "commit": commit, "clean": True, "engine": "jev", "use_cache": True}
    (folder / f"{stamp}_measure.jsonl").write_text("".join(json.dumps(x) + "\n" for x in (head, *rows)), encoding="utf-8")


def test_a_round_whose_set_found_no_case_keeps_the_earlier_result(tmp_path) -> None:
    _receipt(tmp_path, "20261201_100000", "aaa", {"key": "types", **MEASURED})
    _receipt(tmp_path, "20261202_100000", "bbb", {"key": "types", **MEASURED, "cases": 0, "answered": 0, "right": 0,
                                                   "scored": 0})
    assert goldens.latest_results(tmp_path)["types"]["commit"] == "aaa"


def _set(key: str, outcome: goldens.Outcome) -> goldens.Golden:
    return goldens.Golden(key=key, layer="type", owner="detect", what="an invented set", engines=("jev",),
                          count=lambda: 1, module=__name__, measure=lambda options: outcome)


NO_CASE = "Found no case (its cases could not be found; a legacy golden set needs the legacy project, JAV_LEGACY_ROOT): "


def test_a_set_that_found_no_case_is_named_on_its_own_line(tmp_path, capsys) -> None:
    r = goldens.measure_round([_set("types", goldens.Outcome(cases=0)),
                               _set("intents", goldens.Outcome(cases=4, answered=0)),
                               _set("rules:refused", goldens.Outcome(refused="an invented refusal")),
                               _set("rules:broken", goldens.Outcome(error="RuntimeError: invented"))],
                              goldens.Options(), runs_dir=tmp_path)
    lines = capsys.readouterr().out.splitlines()
    # the whole line: neither the unanswered set nor a refused or broken one (no case counted either) is on it
    assert NO_CASE + "types" in lines
    assert ("Not checked at all (no case has a result; a free round needs earlier answers, a paid round with a "
            "sub-budget measures it): intents (4 cases)") in lines
    head = json.loads(r.receipt.read_text(encoding="utf-8").splitlines()[0])
    assert head["unchecked"]["none"] == ["types (0 cases)", "intents (4 cases)"]  # the receipt as before


def test_a_round_whose_every_set_found_no_case_suggests_no_paid_round(tmp_path, capsys) -> None:
    goldens.measure_round([_set("types", goldens.Outcome(cases=0))], goldens.Options(), runs_dir=tmp_path)
    out = capsys.readouterr().out
    assert NO_CASE + "types" in out.splitlines() and "Not checked at all" not in out


def test_the_guard_passes_over_an_added_nested_repository(tmp_path: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null"]
    nested = tmp_path / "sub"
    nested.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=nested, check=True)
    (nested / "inner.md").write_text("sz\u00e1mla\n", encoding="utf-8")  # the other repository's own file
    subprocess.run([*git, "add", "."], cwd=nested, check=True)
    subprocess.run([*git, "commit", "-qm", "inner"], cwd=nested, check=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "kept.md").write_text("\u00fcgyf\u00e9l\n", encoding="utf-8")
    subprocess.run([*git, "add", "kept.md", "sub"], cwd=tmp_path, check=True, capture_output=True)  # sub: a gitlink
    assert sorted(lang_guard.files_to_scan(tmp_path)) == ["kept.md", "sub"]
    assert lang_guard.scan(tmp_path, lang_guard.Guard(version="1", allow=(), baseline={})) == {"kept.md": 1}
