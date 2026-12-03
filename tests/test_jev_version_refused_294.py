"""294 (the 289 review's finding (5)): the daily look at JEV's moving name, refused by the call log (its budget more
than is left of the overall budget), is kept as a failed look with the refusal as its reason, so the start-up check
says why instead of "no answer from JEV"; when nothing was due, the earlier resolution stands. Offline: a fake client
that must not be asked.
"""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from jav.ai import jev_version
from jav.ai.jev import MODEL_VERSIONS_FILE, JevAdapter
from jav.core import overall_budget, store


class NeverAsked:
    def system_one(self, **kwargs):
        pytest.fail("a refused look must not reach JEV")


def _adapter(cache: Path) -> JevAdapter:
    adapter = JevAdapter(cache_dir=cache, model="jev-1.14.0")
    adapter._client = NeverAsked()
    return adapter


def _versions(cache: Path, *, hours_ago: float) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    (cache / MODEL_VERSIONS_FILE).write_text(json.dumps({"jev-latest": {"model": "jev-1.14.0", "resolved_at": at}}),
                                             encoding="utf-8")


@pytest.fixture
def where(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(store, "STORE_PATH", tmp_path / "t.sqlite")
    monkeypatch.setattr(jev_version, "LOOK_PATH", tmp_path / "jev-version-look.json")
    with store.connect(store.STORE_PATH):
        pass
    overall_budget.set_total("jev", "0.001", note="invented", actor="Owner")
    return tmp_path


@pytest.mark.parametrize("configured", ["-1", "abc", None])
def test_a_due_look_whose_configured_budget_is_no_amount_is_kept_with_its_reason(where: Path, configured,
                                                                                 monkeypatch) -> None:
    from jav.core import cfg

    _versions(where / "cache", hours_ago=48)
    real = cfg.load
    service = {**real("service"), "backup": {**real("service").get("backup", {}), "jev_version_usd": configured}}
    monkeypatch.setattr(jev_version.cfg, "load", lambda name, *a, **kw: service if name == "service" else real(name, *a, **kw))
    with pytest.raises(jev_version.LookFailed, match="budget was refused"):
        jev_version.refresh(adapter=_adapter(where / "cache"), pinned="jev-1.14.0")
    st = jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0")
    assert "a budget must be an amount of 0 USD or more" in st["look_failed_reason"]


def test_a_due_look_refused_by_the_overall_budget_is_kept_with_its_reason(where: Path) -> None:
    _versions(where / "cache", hours_ago=48)
    with pytest.raises(jev_version.LookFailed, match="budget was refused"):
        jev_version.refresh(adapter=_adapter(where / "cache"), pinned="jev-1.14.0", budget_usd=Decimal("0.01"))
    st = jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0")
    assert st["look_failed_at"] and "is more than the 0.001000 USD left of the overall budget" in st["look_failed_reason"]
    ok, line = jev_version.verdict(st)
    assert ok and "the last daily look failed" in line and "its budget was refused" in line
    assert "no answer from JEV" not in line


def test_a_refusal_when_nothing_was_due_keeps_the_earlier_resolution(where: Path, caplog) -> None:
    _versions(where / "cache", hours_ago=1)
    st = jev_version.refresh(adapter=_adapter(where / "cache"), pinned="jev-1.14.0", budget_usd=Decimal("0.01"))
    assert st["latest"] == "jev-1.14.0" and st["look_failed_at"] is None and st["look_failed_reason"] is None
    assert not (where / "jev-version-look.json").exists()
    assert any("nothing was due" in r.getMessage() for r in caplog.records)


def test_a_failure_without_a_known_reason_still_points_at_the_log(where: Path) -> None:
    jev_version._keep_look(failed=True)
    st = jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0")
    assert st["look_failed_reason"] is None
    assert "no answer from JEV, see the backup log" in jev_version.verdict({**st, "latest": "jev-1.14.0",
                                                                            "checked_at": "2026-12-01T00:00:00+00:00"})[1]


def test_a_later_good_look_clears_the_reason(where: Path) -> None:
    jev_version._keep_look(failed=True, reason="its budget was refused: invented")
    jev_version._keep_look(failed=False)
    assert jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0")["look_failed_reason"] is None
    assert json.loads(jev_version.LOOK_PATH.read_text(encoding="utf-8"))["reason"] is None  # not kept


def test_a_first_look_refused_is_said_before_any_look_resolved_the_name(where: Path) -> None:
    with pytest.raises(jev_version.LookFailed, match="budget was refused"):  # no earlier resolution: due
        jev_version.refresh(adapter=_adapter(where / "cache"), pinned="jev-1.14.0", budget_usd=Decimal("0.01"))
    ok, line = jev_version.verdict(jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0"))
    assert ok and "not looked up yet" in line and "its budget was refused" in line
