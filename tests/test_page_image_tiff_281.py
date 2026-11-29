"""kalib-281 (T1): an item whose source is an unreadable TIFF still has a result page, as one with a damaged PDF has.

The page count of a TIFF whose bytes are no image is the named `image_input.ImageUnreadable`; the item result falls
back to no page count for it (the word layer's count is used), instead of letting the error through to the service,
which would answer 422 for the item view, its words, the correction save and the whole run's results. Drawing a page
of such a TIFF is `page_image.BadPage`. Synthetic bytes only: no OCR language data, no paid call.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jav.app import corrections, work, work_recipes, work_runs
from jav.core import store
from jav.documents import image_input, page_image
from tests.test_image_input_279 import _bytes, _image
from tests.test_runtime_worker import _start

NO_IMAGE = b"not an image at all"


def _tiff(frames: int) -> bytes:
    """A tiny, intact TIFF of `frames` frames."""
    first, *rest = [_image(size=(60, 40)) for _ in range(frames)]
    return _bytes(first, "TIFF", save_all=True, append_images=rest)


def _tiff_item(folder: Path, content: bytes) -> tuple[str, dict]:
    """A run of a work package holding only `folder/scan.tif` with `content`, started as `tests/test_runtime_worker.py`
    starts one. The worker does not run: the item result reads the page count from the source itself."""
    folder.mkdir()
    (folder / "scan.tif").write_bytes(content)
    wp = work.create_from_folder(folder, name="Scans")
    work_recipes.assign_recipe(wp["id"], "processing", params={"arm": "S"}, expected_revision=0, actor="t")
    run_id = _start(wp["id"])
    [item] = work_runs.get_run(run_id)["input"]["items"]
    assert work.source_file(item).suffix == ".tif"  # the TIFF route is the one taken
    return run_id, item


@pytest.mark.parametrize("case", ["no image", "over the frame limit"])
def test_the_result_of_an_item_whose_tiff_is_no_image_has_no_page_count(tmp_path, monkeypatch, case):
    """As for a damaged PDF (`tests/test_runtime_worker.py`): the page count is left empty instead of failing the whole
    result page. The image reader's frame limit is the same named error, so it falls back too."""
    content = NO_IMAGE
    if case == "over the frame limit":
        content = _tiff(2)
        monkeypatch.setattr(image_input, "_max_pages", lambda: 1)
    with store.use_store(tmp_path / "w.sqlite"):
        run_id, item = _tiff_item(tmp_path / "scans", content)
        view = corrections.item_result(run_id, item["item_id"])
    assert view["page_count"] is None and view["kind"] == "document"


def test_the_result_of_an_item_whose_tiff_is_intact_keeps_its_page_count(tmp_path):
    with store.use_store(tmp_path / "w.sqlite"):
        run_id, item = _tiff_item(tmp_path / "scans", _tiff(2))
        view = corrections.item_result(run_id, item["item_id"])
    assert view["page_count"] == 2 and view["kind"] == "document"


def test_a_tiff_that_is_no_image_has_no_page_count_and_no_page_to_draw(tmp_path):
    path = tmp_path / "scan.tif"
    path.write_bytes(NO_IMAGE)
    with pytest.raises(image_input.ImageUnreadable, match="not a readable image"):
        page_image.page_count(path)
    with pytest.raises(page_image.BadPage, match="This image cannot be read"):
        page_image.render(path, 1)
    with pytest.raises(page_image.BadPage, match="This image cannot be read"):
        page_image.render(path, 1, data=NO_IMAGE)  # the service's page route passes the verified bytes
