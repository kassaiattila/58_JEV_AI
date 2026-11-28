"""281, D2 (backlog Q-rovid-utvonal): the native artifact path guard and the way the store is reached.

A store folder reached through a Windows short (8.3) name or through a directory link is the same folder, so its
native artifacts are accepted; a link inside `native/` that leads out of the store is still refused. Synthetic data
only; the links are directory junctions on Windows (no admin rights needed) and symbolic links elsewhere.
"""
import os
from pathlib import Path
import sys

import pytest

from jav.core import store
from jav.documents import native_results
from tests.native_fixtures_109 import runtime_source


def _short_name(path: Path) -> Path | None:
    """The short (8.3) form of an existing folder, or None when it has none (off Windows, or 8.3 names are off)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_short = kernel32.GetShortPathNameW
    get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get_short.restype = wintypes.DWORD
    size = get_short(str(path), None, 0)
    if not size:
        return None
    buffer = ctypes.create_unicode_buffer(size)
    if not get_short(str(path), buffer, size):
        return None
    short = Path(buffer.value)
    return None if os.path.normcase(str(short)) == os.path.normcase(str(path)) else short


@pytest.fixture
def link():
    """Make a directory link (`link(target, at)`) and remove the links, never their targets, afterwards."""
    made: list[Path] = []

    def make(target: Path, at: Path) -> Path:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(at))
        else:
            os.symlink(target, at, target_is_directory=True)
        made.append(at)
        return at

    yield make
    for at in reversed(made):
        if sys.platform == "win32":
            os.rmdir(at)
        else:
            os.unlink(at)


_LONG_STORE = "native store with a long folder name"


def _store_folder(tmp_path: Path, reached: str) -> Path:
    folder = tmp_path / _LONG_STORE
    folder.mkdir()
    if reached == "directly":
        return folder
    short = _short_name(folder)
    if short is None:
        pytest.skip("the folder has no short (8.3) name here (off Windows, or 8.3 names are off on this volume)")
    return short


def _source_folder(tmp_path: Path) -> Path:
    """The frozen source file lives in a plain folder: only the store is reached another way (the reader's own input
    guard is not this slice's subject)."""
    folder = tmp_path / "source"
    folder.mkdir()
    return folder


def test_store_reached_through_a_short_name_accepts_its_native_artifacts(tmp_path, monkeypatch):
    folder = _store_folder(tmp_path, "through a short name")
    with store.use_store(folder / "native.sqlite"):
        _, ref = runtime_source(_source_folder(tmp_path), monkeypatch)
        delivery = native_results.load_reading(ref.reading_id)
    assert delivery.bundle.digest() == ref.bundle_sha256
    assert (tmp_path / _LONG_STORE / ref.artifact_relpath / "bundle.json").is_file()


def test_store_reached_through_a_directory_link_accepts_its_native_artifacts(tmp_path, monkeypatch, link):
    real = tmp_path / "real store"
    real.mkdir()
    linked = link(real, tmp_path / "linked store")
    with store.use_store(linked / "native.sqlite"):
        _, ref = runtime_source(_source_folder(tmp_path), monkeypatch)
        delivery = native_results.load_reading(ref.reading_id)
    assert delivery.bundle.digest() == ref.bundle_sha256
    assert (real / ref.artifact_relpath / "bundle.json").is_file()


@pytest.mark.parametrize("reached", ["directly", "through a short name"])
def test_link_inside_native_leading_out_of_the_store_is_still_refused(tmp_path, monkeypatch, link, reached):
    folder = _store_folder(tmp_path, reached)
    outside = tmp_path / "outside the store"
    outside.mkdir()
    (folder / "native").mkdir()
    link(outside, folder / "native" / "readings")
    with store.use_store(folder / "native.sqlite"):
        with pytest.raises(native_results.NativeIntegrityError, match="Redirected native artifact path"):
            runtime_source(_source_folder(tmp_path), monkeypatch)
    assert not any(outside.iterdir())
