"""303 (T-release-uto-287): the release gate's small leftovers.

Plain-language summary: a measurement round in which no golden set found a case measured nothing, so it ends with the
"nothing measured" code instead of success; the language guard's command says, without a stack trace, that git is not
there; and the guard passes over an untracked nested repository's folder, whose files git never carries into this
repository, instead of failing on it as an unreadable file. Invented sets, files and repositories only.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from jav.cli import main
from jav.devtools import lang_guard
from jav.evals import goldens


def _set(key: str, outcome: goldens.Outcome, engines=("jev",)) -> goldens.Golden:
    return goldens.Golden(key=key, layer="rules", owner="rule_proposal", what="an invented set", engines=engines,
                          count=lambda: 1, module=__name__, measure=lambda options: outcome)


def _round(tmp_path: Path, *sets: goldens.Golden) -> goldens.Round:
    return goldens.measure_round(list(sets), goldens.Options(), runs_dir=tmp_path)


def test_a_round_in_which_no_set_found_a_case_measured_nothing(tmp_path) -> None:
    assert _round(tmp_path, _set("type:invented", goldens.Outcome(cases=0))).exit_code == 2
    refused = goldens.Outcome(refused="an invented refusal")
    assert _round(tmp_path, _set("type:invented", goldens.Outcome(cases=0)), _set("rules:refused", refused)).exit_code == 2


def test_a_round_in_which_one_set_measured_something_is_a_measurement(tmp_path) -> None:
    found = goldens.Outcome(cases=1, answered=1, right=1, scored=1)
    assert _round(tmp_path, _set("type:invented", goldens.Outcome(cases=0)), _set("rules:found", found)).exit_code == 0


def test_the_guard_command_says_git_is_missing(monkeypatch, capsys) -> None:
    def no_git(*args, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the file specified", "git")

    monkeypatch.setattr(lang_guard.subprocess, "run", no_git)
    assert main(["lang-guard"]) == 1
    (said,) = capsys.readouterr().out.splitlines()
    assert said.startswith("language guard: git ls-files: ") and "cannot find the file" in said


def test_the_guard_passes_over_an_untracked_nested_repository(tmp_path: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "kept.md").write_text("plain\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=tmp_path, check=True)
    nested = tmp_path / "sub"
    nested.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=nested, check=True)
    (nested / "inner.md").write_text("sz\u00e1mla\n", encoding="utf-8")  # the other repository's own file
    (tmp_path / "new.md").write_text("\u00fcgyf\u00e9l\n", encoding="utf-8")  # this repository's new file
    assert sorted(lang_guard.files_to_scan(tmp_path)) == ["kept.md", "new.md"]
    assert lang_guard.scan(tmp_path, lang_guard.Guard(version="1", allow=(), baseline={})) == {"new.md": 1}
