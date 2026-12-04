"""302 (T-estimate-uto-288): the estimate's and the backup's smaller leftovers.

Plain-language summary: the free estimate of a paid measurement replaced GPT's answers with short stand-ins, so the JEV
requests that judge them looked smaller than they will be; by the owner's decision of 2026-12-04 such a set's
suggested JEV sub-budget takes the upper bound twice. The native reading keeps its judgement answers beside the store;
the daily backup now carries them (same decision) and a measurement says how many lie beside the store it measures.
Two tools that withhold the provider keys read them from the provider registry instead of a list of their own.
Invented files and keys only; nothing is sent.
"""

from __future__ import annotations

import json
import os
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from jav.app import work
from jav.core import providers, store
from jav.evals import before_after_replay, goldens, measure_estimate
from jav.runtime import backup, deps_audit

# a key name the secret-name filter does not catch (`config.ENV_SECRET_NAME`), so only the registry withholds it
REGISTRY = ("TypeSafeJAV_API_KEY", "OPENAI_API_KEY", "INVENTED_PROVIDER_KEY", "INVENTED_PROVIDER_ENDPOINT",
            "AZURE_DI_ENDPOINT", "AZURE_DI_KEY")


def _part(live: int, upper: str, reserve: str) -> dict:
    return {"live": live, "upper_usd": Decimal(upper), "max_reserve_usd": Decimal(reserve)}


def test_a_set_where_jev_judges_gpt_stand_ins_gets_twice_the_jev_upper_bound() -> None:
    jev, gpt, no_gpt = _part(3, "0.008", "0.002"), _part(2, "0.05", "0.01"), _part(0, "0", "0")
    assert measure_estimate.suggestions(jev, gpt) == {"jev_usd": Decimal("0.02"), "openai_usd": Decimal("0.06")}
    assert measure_estimate.jev_after_stand_in(jev, gpt)
    assert measure_estimate.suggestions(jev, no_gpt) == {"jev_usd": Decimal("0.01"), "openai_usd": Decimal("0")}
    assert not measure_estimate.jev_after_stand_in(jev, no_gpt)


def test_the_report_says_where_the_jev_sub_budget_is_doubled() -> None:
    jev, gpt = {**_part(3, "0.008", "0.002"), "requests": 3, "expected_usd": Decimal("0.004")}, {
        **_part(2, "0.05", "0.01"), "reused": 0, "expected_usd": Decimal("0.02"), "refused_stand_ins": 0,
        "without_history": []}
    result = {"sets": [{"key": "datapoints:invented:G", "cases": 2, "jev": jev, "gpt": gpt, "refused": 0, "error": None,
                        "suggested": measure_estimate.suggestions(jev, gpt),
                        "jev_after_stand_in": measure_estimate.jev_after_stand_in(jev, gpt), "complete": True}]}
    assert "JEV sub-budget at 2x the upper bound: JEV judges GPT stand-in answers" in measure_estimate.report(result)


@pytest.fixture()
def db(tmp_path: Path):
    with store.use_store(tmp_path / "s.sqlite"):
        work.create_workpackage(name="Backed up", source_kind="manual", source_ref=None)
        yield tmp_path


def test_the_backup_carries_the_native_reading_s_judgement_answers(db) -> None:
    cache = db / "native" / "provider_cache"
    cache.mkdir(parents=True)
    (cache / "a1.json").write_text('{"answer": "invented"}', encoding="utf-8")
    m = backup.backup(out_root=db / "local", keep=2)
    entry = next(f for f in m["files"] if f["file"] == backup.NATIVE_ANSWERS_ARCHIVE)
    assert m["ok"] and entry["integrity"] == "ok" and entry["entries"] == 1
    with zipfile.ZipFile(Path(m["dir"]) / backup.NATIVE_ANSWERS_ARCHIVE) as z:
        assert z.namelist() == ["a1.json"]


def test_a_backup_without_native_answers_has_no_such_archive(db) -> None:
    m = backup.backup(out_root=db / "local", keep=2)
    assert m["ok"] and backup.NATIVE_ANSWERS_ARCHIVE not in [f["file"] for f in m["files"]]


