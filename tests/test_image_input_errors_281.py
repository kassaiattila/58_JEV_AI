"""281 (the gate calibration): every error of decoding an image comes out of the image reader as `ImageUnreadable`.

Plain-language summary: the worker fails an item at once, without a retry, only when the image reader names the error
`ImageUnreadable`; any other error is retried, which only repeats the same failure. Before this, a picture declared
larger than Pillow's decompression-bomb limit, a later TIFF page whose pixels or whose directory are cut off, a broken
PNG chunk and a JPEG whose camera data is damaged came out under Pillow's own error names. Each case is checked through
every entry point of `jav/documents/image_input.py`: `page_count`, `pdf_bytes` and `pdf_for` (the one the worker uses);
the worker's own outcome and the item result page are checked end to end. Our own errors keep their names. Synthetic
images only, made with Pillow here; no OCR language data, no paid call.
"""

from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path

import pytest
from PIL import Image

from jav.app import corrections, work_runs
from jav.core import store
from jav.documents import image_input
from jav.documents import page_image
from jav.runtime import worker
from tests.test_image_input_279 import _bytes
from tests.test_page_image_tiff_281 import _tiff_item

# Pillow warns when it reads the directory cut off on purpose below, before it raises the error checked here
pytestmark = pytest.mark.filterwarnings("ignore:Corrupt EXIF data:UserWarning")

ENTRY_POINTS = ("page_count", "pdf_bytes", "pdf_for")
_COMPRESSION = 259  # the TIFF tag of a directory's compression code
_UNKNOWN_COMPRESSION = 0x7777  # a compression code Pillow does not know


def _tiff(*frames: Image.Image) -> bytes:
    """An uncompressed TIFF whose frames are `frames`: each frame's directory is followed by its raw pixels, so the last
    frame's pixels end the file."""
    return _bytes(frames[0], "TIFF", save_all=True, append_images=list(frames[1:]))


def _two_frame_tiff() -> bytes:
    return _tiff(Image.new("RGB", (40, 20), "white"), Image.new("L", (40, 40), "white"))


def _first_frame_is_whole(data: bytes) -> bytes:
    first = Image.open(io.BytesIO(data))
    first.load()  # the first frame opens and decodes: only a later one is broken
    return data


def _directories(tiff: bytes) -> list[int]:
    """Where a classic TIFF's image directories start, in order."""
    order = "<" if tiff[:2] == b"II" else ">"
    (offset,) = struct.unpack(order + "I", tiff[4:8])
    found = []
    while offset:
        found.append(offset)
        (count,) = struct.unpack(order + "H", tiff[offset:offset + 2])
        (offset,) = struct.unpack(order + "I", tiff[offset + 2 + 12 * count:offset + 6 + 12 * count])
    return found


def _later_frame_pixels_cut_off() -> bytes:
    whole = _two_frame_tiff()
    return _first_frame_is_whole(whole[: len(whole) - 800])  # half of the second frame's 1600 raw bytes, which end the file


def _later_frame_directory_cut_off() -> bytes:
    """The second frame's directory ends after its first entry (the width): Pillow 13 finds no height when it moves to
    that frame and raises `TypeError` ("Missing dimensions")."""
    whole = _two_frame_tiff()
    second = _directories(whole)[1]
    return _first_frame_is_whole(whole[: second + 2 + 12])


def _later_frame_of_an_unknown_compression() -> bytes:
    """The second frame's directory names a compression code Pillow does not know: it raises `KeyError` when it moves
    to that frame."""
    data = bytearray(_two_frame_tiff())
    order = "<" if data[:2] == b"II" else ">"
    second = _directories(bytes(data))[1]
    (count,) = struct.unpack(order + "H", data[second:second + 2])
    entries = [second + 2 + 12 * i for i in range(count)]
    [entry] = [e for e in entries if struct.unpack(order + "H", data[e:e + 2])[0] == _COMPRESSION]
    data[entry + 8:entry + 10] = struct.pack(order + "H", _UNKNOWN_COMPRESSION)  # a SHORT value sits in the entry itself
    return _first_frame_is_whole(bytes(data))


