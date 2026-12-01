"""284 (W5): a Word document with a web link is read, not excluded; its other external relationships still are.

The readers' package check excluded every external relationship of a Word document, so a Word file given as input in
which a web address stood as a link was excluded whole. A Word document's hyperlinks (the body's, a header's, a
footer's, a note's or a comment's) now remain inert, as a spreadsheet's do: never followed, the link's text read, and
the target not read is a named reading gap. 285 (the owner's decision of 2026-12-01): its attached template (a path
to the template it was made from, in its settings' relationships) is read the same way, a named gap. Any other
external relationship of a Word document (a linked picture or object) and a hyperlink outside the relationship parts
of a Word document's stories still fail closed. Synthetic documents; no network, no paid call.
"""

from __future__ import annotations

import os
import zipfile
from io import BytesIO
from pathlib import Path

import docx
import pytest
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from jav.documents.readers import limits

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
URL = "https://example.invalid/never-fetch"


def _link(paragraph, url: str, text: str) -> None:
    rid = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rid)
    run = OxmlElement("w:r")
    shown = OxmlElement("w:t")
    shown.text = text
    run.append(shown)
    link.append(run)
    paragraph._p.append(link)


def _document(*, header_link: bool = False) -> bytes:
    document = docx.Document()
    paragraph = document.add_paragraph("Terms at ")
    _link(paragraph, URL, "the synthetic site")
    if header_link:
        _link(document.sections[0].header.paragraphs[0], URL + "/header", "header site")
    out = BytesIO()
    document.save(out)
    return out.getvalue()


def _with_member(data: bytes, name: str, content: str) -> bytes:
    """The package with one member added or replaced."""
    source = zipfile.ZipFile(BytesIO(data))
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for entry in source.infolist():
            if entry.filename != name:
                target.writestr(entry, source.read(entry))
        target.writestr(name, content)
    return out.getvalue()


def _rels(*relationships: tuple[str, str]) -> str:
    rows = "".join(f'<Relationship Id="rId{n}" Type="{REL}{kind}" Target="{target}" TargetMode="External"/>'
                   for n, (kind, target) in enumerate(relationships, 1))
    return f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rows}</Relationships>'


def _check(data: bytes) -> dict[str, bytes]:
    return limits.inspect_package(data, limits.DEFAULT_LIMITS)


def test_a_word_documents_hyperlinks_in_the_body_and_a_header_stay_inert() -> None:
    parts = _check(_document(header_link=True))
    rels = [name for name in parts if name.startswith("word/_rels/")]
    assert URL.encode() in parts["word/_rels/document.xml.rels"]
    assert any(name.startswith("word/_rels/header") for name in rels)


@pytest.mark.parametrize("part", ["word/_rels/footnotes.xml.rels", "word/_rels/endnotes.xml.rels",
                                  "word/_rels/footer1.xml.rels", "word/_rels/comments.xml.rels"])
def test_a_notes_or_a_comments_hyperlink_stays_inert(part: str) -> None:
    _check(_with_member(_document(), part, _rels(("hyperlink", URL))))


TEMPLATE = "file:///C:/Templates/Synthetic.dotm"


def test_a_word_documents_attached_template_stays_inert() -> None:
    parts = _check(_with_member(_document(), "word/_rels/settings.xml.rels", _rels(("attachedTemplate", TEMPLATE))))
    assert TEMPLATE.encode() in parts["word/_rels/settings.xml.rels"]


@pytest.mark.parametrize("part", ["word/_rels/document.xml.rels", "word/_rels/styles.xml.rels"])
def test_an_attached_template_outside_the_settings_relationships_still_fails_closed(part: str) -> None:
    with pytest.raises(limits.ReadFailure, match="External Office relationship is not followed"):
        _check(_with_member(_document(), part, _rels(("attachedTemplate", TEMPLATE))))


def test_an_attached_template_without_the_word_document_still_fails_closed() -> None:
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as package:
        package.writestr("word/_rels/settings.xml.rels", _rels(("attachedTemplate", TEMPLATE)))
    with pytest.raises(limits.ReadFailure, match="External Office relationship is not followed"):
        _check(out.getvalue())


@pytest.mark.parametrize("part,kind,target", [
    ("word/_rels/document.xml.rels", "image", URL + "/picture.png"),
    ("word/_rels/document.xml.rels", "oleObject", URL + "/object.bin"),
    ("_rels/.rels", "hyperlink", URL),  # a hyperlink, but not in a Word document's own relationship parts
], ids=["linked-picture", "linked-object", "package-root"])
def test_a_word_documents_other_external_relationships_still_fail_closed(part: str, kind: str, target: str) -> None:
    data = _with_member(_document(), part, _rels(("hyperlink", URL), (kind, target)) if part.startswith("word/")
                        else _rels((kind, target)))
    with pytest.raises(limits.ReadFailure, match="External Office relationship is not followed"):
        _check(data)


