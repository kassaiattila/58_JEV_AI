"""281 (plan R, R4): the project skills and the places that name them.

A skill is found by its folder and loaded by the `name` in its frontmatter; the session-start hook, the handoff review
prompt, CLAUDE.md and AGENTS.md name skills by those. A renamed folder or a mismatched name would leave a pointer
dangling without any other test failing.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".claude" / "skills"
SKILL_FILES = sorted(SKILLS.glob("*/SKILL.md"))
PATH = re.compile(r"\.claude/skills/([\w-]+)/SKILL\.md")
NAMED = re.compile(r"`(jav-[\w-]+)`")


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    head = text.split("\n---\n", 1)[0].splitlines()[1:]
    return dict(line.split(": ", 1) for line in head if ": " in line)


def test_the_project_has_its_skills() -> None:
    names = {p.parent.name for p in SKILL_FILES}
    assert {"jav-session-start", "jav-stage-close", "jav-review-gate", "jav-release", "jav-paid-measurement",
            "jav-ui-proof"} <= names


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_a_skill_s_name_is_its_folder_and_it_says_when_to_use_it(path: Path) -> None:
    meta = _frontmatter(path)
    assert meta.get("name") == path.parent.name
    assert len(meta.get("description", "")) > 40 and "Use it" in meta["description"]
    assert len(path.read_text(encoding="utf-8").splitlines()) <= 150  # after compaction only a skill's start remains


SKILL_NAMED = re.compile(r"`(jav-[\w-]+)`(?: and `(jav-[\w-]+)`)? (?:project )?skills?\b")


def _tracked_texts() -> dict[str, str]:
    """Every tracked Markdown file and the hook settings (the internal working documents are not tracked)."""
    out = subprocess.run(["git", "ls-files", "*.md", ".claude/settings.json"], cwd=ROOT, check=True,
                         capture_output=True, text=True, encoding="utf-8").stdout.split()
    return {name: (ROOT / name).read_text(encoding="utf-8") for name in out if (ROOT / name).is_file()}


@pytest.mark.parametrize("source", ["AGENTS.md", ".claude/settings.json", "docs/guides/DEVELOPMENT.md"])
def test_the_places_that_point_to_skill_files_do_so(source: str) -> None:
    assert PATH.findall((ROOT / source).read_text(encoding="utf-8")), source


def test_every_skill_file_named_in_a_tracked_document_exists() -> None:
    missing = [(source, name) for source, text in _tracked_texts().items() for name in PATH.findall(text)
               if not (SKILLS / name / "SKILL.md").is_file()]
    assert not missing


def test_both_names_of_a_pair_are_read() -> None:
    found = [n for pair in SKILL_NAMED.findall("the `jav-release` and `jav-missing` skills") for n in pair if n]
    assert found == ["jav-release", "jav-missing"]


def test_every_skill_named_in_a_tracked_document_exists() -> None:
    texts = _tracked_texts()
    named = {(source, n) for source, text in texts.items() for pair in SKILL_NAMED.findall(text) for n in pair if n}
    assert {s for s, _ in named} >= {"CLAUDE.md", "docs/guides/DESIGN.md"}
    assert not [(s, n) for s, n in named if not (SKILLS / n / "SKILL.md").is_file()]
    claude = {n for n in NAMED.findall(texts["CLAUDE.md"]) if not n.startswith(("jav-reviewer", "jav-implementer"))}
    assert claude and all((SKILLS / n / "SKILL.md").is_file() for n in claude), claude