LATER_FRAME_BREAKAGES = {
    "pixels_cut_off": (_later_frame_pixels_cut_off, r"OSError: image file is truncated"),
    "directory_cut_off": (_later_frame_directory_cut_off, r"TypeError: Missing dimensions$"),
    "unknown_compression": (_later_frame_of_an_unknown_compression, rf"KeyError: {_UNKNOWN_COMPRESSION}$"),
}


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png_with_a_broken_chunk() -> bytes:
    """A PNG whose pixel data is split over two chunks, the second with a damaged chunk name: Pillow opens it, then
    raises `SyntaxError` while it decodes the pixels."""
    png = _bytes(Image.frombytes("L", (64, 64), bytes(range(256)) * 16), "PNG")
    head: list[bytes] = []
    tail: list[bytes] = []
    pixels = b""
    pos = 8
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos:pos + 4])
        kind, chunk = png[pos + 4:pos + 8], png[pos:pos + 12 + length]
        if kind == b"IDAT":
            pixels += png[pos + 8:pos + 8 + length]
        else:
            (tail if pixels else head).append(chunk)
        pos += 12 + length
    half = len(pixels) // 2
    return png[:8] + b"".join(head) + _chunk(b"IDAT", pixels[:half]) + _chunk(b"!!!!", pixels[half:]) + b"".join(tail)


def _jpeg_with_damaged_camera_data() -> bytes:
    """A JPEG that opens and decodes whole, but whose camera data (EXIF) is no TIFF block: Pillow raises `SyntaxError`
    only when the reader asks for the orientation mark, after `load()`. The resolution is given, so the JPEG reader
    does not look for it in the camera data while it opens (where Pillow swallows the error)."""
    data = _bytes(Image.new("RGB", (8, 8), "white"), "JPEG", dpi=(300, 300), exif=b"Exif" + bytes(2) + b"not a tiff")
    return _first_frame_is_whole(data)


def _read(entry: str, data: bytes, tmp_path: Path):
    """`data` through one entry point of the image reader; `pdf_for` is the one the worker uses."""
    if entry == "pdf_for":
        image = tmp_path / "source-image"
        image.write_bytes(data)
        with store.use_store(tmp_path / "store" / "w.sqlite"):
            return image_input.pdf_for(image, "b" * 64)
    return getattr(image_input, entry)(data)


# --- each entry point ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("breakage", LATER_FRAME_BREAKAGES)
def test_a_later_tiff_frame_that_cannot_be_read_is_unreadable(entry, breakage, tmp_path):
    make, cause = LATER_FRAME_BREAKAGES[breakage]
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: " + cause):
        _read(entry, make(), tmp_path)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("where", ["first_image", "later_frame"])
def test_a_decompression_bomb_is_unreadable(entry, where, tmp_path, monkeypatch):
    if where == "first_image":
        data = _bytes(Image.new("L", (30, 30), "white"), "PNG")  # 900 pixels: refused when it is opened
    else:
        data = _tiff(Image.new("L", (10, 10), "white"), Image.new("L", (40, 40), "white"))  # 100, then 1600 pixels
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # Pillow refuses over twice this, and only warns up to it
    with pytest.raises(image_input.ImageUnreadable,
                       match=r"^not a readable image: DecompressionBombError: Image size \(\d+ pixels\) exceeds"):
        _read(entry, data, tmp_path)


def _apng_declaring_more_frames_than_it_holds() -> bytes:
    """An animated PNG of two frames whose animation control chunk (acTL) declares three; its checksum is rewritten, so
    the chunk itself is valid."""
    data = _bytes(Image.new("L", (8, 8), "white"), "PNG", save_all=True, append_images=[Image.new("L", (8, 8), "black")])
    at = data.index(b"acTL")
    length = struct.unpack(">I", data[at - 4:at])[0]
    body = struct.pack(">I", 3) + data[at + 8:at + 4 + length]  # num_frames 3; num_plays as it was
    assert struct.unpack(">I", data[at + 4:at + 8])[0] == 2
    return data[:at - 4] + _chunk(b"acTL", body) + data[at + 4 + length + 4:]


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_an_animated_png_with_fewer_frames_than_it_declares_is_unreadable(entry, tmp_path):
    """281: a real animated PNG at every entry point, beside the stand-in of `_to_frame`'s rule: the frame it declares
    and does not hold makes the image unreadable. Pillow 13 raises `OSError` ("Truncated File Read") while it looks
    for that frame, not the `EOFError` the stand-in raises, so the stand-in keeps that branch covered."""
    data = _apng_declaring_more_frames_than_it_holds()
    assert Image.open(io.BytesIO(data)).n_frames == 3
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: "):
        _read(entry, data, tmp_path)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_broken_png_chunk_is_unreadable(entry, tmp_path):
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: SyntaxError: broken PNG file"):
        _read(entry, _png_with_a_broken_chunk(), tmp_path)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_jpeg_whose_camera_data_is_damaged_is_unreadable(entry, tmp_path):
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: SyntaxError: not a TIFF file"):
        _read(entry, _jpeg_with_damaged_camera_data(), tmp_path)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_jpeg_that_cannot_be_turned_upright_is_unreadable(entry, tmp_path, monkeypatch):
    """The lead's completion (the K1 gate): turning a JPEG upright by its orientation mark is Pillow's own step too (it
    rewrites the camera data); an error there comes out as `ImageUnreadable`, not under Pillow's name."""
    from PIL import ImageOps

    exif = Image.Exif()
    exif[0x0112] = 6  # turned on its side: the reader turns it upright
    data = _bytes(Image.new("RGB", (12, 8), "white"), "JPEG", exif=exif.tobytes())

    def fails(img, *args, **kwargs):
        raise struct.error("unpack requires a buffer of 4 bytes")

    monkeypatch.setattr(ImageOps, "exif_transpose", fails)
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: struct\.error: unpack requires"):
        _read(entry, data, tmp_path)


