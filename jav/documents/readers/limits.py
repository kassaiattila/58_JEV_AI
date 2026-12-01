"""Explicit bounds and conservative package inspection for native readers."""
from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
import re
import stat
import zipfile

from .contracts import ReadLimits

DEFAULT_LIMITS = ReadLimits(
    input_bytes=8_000_000, expanded_bytes=32_000_000, archive_entries=1000,
    expansion_ratio=200, visited_cells=4000, image_pixels=20_000_000,
    output_bytes=2_000_000, wall_seconds=20, memory_bytes=768_000_000,
    source_tree_depth=8,
)


# the parts that hold a Word document's text: the body, the headers and footers, the notes (text boxes are inside them)
WORD_STORIES = r"document|header\d*|footer\d*|footnotes|endnotes"
# 284 (W5): the relationship parts where a hyperlink a person may click stands: the stories' and the comments'
WORD_STORY_RELS = re.compile(rf"word/_rels/(?:{WORD_STORIES}|comments)\.xml\.rels")
# 285 (the owner's decision of 2026-12-01): the relationship part of a Word document's settings, where its attached
# template (a path to the template it was made from, common in company templates) stands
WORD_SETTINGS_RELS = "word/_rels/settings.xml.rels"


class ReadFailure(ValueError):
    def __init__(self, status: str, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def limited(condition: bool, message: str) -> None:
    if condition:
        raise ReadFailure("resource_limited", "resource_limit", message)


def xml(data: bytes):
    """DTD and entity processing are never part of the input language."""
    from defusedxml import ElementTree
    return ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)


def inspect_package(data: bytes, limits: ReadLimits) -> dict[str, bytes]:
    """Inspect ZIP/XML metadata; Office interpretation remains in libraries.

    No package member is extracted to a filesystem path. Spreadsheet hyperlinks
    and external workbook references remain inert; other external parts fail closed.
    284 (W5): a Word document's hyperlinks (its body's, a header's, a footer's, a
    note's or a comment's: a web link a person may click) remain inert too, never
    followed. 285: so does its attached template, in its settings' relationships
    only (the owner's decision of 2026-12-01); any other external part of a Word
    document still fails closed.
    """
    parts = {}
    expanded = 0
    external = []
    with zipfile.ZipFile(BytesIO(data)) as package:
        entries = package.infolist()
        limited(len(entries) > limits.archive_entries, "Archive entry limit exceeded")
        for entry in entries:
            # ZipInfo normalizes backslashes on Windows and truncates NULs in
            # filename. Inspect the original directory spelling before that loss.
            name = entry.orig_filename
            path = PurePosixPath(name)
            if (not name or path.is_absolute() or ".." in path.parts or "\\" in name
                    or ":" in name or "\x00" in name or name in parts
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ReadFailure("excluded", "excluded", "Unsafe or duplicate archive member")
            if entry.flag_bits & 1:
                raise ReadFailure("password_required", "password_required", "Encrypted archive member")
            expanded += entry.file_size
            limited(expanded > limits.expanded_bytes, "Expanded archive byte limit exceeded")
            limited(entry.file_size > max(1, entry.compress_size) * limits.expansion_ratio,
                    "Archive expansion ratio limit exceeded")
            with package.open(entry) as stream:
                content = stream.read(min(entry.file_size + 1, limits.expanded_bytes + 1))
            limited(len(content) != entry.file_size, "Archive size differs from its directory")
            lower = name.lower()
            if any(term in lower for term in ("vbaproject", "/activex/", "/embeddings/")):
                raise ReadFailure("excluded", "excluded", "Active or embedded executable Office content")
            if lower.endswith((".xml", ".rels")):
                root = xml(content)
                if lower.startswith("xl/externallinks/") and any(
                        node.tag.rsplit("}", 1)[-1] in {"ddeLink", "oleLink"} for node in root.iter()):
                    raise ReadFailure("excluded", "excluded", "Active DDE or OLE workbook link")
                if lower.endswith(".rels"):
                    external.extend((lower, node.attrib.get("Type", "")) for node in root.iter()
                                    if node.attrib.get("TargetMode", "").lower() == "external")
            parts[name] = content
    relationship = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
    if "xl/workbook.xml" not in parts and any("/externallinks/" in name.lower() for name in parts):
        raise ReadFailure("excluded", "excluded", "External workbook parts require a spreadsheet container")
    for name, kind in external:
        inert = "xl/workbook.xml" in parts and (
            (name.startswith("xl/worksheets/_rels/") and kind == relationship + "hyperlink")
            or (name.startswith("xl/externallinks/_rels/") and kind == relationship + "externalLinkPath"))
        inert = inert or ("word/document.xml" in parts and WORD_STORY_RELS.fullmatch(name) is not None
                          and kind == relationship + "hyperlink")
        inert = inert or ("word/document.xml" in parts and name == WORD_SETTINGS_RELS
                          and kind == relationship + "attachedTemplate")
        if not inert:
            raise ReadFailure("excluded", "excluded", "External Office relationship is not followed")
    return parts
