"""The one fingerprint of a file's content (194, plan G-tidy R3).

Plain-language summary: a document, a frozen source copy, a backup file and an OCR cache entry are each known by the
SHA-256 digest of their bytes. The modules used to carry their own copy of the few lines that compute it; now they
read this one, under their own name (`from jav.core.digest import file_sha256 as sha256_file`). The file is read in
chunks, so a large document is never held in memory whole. 286: a text's fingerprint (its UTF-8 bytes' digest) is here
too, for the places that know a text by it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

CHUNK = 1 << 20


def file_sha256(path: str | Path) -> str:
    """The hex SHA-256 digest of the file's bytes."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def text_sha256(text: str) -> str:
    """286: the hex SHA-256 digest of the text's UTF-8 bytes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def name_tag(name: str) -> str:
    """287 (T-futasazonosito-fajlnev-286): a short, stable tag of a name (a document's file name, a message's id) for a
    run id: the same name gives the same tag, and the name itself never reaches a command's output or the call log."""
    return text_sha256(name)[:12]


__all__ = ["CHUNK", "file_sha256", "name_tag", "text_sha256"]