def _psd_without_layers(width: int = 2, height: int = 2) -> bytes:
    """A flattened PSD, written by hand (Pillow cannot save one): no layer section, so it declares 0 layers, and its
    one picture is the composite image."""
    header = b"8BPS" + struct.pack(">H", 1) + bytes(6) + struct.pack(">HIIHH", 3, height, width, 8, 3)  # RGB, 8 bits
    sections = struct.pack(">III", 0, 0, 0)  # no colour mode data, no image resources, no layer and mask information
    return header + sections + struct.pack(">H", 0) + bytes([200]) * (3 * width * height)  # raw composite pixels


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_flattened_psd_still_reads_as_one_page(entry, tmp_path):
    """The lead's completion (the K1 gate, failures): a flattened PSD declares 0 layers, and Pillow ends its frames with
    `EOFError` after the composite page; that end is no error (it read as one page before K1)."""
    found = _read(entry, _psd_without_layers(), tmp_path)
    if entry == "page_count":
        assert found == 1
    else:
        pdf = found if entry == "pdf_bytes" else found.read_bytes()
        assert pdf.startswith(b"%PDF-1.4") and pdf.count(b"/Type /Page ") == 1


@pytest.mark.parametrize("error", [IndexError("tuple index out of range"), struct.error("unpack requires a buffer"),
                                   ValueError("tile cannot extend outside image")],
                         ids=["index_error", "struct_error", "value_error"])
def test_every_kind_of_decoding_error_is_named_by_its_kind(error):
    """Each kind of error Pillow raises while it moves to a frame or loads it is converted, under its own name
    (`struct.error` by that name, not by its bare class name `error`)."""
    expected = "struct.error" if isinstance(error, struct.error) else type(error).__name__
    with pytest.raises(image_input.ImageUnreadable, match=rf"^not a readable image: {expected}: ") as caught:
        with image_input._decoding():
            raise error
    assert caught.value.__cause__ is error


def test_no_image_at_all_is_unreadable_without_naming_the_reader_s_buffer():
    """Pillow's message for bytes it cannot identify only names our in-memory buffer (with its address), so it is left
    out."""
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: UnidentifiedImageError$"):
        image_input.page_count(b"not an image at all")


def test_the_cause_is_kept_on_one_short_line():
    with pytest.raises(image_input.ImageUnreadable) as caught:
        with image_input._decoding():
            raise OSError("first line\n  second line " + "x" * 300)
    text = str(caught.value)
    assert text.startswith("not a readable image: OSError: first line second line x")
    assert "\n" not in text and text.endswith("…")
    assert len(text) == len("not a readable image: ") + 120
    assert isinstance(caught.value.__cause__, OSError)  # the original error stays attached


class _EndsEarly:
    """An image that declares `declared` frames (none when None), counted from `first` as Pillow's own iterator counts
    them, while Pillow's end of frames (`EOFError`) comes at frame `ends`."""

    def __init__(self, declared: int | None, ends: int, first: int | None = None) -> None:
        if declared is not None:
            self.n_frames = declared
        if first is not None:
            self._min_frame = first
        self.ends, self.asked = ends, []

    def seek(self, frame: int) -> None:
        self.asked.append(frame)
        if frame >= self.ends:
            raise EOFError("no more images in file")


def test_the_end_of_frames_is_the_end_only_where_the_image_says_so():
    assert image_input._to_frame(_EndsEarly(declared=2, ends=2), 1) is True
    assert image_input._to_frame(_EndsEarly(declared=2, ends=2), 2) is False
    assert image_input._to_frame(_EndsEarly(declared=0, ends=1), 1) is False  # past the count: a flattened PSD
    with pytest.raises(image_input.ImageUnreadable, match=r"^not a readable image: EOFError: no more images in file$"):
        image_input._to_frame(_EndsEarly(declared=3, ends=2), 2)


