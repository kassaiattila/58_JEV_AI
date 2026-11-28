"""281 (plan R, R4): the project skills and the places that name them.

A skill is found by its folder and loaded by the `name` in its frontmatter; the session-start hook, the handoff review
prompt, CLAUDE.md and AGENTS.md name skills by those. A renamed folder or a mismatched name would leave a pointer
dangling without any other test failing.
"""

from __future__ import annotations

import re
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


@pytest.mark.parametrize("source", ["AGENTS.md", ".claude/settings.json", "CLAUDE.md"])
def test_every_skill_file_named_exists(source: str) -> None:
    text = (ROOT / source).read_text(encoding="utf-8")
    for name in PATH.findall(text):
        assert (SKILLS / name / "SKILL.md").is_file(), (source, name)


def test_every_skill_claude_md_names_exists() -> None:
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    named = {n for n in NAMED.findall(text) if not n.startswith("jav-reviewer")}
    assert named and all((SKILLS / n / "SKILL.md").is_file() for n in named), named
