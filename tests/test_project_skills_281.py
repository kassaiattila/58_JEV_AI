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


def _tracked_texts(root: Path = ROOT) -> dict[str, str]:
    """Every tracked Markdown file and the hook settings (the internal working documents are not tracked); git's
    list split on NUL, so a path with a space or an accented letter is read whole."""
    out = subprocess.run(["git", "ls-files", "-z", "*.md", ".claude/settings.json"], cwd=root, check=True,
                         capture_output=True, text=True, encoding="utf-8").stdout.split("\0")
    return {name: (root / name).read_text(encoding="utf-8") for name in out if name and (root / name).is_file()}


def test_a_tracked_path_with_a_space_or_an_accented_letter_is_read_whole(tmp_path: Path) -> None:
    """284 (U5-uto (3)): git quotes such a path in its plain list; split on NUL, it comes back as it is."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=",
           "-c", "core.quotepath=true"]
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "two words \u00e9.md").write_text("spaced", encoding="utf-8")
    (tmp_path / "plain.md").write_text("plain", encoding="utf-8")
    (tmp_path / "untracked.md").write_text("not in git", encoding="utf-8")
    for args in (["init", "-q"], ["add", "docs", "plain.md"], ["commit", "-q", "-m", "invented"]):
        subprocess.run([*git, *args], cwd=tmp_path, check=True, capture_output=True)
    assert _tracked_texts(tmp_path) == {"docs/two words \u00e9.md": "spaced", "plain.md": "plain"}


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


# --- 281: what a skill names exists, and it carries no internal code ----------------------------------------------

AGENT_FILES = sorted((ROOT / ".claude" / "agents").glob("*.md"))
NAMED_FILE = re.compile(r"`((?:[\w.-]+/)*[\w.-]+\.(?:md|json))`")
GUIDES = {"CLAUDE.md": "CLAUDE.md", "DEVELOPMENT": "docs/guides/DEVELOPMENT.md",
          "DOCUMENTATION": "docs/guides/DOCUMENTATION.md", "DESIGN": "docs/guides/DESIGN.md"}
_ONE = r"§\d+(?:\.\d+)?(?:,? item \d+)?"
# a guide's name, then its pointers: each may carry a gloss in parentheses, and they may run over a line break
POINTER = re.compile(r"`?(CLAUDE\.md|docs/guides/(?:DEVELOPMENT|DOCUMENTATION|DESIGN)\.md|DEVELOPMENT|DOCUMENTATION|DESIGN)`?"
                     rf"\s+({_ONE}(?:(?:\s*\([^)]*\))?(?:,|\s+and|,\s+and)?\s+{_ONE})*)")
SECTION = re.compile(r"§(\d+)(?:\.(\d+))?(?:,? item (\d+))?")


def _section(doc: str, number: str) -> list[str]:
    """The lines of section `number` of a guide: from its `## N.` heading to the next heading of that level."""
    lines = (ROOT / doc).read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(rf"## {number}\.? ", line)), None)
    assert start is not None, f"{doc} has no section {number}"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


def _points_to(doc: str, number: str, sub: str | None, item: str | None) -> bool:
    """§N.M is the `### N.M` heading where section N has such headings, else its M-th top-level numbered point (a
    point at the start of a line, not a nested one); `item K` is the K-th top-level point of that part."""
    lines = _section(doc, number)
    if sub:
        heads = [i for i, line in enumerate(lines) if re.match(rf"###+ {number}\.\d+\b", line)]
        if heads:
            start = next((i for i in heads if re.match(rf"###+ {number}\.{sub}\b", lines[i])), None)
            if start is None:
                return False
            lines = lines[start:next((i for i in heads if i > start), len(lines))]
        elif not any(re.match(rf"{sub}\. ", line) for line in lines):
            return False
    return item is None or any(re.match(rf"{item}\. ", line) for line in lines)


# made while the project runs, so a fresh checkout has none: the autopilot's question to the owner, the generated
# state page (git-ignored, written by `python -m jav.cli docs` and the hooks)
LOCAL_STATE = (".claude/autopilot/", "docs/STATE.md")


def _known_paths(root: Path = ROOT) -> set[str]:
    """The files git tracks, and the new files it would take (untracked, not ignored: uncommitted work). Listed with
    NUL separators, so a path with a space or an accented letter stays whole."""
    known: set[str] = set()
    for extra in ([], ["--others", "--exclude-standard"]):
        out = subprocess.run(["git", "ls-files", "-z", *extra], cwd=root, check=True, capture_output=True,
                             text=True, encoding="utf-8")
        known |= {p for p in out.stdout.split("\0") if p}
    return known


def _missing_documents(text: str, known: set[str], root: Path = ROOT) -> list[str]:
    """The paths with a folder that `text` names and that git does not know or the disk does not hold, leaving out
    internal paths, local state and placeholders: an ignored file that only exists on this machine would pass a disk
    check and fail in a fresh checkout. A bare file name is out of scope: a bare name of an internal document (the
    handoff template) cannot be told from a misspelt one."""
    from jav.core import doc_scope

    named = {m for m in NAMED_FILE.findall(text) if "/" in m}
    return sorted(m for m in named if not doc_scope.is_internal(m) and "<" not in m
                  and not m.startswith(LOCAL_STATE) and (m not in known or not (root / m).is_file()))


@pytest.mark.parametrize("path", SKILL_FILES + AGENT_FILES, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_every_document_a_skill_names_exists(path: Path) -> None:
    assert not _missing_documents(path.read_text(encoding="utf-8"), _known_paths())


def test_the_document_check_reports_an_unknown_or_gone_path_and_spares_local_state() -> None:
    """Against a repository that knows only the design guide and a gone file: the development guide, which this one
    does track, is reported (the check reads the set it is given), and so is the known file the disk does not hold."""
    text = ("`docs/guides/MISSING.md`, `docs/guides/DESIGN.md`, `docs/guides/DEVELOPMENT.md`, `docs/guides/GONE.md`, "
            "`docs/STATE.md`, `.claude/autopilot/needs_owner.md`, `docs/handoffs/TEMPLATE.md`, `runs/<run>/x.json` and "
            "`MISSING.md`")
    assert "docs/guides/DEVELOPMENT.md" in _known_paths()
    known = {"docs/guides/DESIGN.md", "docs/guides/GONE.md"}
    assert _missing_documents(text, known) == ["docs/guides/DEVELOPMENT.md", "docs/guides/GONE.md",
                                               "docs/guides/MISSING.md"]


def test_the_known_paths_keep_a_spaced_or_accented_name_whole_and_leave_ignored_files_out(tmp_path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    for name in ("a b.md", "naïve.md", ".gitignore", "new.md", "ignored.md"):
        (tmp_path / name).write_text("ignored.md\n" if name == ".gitignore" else "x", encoding="utf-8")
    git("add", "a b.md", "naïve.md", ".gitignore")
    assert _known_paths(tmp_path) == {"a b.md", "naïve.md", ".gitignore", "new.md"}


def test_both_handoff_review_prompts_ask_a_recurring_pitfall_for_its_lasting_form() -> None:
    """The documentation standard (§5, item 6) says the handoff review refuses a pitfall the previous handoff has too
    unless it names its rule's place or its backlog id; both prompts (a written and an edited handoff) must ask it."""
    import json

    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    prompts = [h["prompt"] for group in settings["hooks"]["PostToolUse"] for h in group.get("hooks", [])
               if h.get("type") == "agent" and "docs/handoffs" in h.get("if", "")]
    assert len(prompts) == 2
    assert all("CLAUDE.md §7" in p and re.search(r"\(docs/BACKLOG\.md\);[^;]*ok=false;", p) for p in prompts)


