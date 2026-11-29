"""281, R1 (backlog Q-rovid-utvonal-bemenet): the reader's input guard and the way a file's folder is reached.

A file in a folder reached through a Windows short (8.3) name or a directory junction is the same file, so the input
guard (`bounded_file`) reads it, and a folder selection reached that way is walked into its subfolders. A link at the
file itself, a last component that resolves elsewhere, a folder swapped while the file is opened and a file over the
byte limit are still refused. Synthetic bytes only: no OCR language data, no paid call. The junctions are made with
Python itself (no admin rights needed), so those cases run on Windows only.
"""
import os
from pathlib import Path
import sys

import pytest

from jav.documents.readers.limits import ReadFailure
from jav.documents.readers.pipeline import bounded_file, read_files
from tests.test_native_short_path_281 import _short_name, link  # noqa: F401 - `link` is a fixture

windows = pytest.mark.skipif(sys.platform != "win32", reason="directory junctions and the opened-handle check")

DATA = b"Synthetic source bytes for the reader's input guard"
REDIRECTED = "Symbolic links and redirected input paths are excluded"


def _folder(tmp_path: Path, name: str = "real folder") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "source.txt").write_bytes(DATA)
    return folder


def _reached(folder: Path, reached: str, make_link) -> Path:
    return folder if reached == "directly" else make_link(folder, folder.with_name("linked " + folder.name))


@windows
def test_file_in_a_folder_reached_through_a_junction_is_read(tmp_path, link):  # noqa: F811
    linked = link(_folder(tmp_path), tmp_path / "linked folder")
    assert bounded_file(linked / "source.txt", len(DATA)) == DATA


@windows
def test_file_in_a_folder_reached_through_a_short_name_is_read(tmp_path):
    short = _short_name(_folder(tmp_path, "reader folder with a long name"))
    if short is None:
        pytest.skip("the folder has no short (8.3) name here (8.3 names are off on this volume)")
    assert bounded_file(short / "source.txt", len(DATA)) == DATA


@pytest.mark.parametrize("reached", ["directly", pytest.param("through a junction", marks=windows)])
def test_file_that_is_itself_a_symbolic_link_is_still_refused(tmp_path, link, reached):  # noqa: F811
    outside = _folder(tmp_path, "outside")
    folder = tmp_path / "incoming"
    folder.mkdir()
    try:
        (folder / "link.txt").symlink_to(outside / "source.txt")
    except OSError:
        pytest.skip("this host does not allow creating a synthetic symbolic link")
    with pytest.raises(ReadFailure, match=REDIRECTED) as refused:
        bounded_file(_reached(folder, reached, link) / "link.txt", len(DATA))
    assert refused.value.code == "excluded"


@windows
@pytest.mark.parametrize("reached", ["directly", "through a junction"])
@pytest.mark.parametrize("last", ["a junction", "a parent step"])
def test_last_component_that_resolves_elsewhere_is_still_refused(tmp_path, link, reached, last):  # noqa: F811
    outside = _folder(tmp_path, "outside")
    folder = tmp_path / "incoming"
    (folder / "nested").mkdir(parents=True)
    link(outside, folder / "redirected")
    proposed = _reached(folder, reached, link) / ("redirected" if last == "a junction" else "nested/..")
    with pytest.raises(ReadFailure, match=REDIRECTED) as refused:
        bounded_file(proposed, 1_000)
    assert refused.value.code == "excluded"


@pytest.mark.parametrize("reached", ["directly", pytest.param("through a junction", marks=windows)])
def test_parent_step_before_the_last_component_is_refused(tmp_path, link, reached):  # noqa: F811
    """281 (the R1 gate): resolving only the parent folder would read `incoming/nested/../source.txt` as
    `incoming/source.txt`; the guard refused every parent step before R1 and still does."""
    folder = _folder(tmp_path, "incoming")
    (folder / "nested").mkdir()
    with pytest.raises(ReadFailure, match=REDIRECTED) as refused:
        bounded_file(_reached(folder, reached, link) / "nested" / ".." / "source.txt", len(DATA))
    assert refused.value.code == "excluded"


