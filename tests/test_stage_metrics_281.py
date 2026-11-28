"""281 (plan R, R0): the stage metrics read from a synthetic git history.

Three stages are built with fixed commit times: stage 101 spans a night (so its active time is far below its
wall-clock time) and gets a direct commit on `main` after its merge; stage 102 fixes a file of stage 101 and merges
with a conflict; stage 103 fixes a file of stage 102. No real repository data is read.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from jav.devtools import stage_metrics as sm

AT = "@"


def _git(repo: Path, *args: str, when: str | None = None, check: bool = True) -> str:
    env = dict(os.environ)
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", env=env)
    if check and result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout


def _commit(repo: Path, name: str, text: str, subject: str, when: str) -> None:
    (repo / name).write_text(text, encoding="utf-8", newline="\n")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", subject, when=when)


@pytest.fixture(scope="module")
def repo(tmp_path_factory) -> Path:
    repo = tmp_path_factory.mktemp("stages")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t" + AT + "example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "core.autocrlf", "false")
    _commit(repo, "CLAUDE.md", "rules\n", "init", "2026-01-01T08:00:00+01:00")
    _commit(repo, "AGENTS.md", "agents\n", "docs: agents", "2026-01-01T08:01:00+01:00")
    # stage 101: three commits in the evening, a night, two in the morning, then the merge
    _git(repo, "switch", "-q", "-c", "a-101")
    _commit(repo, "a.py", "a = 1\n", "feat: a (101, A1)", "2026-01-01T19:00:00+01:00")
    _commit(repo, "a.py", "a = 2\n", "feat: a again (101, A1)", "2026-01-01T19:20:00+01:00")
    _commit(repo, "shared.txt", "one\n", "feat: shared (101, A2)", "2026-01-01T19:50:00+01:00")
    _commit(repo, "a2.py", "x = 1\n", "fix: a2 (101, A2)", "2026-01-02T08:00:00+01:00")
    _commit(repo, "CHANGELOG.md", "v0.1.0\n", "chore(release): v0.1.0 (101)", "2026-01-02T08:30:00+01:00")
    _git(repo, "switch", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "-m", "merge: release v0.1.0 - a (101)", "a-101",
         when="2026-01-02T08:40:00+01:00")
    # stage 102 branches off; meanwhile a direct commit on main (named for stage 101) changes the shared file
    _git(repo, "switch", "-q", "-c", "b-102")
    _commit(repo, "a.py", "a = 3\n", "fix: a is three (102, B1)", "2026-01-02T10:00:00+01:00")
    _commit(repo, "shared.txt", "two\n", "feat: shared differently (102, B1)", "2026-01-02T10:10:00+01:00")
    _commit(repo, "b.py", "b = 1\n", "feat: b (102, B2)", "2026-01-02T10:20:00+01:00")
    _git(repo, "switch", "-q", "main")
    _commit(repo, "shared.txt", "uno\n", "docs: shared on main (101)", "2026-01-02T09:00:00+01:00")
    _git(repo, "merge", "--no-ff", "-m", "merge: release v0.2.0 - b (102)", "b-102", check=False,
         when="2026-01-02T10:30:00+01:00")
    (repo / "shared.txt").write_text("two\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-q", "--no-edit", when="2026-01-02T10:30:00+01:00")
    # stage 103: a fix of stage 102's file, and a fix touching only the changelog
    _git(repo, "switch", "-q", "-c", "c-103")
    _commit(repo, "b.py", "b = 2\n", "fix(b): b is two (103)", "2026-01-03T09:00:00+01:00")
    _commit(repo, "CHANGELOG.md", "v0.3.0\n", "fix: the changelog (103)", "2026-01-03T09:10:00+01:00")
    _git(repo, "switch", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "-m", "merge: release v0.3.0 - c (103)", "c-103",
         when="2026-01-03T09:20:00+01:00")
    return repo


def _by_stage(result: dict) -> dict[str, dict]:
    return {row["stage"]: row for row in result["stages"]}


def test_the_subject_names_the_stage_and_the_slice() -> None:
    assert sm.stage_of("merge: release v1.75.0 - faster pages (265, J4)") == "265"
    assert sm.slice_tag("merge: release v1.75.0 - faster pages (265, J4)") == "J4"
    assert sm.stage_of("feat(ui): a track (277, O4)") == "277"
    assert sm.stage_of("merge: main into the stage") is None
    assert sm.slice_tag("fix: something (279)") is None
    assert sm.is_fix("fix(test): x") and sm.is_fix("fix: x") and not sm.is_fix("feat: fixes x")


def test_active_time_leaves_out_the_gaps_of_45_minutes_or_more() -> None:
    t = [datetime.fromisoformat(s) for s in ("2026-01-01T19:00:00", "2026-01-01T19:20:00", "2026-01-01T19:50:00",
                                             "2026-01-02T08:00:00", "2026-01-02T08:44:59", "2026-01-02T09:30:00")]
    # 20 + 30 + 44:59 counted; the night and the 45:01 gap not
    assert sm.active_hours(t) == round((20 * 60 + 30 * 60 + 44 * 60 + 59) / 3600, 3)
    assert sm.active_hours([]) == 0.0


def test_a_night_counts_in_the_wall_clock_time_only(repo: Path) -> None:
    row = _by_stage(sm.measure(repo, stages=["101"]))["101"]
    assert row["m1_wall_hours"] == pytest.approx(14, abs=0.001)  # 19:00 → the direct commit at 09:00 the next day
    assert row["last_merge"].startswith("2026-01-02T08:40")
    assert row["m1a_active_hours"] <= row["m1_wall_hours"]
    # 20 + 30 min the evening before, 30 + 10 min in the morning, 20 min to the direct commit at 09:00
    assert row["m1a_active_hours"] == pytest.approx((20 + 30 + 30 + 10 + 20) / 60, abs=0.001)
    assert row["commits"] == 6  # five on the branch and the direct one on main
    assert row["fix_commits_in_stage"] == 1
    assert len(row["direct_main_commits"]) == 1
    assert row["slices"] == 2 and row["slices_source"] == "tags" and row["slice_tags"] == ["A1", "A2"]
    assert row["m3_commits_per_slice"] == 3.0
    assert row["active_hours_per_slice"] == pytest.approx(110 / 60 / 2, abs=0.001)


def test_a_conflicted_merge_is_counted_per_four_slices(repo: Path) -> None:
    rows = _by_stage(sm.measure(repo, slices={"102": 2}))
    assert rows["101"]["m4_conflicted_merges"] == 0
    assert rows["102"]["m4_conflicted_merges"] == 1
    assert rows["102"]["slices"] == 2 and rows["102"]["slices_source"] == "given"
    assert rows["102"]["m4_per_four_slices"] == 2.0


def test_leakage_counts_the_next_two_stages_fixes_on_the_stages_files(repo: Path) -> None:
    rows = _by_stage(sm.measure(repo))
    # stage 102 fixes a.py of stage 101; stage 103's fixes touch b.py and the changelog, neither stage 101's
    assert rows["101"]["m9_leaked_fixes"] == 1
    assert rows["101"]["m9_following_stages"] == ["102", "103"] and rows["101"]["m9_complete"]
    # stage 103 fixes b.py of stage 102; the changelog fix does not count (a document), and only one later stage exists
    assert rows["102"]["m9_leaked_fixes"] == 1
    assert not rows["102"]["m9_complete"]
    assert rows["103"]["m9_following_stages"] == [] and rows["103"]["m9_leaked_fixes"] == 0


def test_the_always_loaded_text_and_the_latest_handoffs(repo: Path, tmp_path: Path) -> None:
    handoffs = tmp_path / "handoffs"
    handoffs.mkdir()
    for n, size in enumerate((10, 20, 30, 40, 50, 60), start=1):
        (handoffs / f"{n:03d}-2026-01-0{n}-handoff.md").write_text("x" * size, encoding="utf-8")
    (handoffs / "TEMPLATE.md").write_text("x" * 999, encoding="utf-8")
    m13 = sm.measure(repo, stages=["103"], handoffs_dir=handoffs)["m13"]
    assert m13["files"] == {"CLAUDE.md": 6, "AGENTS.md": 7}
    assert m13["always_loaded_bytes"] == 13
    assert m13["latest_handoffs"] == 5 and m13["handoff_mean_bytes"] == 40  # 20..60, the template left out


def test_an_unknown_stage_or_a_bad_slice_count_is_a_named_error(repo: Path) -> None:
    with pytest.raises(sm.StageMetricsError, match="999"):
        sm.measure(repo, stages=["999"])
    with pytest.raises(sm.StageMetricsError):
        sm.parse_slices(["274:7"])
    assert sm.parse_slices(["274=7", " 277 = 6 "]) == {"274": 7, "277": 6}


def test_the_result_is_json_and_the_table_marks_an_unfinished_leakage(repo: Path) -> None:
    result = sm.measure(repo)
    assert json.loads(json.dumps(result))["schema"] == sm.SCHEMA
    lines = sm.table(result)
    assert any(line.startswith("102") and line.rstrip().endswith("1*") for line in lines)
    assert lines[-1].startswith("* fewer than two later stages")


def test_the_command_writes_the_json_and_names_an_unknown_stage(repo: Path, tmp_path: Path, monkeypatch,
                                                                 capsys) -> None:
    import argparse

    from jav.cli import maintenance_cli
    from jav.core import config, devstate

    monkeypatch.setattr(config, "PROJECT_ROOT", repo)
    monkeypatch.setattr(devstate, "docs_root", lambda: tmp_path)
    out = tmp_path / "metrics.json"
    args = argparse.Namespace(ref="main", stages="101, 102", slices=["101=2"], gap_minutes=45.0, out=str(out))
    assert maintenance_cli.cmd_stage_metrics(args) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert sorted(_by_stage(data)) == ["101", "102"] and _by_stage(data)["101"]["slices"] == 2
    args.stages, args.out = "999", None
    assert maintenance_cli.cmd_stage_metrics(args) == 2
    assert "no stage metrics" in capsys.readouterr().out