@pytest.mark.parametrize("path", SKILL_FILES + AGENT_FILES, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_every_section_a_skill_points_to_exists(path: Path) -> None:
    wrong = []
    for guide, chain in POINTER.findall(path.read_text(encoding="utf-8")):
        doc = GUIDES[guide] if guide in GUIDES else str(guide)
        for number, sub, item in SECTION.findall(chain):
            if not _points_to(doc, number, sub or None, item or None):
                wrong.append(f"{guide} §{number}{'.' + sub if sub else ''}{' item ' + item if item else ''}")
    assert not wrong


def test_the_pointer_check_finds_a_wrong_section() -> None:
    assert _points_to("CLAUDE.md", "2", "7", None) and _points_to("docs/guides/DOCUMENTATION.md", "5", None, "7")
    assert not _points_to("CLAUDE.md", "2", "40", None)
    assert not _points_to("docs/guides/DOCUMENTATION.md", "5", None, "40")
    # a section with sub-headings: §4.2 is its heading; §4.3 is none, though a numbered point "3." stands in §4
    assert _points_to("docs/guides/DEVELOPMENT.md", "4", "2", None)
    assert not _points_to("docs/guides/DEVELOPMENT.md", "4", "3", None)
    # a section without sub-headings: only a top-level point counts, not a nested "3." of a list inside it
    assert not _points_to("docs/guides/DEVELOPMENT.md", "3", "3", None)


@pytest.mark.parametrize("text, expected", [
    ("`CLAUDE.md` §2.3 and §2.6 (x)", [("2", "3", ""), ("2", "6", "")]),
    ("`CLAUDE.md` §2.1 (the start), §2.2 (judgement), §2.6 (the owner) and §8 (writing)",
     [("2", "1", ""), ("2", "2", ""), ("2", "6", ""), ("8", "", "")]),
    ("`docs/guides/DEVELOPMENT.md`\n§4 (how a session runs)", [("4", "", "")]),
    ("(DOCUMENTATION §5, item 6)", [("5", "", "6")]),
])
def test_the_pointer_check_reads_every_pointer_after_a_guide(text, expected) -> None:
    assert SECTION.findall(POINTER.findall(text)[0][1]) == expected


@pytest.mark.parametrize("path", SKILL_FILES + AGENT_FILES, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_a_skill_carries_no_internal_code(path: Path) -> None:
    """The skills and the agents go to GitHub with the code. Like CLAUDE.md they name the internal working documents a
    development model reads, so the pointer patterns do not apply; every other pattern of the public-text check does
    (round numbers, plan and review codes, the owner's infrastructure)."""
    from tests import test_public_docs_076 as public

    pointers = {"internal pointer", "numbered handoff or plan", "internal report path"}
    text = path.read_text(encoding="utf-8")
    hits = [f"{n}: {name}: {m.group(0)!r}" for n, line in enumerate(text.splitlines(), 1)
            for name, pattern in public.FORBIDDEN.items() if name not in pointers and (m := pattern.search(line))]
    assert not hits