def _native_cache(store_file: Path) -> Path:
    """JEV's answers lie in the folder itself, another judgement service's in its own folder; the model versions record
    and a too-large mark are no answers (the names the JEV adapter gives them)."""
    from jav.core import config

    cache = store_file.parent / "native" / "provider_cache"
    (cache / "decisions").mkdir(parents=True)
    (cache / config.CACHE_TOO_LARGE_DIR).mkdir()
    (cache / "a1.json").write_text("{}", encoding="utf-8")
    (cache / "decisions" / "a2.json").write_text("{}", encoding="utf-8")
    (cache / config.CACHE_VERSIONS_FILE).write_text("{}", encoding="utf-8")
    (cache / config.CACHE_TOO_LARGE_DIR / "a3.json").write_text("{}", encoding="utf-8")
    (cache / "a4.json.123.tmp").write_text("{}", encoding="utf-8")  # a write under way
    return cache


def test_a_measurement_counts_the_native_answers_beside_its_store(tmp_path) -> None:
    copy = tmp_path / "measure" / "jav-copy.sqlite"
    assert goldens.native_answers(copy) == (0, None)  # a store copy: none unless unpacked next to it
    _native_cache(copy)
    assert goldens.native_answers(copy) == (2, None)  # the answers, not the records beside them


def test_a_folder_that_cannot_be_walked_is_not_counted_as_empty(tmp_path, monkeypatch, caplog) -> None:
    copy = tmp_path / "measure" / "jav-copy.sqlite"
    _native_cache(copy)

    def refused(folder):
        raise PermissionError("refused")

    monkeypatch.setattr(backup, "_walk", refused)
    held, why = goldens.native_answers(copy)
    assert held is None and why.endswith("provider_cache: PermissionError: refused")
    assert "cannot be counted" in caplog.text and "PermissionError: refused" in caplog.text


def test_the_round_says_and_keeps_the_native_answers_beside_its_store(tmp_path, capsys) -> None:
    copy = tmp_path / "measure" / "jav-copy.sqlite"
    _native_cache(copy)
    invented = goldens.Golden(key="rules:invented-302", layer="rules", owner="rule_proposal", what="an invented set",
                              engines=(), count=lambda: 1, module=__name__,
                              measure=lambda options: goldens.Outcome(cases=1, answered=1, right=1, scored=1))
    r = goldens.measure_round([invented], goldens.Options(), runs_dir=tmp_path / "runs", store_path=copy)
    head = json.loads(r.receipt.read_text(encoding="utf-8").splitlines()[0])
    assert head["native_answers"] == 2 and head["store"] == str(copy)
    assert "The native reading's judgement answers beside the store: 2" in capsys.readouterr().out


def test_a_backup_whose_native_answers_cannot_be_read_fails(db, monkeypatch) -> None:
    _native_cache(db / "s.sqlite")
    walk = backup._walk

    def refused(folder):
        if folder.name == "provider_cache":
            raise PermissionError("refused")
        return walk(folder)

    monkeypatch.setattr(backup, "_walk", refused)
    m = backup.backup(out_root=db / "local", keep=2)
    entry = next(f for f in m["files"] if f["file"] == backup.NATIVE_ANSWERS_ARCHIVE)
    assert m["ok"] is False and entry["integrity"] == "PermissionError: refused"


def test_the_dependency_audit_drops_every_key_of_the_registry(monkeypatch) -> None:
    monkeypatch.setattr(providers, "key_variables", lambda: REGISTRY)
    monkeypatch.setenv("INVENTED_PROVIDER_ENDPOINT", "https://invented.example.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", "invented")
    env = deps_audit.clean_env()
    assert "INVENTED_PROVIDER_ENDPOINT" not in env and "OPENAI_API_KEY" not in env


def test_the_replay_withholds_every_key_of_the_registry(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(providers, "key_variables", lambda: REGISTRY)
    monkeypatch.setenv("INVENTED_PROVIDER_KEY", "invented")
    monkeypatch.setenv("AZURE_DI_KEY", "invented")
    with before_after_replay.offline(tmp_path):
        assert os.environ["INVENTED_PROVIDER_KEY"] == before_after_replay.PLACEHOLDER_KEY
        assert "AZURE_DI_KEY" not in os.environ  # Azure is removed, not a placeholder: not configured at all
    assert os.environ["INVENTED_PROVIDER_KEY"] == "invented" and os.environ["AZURE_DI_KEY"] == "invented"
