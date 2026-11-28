"""The legacy project's location comes from an environment variable (040, K0)."""

import importlib

import pytest


@pytest.fixture(autouse=True)
def _restore_the_config_module():
    """A reload makes new classes and functions in `jav.core.config`; a module imported earlier still holds the old
    ones (`jav.ai.decisions` catches the old `MissingAPIKeyError`), so a later test in the same process would see the
    new error escape the old `except`. Every name goes back to the object it was before the test."""
    import jav.core.config as cfg_mod

    saved = dict(cfg_mod.__dict__)
    yield
    cfg_mod.__dict__.update(saved)


def _reload_config(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("JAV_LEGACY_ROOT", raising=False)
    else:
        monkeypatch.setenv("JAV_LEGACY_ROOT", value)
    import jav.core.config as cfg_mod
    return importlib.reload(cfg_mod)


def test_legacy_root_from_env(monkeypatch, tmp_path):
    cfg = _reload_config(monkeypatch, str(tmp_path))
    try:
        assert cfg.OLD_PROJECT_ROOT == tmp_path
        assert cfg.GOLDEN_MANIFEST == tmp_path / "flows" / "doc-extract-bare" / "golden" / "manifest.json"
    finally:
        _reload_config(monkeypatch, None)


def test_legacy_root_default(monkeypatch):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)
    cfg = _reload_config(monkeypatch, None)
    assert cfg.OLD_PROJECT_ROOT == cfg.PROJECT_ROOT.parent / "10_AIFLOW_V4"  # 076: the sibling folder