@windows
def test_walked_subfolder_swapped_for_a_link_before_its_file_is_read_is_refused(tmp_path, monkeypatch):
    """281 (the R1 gate): the walk refuses a linked subfolder when it lists the files, but they are read later; a
    subfolder swapped for a junction in between must not lead the read outside the selected folder."""
    import _winapi

    from jav.documents.readers import pipeline

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "inner.txt").write_bytes(b"Synthetic bytes outside the selection")
    folder = _folder(tmp_path, "incoming")
    (folder / "sub").mkdir()
    (folder / "sub" / "inner.txt").write_bytes(b"Synthetic bytes inside the selection")
    listed, swapped = pipeline.implementation_version, []

    def swap_after_the_walk():  # read_files asks for the version after the walk and before the first read
        if not swapped:
            os.rename(folder / "sub", folder / "sub moved away")
            _winapi.CreateJunction(str(outside), str(folder / "sub"))
            swapped.append(True)
        return listed()

    monkeypatch.setattr(pipeline, "implementation_version", swap_after_the_walk)
    delivery = read_files([folder])
    acquired = {o.original_name: o.acquisition for o in delivery.bundle.manifest.occurrences}
    assert swapped and acquired == {"source.txt": "received", "inner.txt": "excluded"}
    assert b"Synthetic bytes outside the selection" not in delivery.objects.values()


def _saved_reading(tmp_path: Path) -> Path:
    saved = tmp_path / "store" / "reading"
    saved.parent.mkdir()
    read_files([_folder(tmp_path, "incoming") / "source.txt"]).save(saved)
    return saved


@windows
def test_a_saved_reading_under_a_linked_store_still_loads(tmp_path, link):  # noqa: F811
    from jav.documents.readers.pipeline import Delivery

    saved = _saved_reading(tmp_path)
    linked = link(saved.parent, tmp_path / "linked store")
    assert DATA in Delivery.load(linked / saved.name).objects.values()


@windows
@pytest.mark.parametrize("subfolder", ["objects", "evidence", "texts"])  # 281: every subfolder this reading fills
def test_a_saved_readings_subfolder_that_is_a_link_is_refused(tmp_path, link, subfolder):  # noqa: F811
    """281 (the stage gate): a folder above the reading may be reached through a link, but the reading's own
    subfolders must lie inside it, as the guard required before R1 (the digests alone would bind the bytes)."""
    from jav.documents.readers.pipeline import Delivery

    saved = _saved_reading(tmp_path)
    assert any((saved / subfolder).iterdir())  # the load reads a file from it
    os.rename(saved / subfolder, tmp_path / f"{subfolder} elsewhere")
    link(tmp_path / f"{subfolder} elsewhere", saved / subfolder)
    with pytest.raises(ReadFailure, match="Input lies outside the folder it must stay in"):
        Delivery.load(saved)


@windows
def test_folder_swapped_while_the_file_is_opened_is_still_refused(tmp_path, link, monkeypatch):  # noqa: F811
    import _winapi

    second = _folder(tmp_path, "second folder")
    linked = link(_folder(tmp_path, "first folder"), tmp_path / "linked folder")
    opened, swapped = Path.open, []

    def swap_then_open(self, *args, **kwargs):
        if not swapped:
            os.rmdir(linked)
            _winapi.CreateJunction(str(second), str(linked))
            swapped.append(linked)
        return opened(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", swap_then_open)
    with pytest.raises(ReadFailure, match="Opened input path changed during acquisition"):
        bounded_file(linked / "source.txt", len(DATA))
    assert swapped


@pytest.mark.parametrize("reached", ["directly", pytest.param("through a junction", marks=windows)])
def test_file_over_the_byte_limit_is_still_refused(tmp_path, link, reached):  # noqa: F811
    folder = _reached(_folder(tmp_path), reached, link)
    with pytest.raises(ReadFailure, match="Input byte limit exceeded") as refused:
        bounded_file(folder / "source.txt", len(DATA) - 1)
    assert refused.value.status == "resource_limited"


@windows
def test_folder_selection_reached_through_a_junction_is_walked_into_its_subfolders(tmp_path, link):  # noqa: F811
    folder = _folder(tmp_path)
    (folder / "nested").mkdir()
    (folder / "nested" / "inner.txt").write_bytes(b"Synthetic nested bytes")
    delivery = read_files([link(folder, tmp_path / "linked folder")])
    acquired = {o.original_name: o.acquisition for o in delivery.bundle.manifest.occurrences}
    assert acquired == {"source.txt": "received", "inner.txt": "received"}


@windows
def test_junction_inside_a_walked_folder_is_still_not_followed(tmp_path, link):  # noqa: F811
    outside = _folder(tmp_path, "outside")
    folder = tmp_path / "incoming"
    folder.mkdir()
    link(outside, folder / "redirected")
    delivery = read_files([link(folder, tmp_path / "linked incoming")])
    occurrences = delivery.bundle.manifest.occurrences
    assert [(o.original_name, o.acquisition) for o in occurrences] == [("redirected", "excluded")]
    assert not delivery.bundle.manifest.objects