@pytest.mark.parametrize("part", ["word/_rels/settings.xml.rels", "word/_rels/styles.xml.rels",
                                  "word/_rels/numbering.xml.rels", "word/glossary/_rels/document.xml.rels"])
def test_a_hyperlink_outside_a_word_storys_relationships_still_fails_closed(part: str) -> None:
    with pytest.raises(limits.ReadFailure, match="External Office relationship is not followed"):
        _check(_with_member(_document(), part, _rels(("hyperlink", URL))))


def test_a_word_hyperlink_part_without_the_word_document_still_fails_closed() -> None:
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as package:
        package.writestr("word/_rels/document.xml.rels", _rels(("hyperlink", URL)))
    with pytest.raises(limits.ReadFailure, match="External Office relationship is not followed"):
        _check(out.getvalue())


def _word_gaps(data: bytes, rename: dict[str, str] | None = None) -> list[str]:
    """The reading gaps the Word reader names for the document's hyperlinks (read here, without the isolation)."""
    from jav.documents.readers import native

    parts = {(rename or {}).get(name, name): content for name, content in _check(data).items()}
    reading = native.Reading("native-docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                             limits.DEFAULT_LIMITS)
    native.word(data, parts, reading)
    return [issue.message for issue in reading.issues if "External Word" in issue.message]


def test_a_word_document_without_a_web_link_has_no_hyperlink_gap() -> None:
    """Its relationship parts hold internal relationships only (the styles, the settings, the fonts)."""
    document = docx.Document()
    document.add_paragraph("No link here")
    out = BytesIO()
    document.save(out)
    assert b"word/_rels/document.xml.rels" in out.getvalue() and _word_gaps(out.getvalue()) == []


def test_the_attached_template_is_named_as_a_template_beside_a_hyperlink() -> None:
    data = _with_member(_document(), "word/_rels/settings.xml.rels", _rels(("attachedTemplate", TEMPLATE)))
    assert sorted(_word_gaps(data)) == [
        "External Word hyperlink retained in original; not followed: word/_rels/document.xml.rels",
        "External Word template reference retained in original; not followed: word/_rels/settings.xml.rels"]


def test_the_hyperlink_gap_is_named_whatever_the_parts_spelling() -> None:
    """The package check compares part names in lower case, so the reader names the gap the same way."""
    gaps = _word_gaps(_document(), {"word/_rels/document.xml.rels": "Word/_rels/Document.xml.RELS"})
    assert gaps == ["External Word hyperlink retained in original; not followed: Word/_rels/Document.xml.RELS"]


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object reader boundary")
def test_a_word_document_with_a_web_link_is_read_with_the_links_text(tmp_path: Path) -> None:
    from jav.documents.readers.pipeline import read_files

    path = tmp_path / "terms.docx"
    path.write_bytes(_document(header_link=True))
    result = read_files([path]).bundle.results[0]
    assert result.status == "partial"  # the links' targets are not read: a named gap, never a complete reading
    texts = [element.text for element in result.elements if element.text]
    assert "Terms at the synthetic site" in texts and "header site" in texts
    gaps = sorted(issue.message for issue in result.issues if "Word hyperlink" in issue.message)
    assert len(gaps) == 2 and gaps[0].endswith("word/_rels/document.xml.rels") and "header" in gaps[1]


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object reader boundary")
def test_a_word_document_with_an_attached_template_is_read_with_a_named_gap(tmp_path: Path) -> None:
    from jav.documents.readers.pipeline import read_files

    document = docx.Document()
    document.add_paragraph("Made from a company template")
    out = BytesIO()
    document.save(out)
    path = tmp_path / "letter.docx"
    path.write_bytes(_with_member(out.getvalue(), "word/_rels/settings.xml.rels", _rels(("attachedTemplate", TEMPLATE))))
    result = read_files([path]).bundle.results[0]
    assert result.status == "partial"  # the template is not read: a named gap, never a complete reading
    assert "Made from a company template" in [element.text for element in result.elements if element.text]
    assert [issue.message for issue in result.issues if "External Word" in issue.message] == [
        "External Word template reference retained in original; not followed: word/_rels/settings.xml.rels"]
