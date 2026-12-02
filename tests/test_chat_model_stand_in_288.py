"""288 (S1): the GPT model's one exchangeable place (`config.use_chat_model`): every GPT call in the process gets the
stand-in while it is in use, the kept agents included, and the configured model again after it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic_ai.models.function import FunctionModel

from jav.core import config
from jav.domains.email import email_tasks

ROOT = Path(__file__).resolve().parents[1]


def _stand_in() -> FunctionModel:
    return FunctionModel(lambda messages, info: None, model_name="stand-in")


def test_every_gpt_call_gets_the_stand_in_while_it_is_in_use(monkeypatch) -> None:
    monkeypatch.setattr(config, "get_openai_key", lambda: "sk-invented")
    with config.use_chat_model(_stand_in):
        assert config.openai_chat_model().model_name == "stand-in"
    assert type(config.openai_chat_model()).__name__ == "OpenAIChatModel"


def test_one_stand_in_at_a_time_and_none_left_after_an_error() -> None:
    with pytest.raises(ZeroDivisionError):
        with config.use_chat_model(_stand_in):
            with pytest.raises(RuntimeError, match="already in use"):
                with config.use_chat_model(_stand_in):
                    pass
            assert config.openai_chat_model().model_name == "stand-in"  # the first one stays
            raise ZeroDivisionError
    assert config._chat_model_stand_in is None


def test_a_kept_agent_is_built_again_on_the_stand_in_and_after_it(monkeypatch) -> None:
    monkeypatch.setattr(config, "get_openai_key", lambda: "sk-invented")
    email_tasks.get_agent.cache_clear()
    real = email_tasks.get_agent()
    with config.use_chat_model(_stand_in):
        assert email_tasks.get_agent() is not real
        assert email_tasks.get_agent().model.wrapped.model_name == "stand-in"
    assert email_tasks.get_agent().model.wrapped.model_name != "stand-in"


def test_every_kept_agent_names_its_clearer() -> None:
    """A module that builds an agent on `openai_chat_model()` inside a cached function registers the cache's clearer,
    so the stand-in reaches it (otherwise the estimate's process would keep a real model there)."""
    missing = []
    for path in sorted((ROOT / "jav").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "openai_chat_model()" not in text or path.name == "config.py":
            continue
        if re.search(r"@(functools\.)?(lru_)?cache\b", text) and "chat_model_cache(" not in text:
            missing.append(path.relative_to(ROOT).as_posix())
    assert missing == []


def test_the_clearers_run_when_the_stand_in_comes_and_goes(monkeypatch) -> None:
    cleared: list[str] = []
    monkeypatch.setattr(config, "_chat_model_caches", [lambda: cleared.append("x")])
    with config.use_chat_model(_stand_in):
        assert cleared == ["x"]
    assert cleared == ["x", "x"]
