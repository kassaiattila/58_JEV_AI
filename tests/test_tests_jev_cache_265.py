"""265 (code review X-28): a test never reads or writes the real JEV cache.

The JEV cache (`runs/cache/`) holds JEV's answers about real documents. The OCR cache was redirected for every test
(160), the JEV cache was not: an adapter made without a folder took the real one, fixed when the module was loaded,
and the tests left hundreds of files in it. The adapter now reads the folder when it is made, and every test gets an
empty temporary one (`tests/conftest.py`). No AI.
"""

from __future__ import annotations

from jav.ai.jev import JevAdapter
from jav.core.config import RUNS_DIR


def test_an_adapter_made_in_a_test_uses_a_temporary_cache() -> None:
    adapter = JevAdapter(client=object())  # type: ignore[arg-type] (never called)
    assert adapter.cache_dir != RUNS_DIR / "cache" and "jev-cache" in adapter.cache_dir.name


def test_a_test_that_undoes_its_patches_keeps_the_temporary_cache(monkeypatch) -> None:
    """288 (review): a test's `monkeypatch.undo()` takes away what that patcher set, never the cache's own patch: one
    test emptied the real cache that way."""
    from jav.ai import jev, jev_version
    from jav.core import config

    monkeypatch.setattr(config, "RUNS_DIR", RUNS_DIR)  # something to undo
    monkeypatch.undo()
    for module in (jev, jev_version, config):
        assert module.CACHE_DIR != RUNS_DIR / "cache" and "jev-cache" in module.CACHE_DIR.name


def test_a_test_that_undoes_its_patches_keeps_the_temporary_store(monkeypatch) -> None:
    """289: the default store's patch is its own too: a test's `monkeypatch.undo()` never points the code at the real
    store (`store/jav.sqlite`), where the overall budget's account would record the test's calls."""
    from jav.core import config, store

    temporary = store.STORE_PATH
    monkeypatch.setattr(store, "STORE_PATH", temporary.parent / "other.sqlite")
    monkeypatch.undo()
    assert store.STORE_PATH == temporary and store.STORE_PATH != config.DATA_ROOT / "store" / "jav.sqlite"