def test_the_frames_are_counted_from_where_the_image_starts_them():
    counted = _EndsEarly(declared=2, ends=3, first=1)  # a PSD's layers start at frame 1
    assert image_input._to_frame(counted, 0) is True and image_input._to_frame(counted, 1) is True
    assert image_input._to_frame(counted, 2) is False and counted.asked == [1, 2, 3]
    plain = _EndsEarly(declared=None, ends=1)  # no frame count of its own: one frame
    assert image_input._to_frame(plain, 0) is True and image_input._to_frame(plain, 1) is False


def test_the_frame_limit_keeps_its_own_message(monkeypatch):
    monkeypatch.setattr(image_input, "_max_pages", lambda: 1)
    with pytest.raises(image_input.ImageUnreadable, match=r"^the image has more than 1 frames$"):
        image_input.pdf_bytes(_two_frame_tiff())


@pytest.mark.parametrize("image", ["png", "tiff"])
def test_an_error_of_our_own_keeps_its_name(image, monkeypatch):
    """Only Pillow's own steps (opening, loading, the camera data, moving to a frame) are converted: an error in our
    page building is a programming error, and must not be hidden as an unreadable image."""
    def broken(img):
        raise TypeError("a bug of ours")

    monkeypatch.setattr(image_input, "_flat", broken)
    data = _bytes(Image.new("RGBA", (8, 8)), "PNG") if image == "png" else _two_frame_tiff()
    with pytest.raises(TypeError, match="a bug of ours"):
        image_input.pdf_bytes(data)


def test_a_valid_image_still_reads_through_every_entry_point(tmp_path):
    whole = _two_frame_tiff()
    assert _read("page_count", whole, tmp_path) == 2
    pdf = _read("pdf_bytes", whole, tmp_path)
    assert pdf.startswith(b"%PDF-1.4") and pdf.count(b"/Type /Page ") == 2
    assert _read("pdf_for", whole, tmp_path).read_bytes() == pdf
    assert image_input.page_count(_bytes(Image.new("L", (8, 8), "white"), "PNG")) == 1


# --- end to end: the item result page and the worker --------------------------------------------------------------------


@pytest.mark.parametrize("breakage", LATER_FRAME_BREAKAGES)
def test_the_result_of_an_item_whose_tiff_has_a_broken_later_page_has_no_page_count(breakage, tmp_path):
    """As for a TIFF that is no image at all (`tests/test_page_image_tiff_281.py`): the page count is left empty
    instead of failing the whole result page."""
    make, _cause = LATER_FRAME_BREAKAGES[breakage]
    with store.use_store(tmp_path / "w.sqlite"):
        run_id, item = _tiff_item(tmp_path / "scans", make())
        view = corrections.item_result(run_id, item["item_id"])
    assert view["page_count"] is None and view["kind"] == "document"


@pytest.mark.parametrize("breakage", LATER_FRAME_BREAKAGES)
def test_a_page_of_a_tiff_with_a_broken_later_page_cannot_be_drawn_and_says_so(breakage, tmp_path):
    """The page route draws the page through `page_image.render`, which explains an unreadable image (`BadPage`, the
    service's 422 with its reason) instead of letting Pillow's own error through."""
    make, _cause = LATER_FRAME_BREAKAGES[breakage]
    path = tmp_path / "scan.tif"
    path.write_bytes(make())
    with pytest.raises(page_image.BadPage, match="This image cannot be read"):
        page_image.render(path, 1)


@pytest.mark.parametrize("breakage", ["pixels_cut_off", "directory_cut_off"])
def test_the_worker_fails_a_tiff_with_a_broken_later_page_without_a_retry(breakage, tmp_path):
    """279/281: a retry would decode the same bytes again, so the item is dead after its first attempt, with the named
    error (`tests/test_runtime_worker.py` checks the same for a document over a reader limit)."""
    make, _cause = LATER_FRAME_BREAKAGES[breakage]
    with store.use_store(tmp_path / "w.sqlite"):
        run_id, _item = _tiff_item(tmp_path / "scans", make())
        info = worker.run_worker(once=True)
        [item] = work_runs.get_run(run_id)["items"]
    assert info["results"] == {"dead": 1}
    assert item["status"] == "failed" and item["error"].startswith("ImageUnreadable: not a readable image: ")
