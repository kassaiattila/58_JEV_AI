"""091 (an incident of 2026-10-02): the worker imported its flows only at the first item, and a flow module changed on
disk since its start (development in the same working tree) was loaded against the data model already in memory;
every item of four runs failed at that import (no paid call). The worker and the local service now load all their
code when they start, so a running process is one consistent state of the code it started from.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from jav.core import store
from jav.core.config import PROJECT_ROOT
from jav.runtime import preload, worker


def test_preload_imports_the_runtime_code_but_not_the_measurement_tools():
    loaded = preload.preload()
    for name in ("jav.flows.flow", "jav.flows.flow_detect", "jav.domains.email.flow_email", "jav.ai.extract_llm", "jav.ai.token_confidence", "jav.ai.grounding"):
        assert name in loaded and name in sys.modules
    assert set(preload.EXCLUDED) and not set(preload.EXCLUDED) & set(loaded)
    assert all((PROJECT_ROOT / (m.replace(".", "/") + ".py")).is_file() for m in preload.EXCLUDED)  # 208: they exist


def test_no_measurement_tool_is_loaded_even_through_another_module():
    """288: a tool imported by another module would still be loaded at start-up: a fresh process preloads, and none of
    the excluded tools is among its modules."""
    import subprocess

    code = ("import sys; from jav.runtime import preload; preload.preload(); "
            "print(sorted(m for m in preload.EXCLUDED if m in sys.modules))")
    done = subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=300,
                          check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == "[]"


def test_a_module_that_fails_to_import_stops_the_start(monkeypatch):
    real = preload.importlib.import_module

    def broken(name: str):
        if name == "jav.ai.grounding":
            raise ValueError("a broken module")
        return real(name)

    monkeypatch.setattr(preload.importlib, "import_module", broken)
    with pytest.raises(preload.PreloadError, match="jav.ai.grounding"):
        preload.preload()


def test_the_worker_preloads_before_its_first_item(tmp_path: Path, monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(preload, "preload", lambda: seen.append("preload") or [])
    with store.use_store(tmp_path / "w.sqlite"):
        info = worker.run_worker(once=True)
    assert seen == ["preload"] and info["processed"] == 0


def test_the_service_preloads_before_it_serves(monkeypatch):
    import uvicorn

    from jav.service import api

    order: list[str] = []
    monkeypatch.setattr(preload, "preload", lambda: order.append("preload") or [])
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: order.append("serve"))
    monkeypatch.setattr(api, "create_app", lambda *a, **k: object())
    # 278: the port is tried first (a stand-in: the machine's own service may hold the configured one)
    monkeypatch.setattr(api, "check_port_free", lambda host, port: order.append("port"))
    api.serve()
    assert order == ["port", "preload", "serve"]
