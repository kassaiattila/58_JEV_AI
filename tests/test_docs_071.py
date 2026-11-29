"""071 D-teljesség (documentation completeness): the codebase documents follow the code.

- The config guide (`docs/guides/CONFIGS.md`) names every `configs/*.json`: a new config file cannot be left out.
- The changelog contains the current version too (it moves together with the version at release).
- The README's list points to the new codebase documents.
"""

from __future__ import annotations

from pathlib import Path

from jav.core import version

ROOT = Path(__file__).resolve().parents[1]


def test_configs_guide_names_every_top_level_config():
    guide = (ROOT / "docs" / "guides" / "CONFIGS.md").read_text(encoding="utf-8")
    missing = [p.name for p in sorted((ROOT / "configs").glob("*.json")) if p.name not in guide]
    assert missing == []


def test_changelog_has_the_current_version():
    assert f"## v{version.VERSION} " in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_readme_lists_the_codebase_documents():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for rel in ("docs/SECURITY.md", "docs/guides/USER_GUIDE.md", "docs/guides/CONFIGS.md", "CHANGELOG.md",
                "docs/ARCHITECTURE.md", "docs/GLOSSARY.md", "docs/guides/SETUP.md"):
        assert f"]({rel})" in readme, rel


def _changelog_headers() -> list[str]:
    return [line for line in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines() if line.startswith("## v")]


def test_the_current_version_heads_the_changelog_with_the_readmes_date():
    """281: the current version is the changelog's first entry, and the README's stable-version line gives its date."""
    import re

    first = _changelog_headers()[0]
    assert first.startswith(f"## v{version.VERSION} "), first
    date = re.search(r"\d{4}-\d{2}-\d{2}", first)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    line = next(line for line in readme.splitlines() if line.startswith("**Current stable version:"))
    assert date and f"`v{version.VERSION}`** ({date.group(0)})" in line, (first, line)


def _glossary_rows() -> list[list[str]]:
    """Each table row of the glossary as its cells; a `|` inside backticks belongs to its cell."""
    rows = []
    for line in (ROOT / "docs" / "GLOSSARY.md").read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells, cell, quoted = [], "", False
        for ch in line.strip()[1:]:
            if ch == "`":
                quoted = not quoted
            if ch == "|" and not quoted:
                cells.append(cell.strip())
                cell = ""
            else:
                cell += ch
        rows.append(cells)
    return rows


def test_every_glossary_row_has_four_cells_and_a_term_of_its_own():
    """281: a term, its Hungarian word, its meaning and an example; a term is defined once (two senses get two names)."""
    rows = _glossary_rows()
    assert rows and all(len(r) == 4 for r in rows), [r[:1] for r in rows if len(r) != 4]
    terms = [r[0] for r in rows if r[0] != "Term" and not set(r[0]) <= set("-: ")]
    assert len(terms) > 400
    assert len(terms) == len(set(terms)), sorted({t for t in terms if terms.count(t) > 1})
