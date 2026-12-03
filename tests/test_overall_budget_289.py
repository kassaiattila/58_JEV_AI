"""289 (S0): the owner's overall budget per paid budget: its versions, what is spent (in the work store's call log,
elsewhere, by correction), what is held and what is left. Invented amounts and calls; no AI."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from jav.core import overall_budget as ob
from jav.core import store

WHEN = "2026-12-02T10:00:00+00:00"


def _call(c, run: str, provider: str, status: str, cost: str | None, max_cost: str, *, step: str = "s",
          attempt: int = 1, when: str = WHEN) -> int:
    return c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd,"
                     " cost_known, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (run, step, attempt, provider, status, max_cost, cost, int(cost is not None), when)).lastrowid


@pytest.fixture()
def work() -> Path:
    """The tests' work store (a temporary file per test, tests/conftest.py), with a few invented calls."""
    with store.connect(store.STORE_PATH) as c:
        _call(c, "r1", "openai", "succeeded", "0.30", "1.00")
        _call(c, "r1", "openai_decisions", "succeeded", "0.20", "0.50", step="d")  # counts in OpenAI's budget
        _call(c, "r1", "jev", "succeeded", "0.05", "0.10", step="j")
        _call(c, "r2", "jev", "failed", None, "0.04")  # cost unknown: held at its maximum
        _call(c, "r3", "openai", "uncertain", None, "0.25")
    return store.STORE_PATH


def _by(rows: list[dict]) -> dict[str, dict]:
    return {r["budget"]: r for r in rows}


def test_without_a_work_store_nothing_is_set_or_checked(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(store, "STORE_PATH", tmp_path / "none.sqlite")
    rows = _by(ob.status())
    assert set(rows) == set(ob.budget_ids()) >= {"openai", "jev"}
    assert rows["openai"]["total_usd"] is None and rows["openai"]["left_usd"] is None
    assert ob.left("openai") is None and not (tmp_path / "none.sqlite").exists()


def test_the_overall_budget_is_kept_in_versions_with_who_and_why(work) -> None:
    first = ob.set_total("openai", "20", note="an invented first amount", actor="Owner")
    assert first["total_usd"] == Decimal(20) and first["version"] == 1
    second = ob.set_total("openai", Decimal("10.50"), note="lowered for a test", actor="Owner")
    assert second["total_usd"] == Decimal("10.50") and second["version"] == 2
    assert [(h["version"], h["state"], h["usd"], h["note"], h["by"]) for h in second["history"]] == [
        (2, "active", Decimal("10.50"), "lowered for a test", "Owner"),
        (1, "superseded", Decimal(20), "an invented first amount", "Owner")]
    assert _by(ob.status())["jev"]["total_usd"] is None  # each budget its own


def test_a_page_read_before_another_change_cannot_overwrite_it(work) -> None:
    ob.set_total("jev", "20", note="first", actor="Owner", expected_version=0)
    with pytest.raises(ob.RevisionConflict):
        ob.set_total("jev", "30", note="late", actor="Owner", expected_version=0)
    assert ob.set_total("jev", "30", note="read again", actor="Owner", expected_version=1)["version"] == 2


@pytest.mark.parametrize(("budget", "usd", "note", "error"), [
    ("openai", "-1", "why", ob.BudgetValueError), ("openai", "twenty", "why", ob.BudgetValueError),
    ("openai", "NaN", "why", ob.BudgetValueError), ("openai", "20", "  ", ob.BudgetValueError),
    ("openai_decisions", "20", "why", ob.UnknownBudget), ("gemini", "20", "why", ob.UnknownBudget)])
def test_a_wrong_overall_budget_is_refused(work, budget, usd, note, error) -> None:
    with pytest.raises(error):
        ob.set_total(budget, usd, note=note, actor="Owner")


def test_an_amount_may_have_a_decimal_comma(work) -> None:
    assert ob.set_total("jev", " 12,50 ", note="typed the Hungarian way", actor="Owner")["total_usd"] == Decimal("12.50")


def test_what_is_spent_held_and_left_per_budget(work) -> None:
    ob.set_total("openai", "20", note="set", actor="Owner")
    ob.set_total("jev", "2", note="set", actor="Owner")
    rows = _by(ob.status())
    openai, jev = rows["openai"], rows["jev"]
    assert (openai["spent_here_usd"], openai["held_usd"]) == (Decimal("0.50"), Decimal("0.25"))  # Decisions pooled in
    assert openai["left_usd"] == Decimal("19.25") and ob.left("openai") == Decimal("19.25")
    assert (jev["spent_here_usd"], jev["held_usd"], jev["left_usd"]) == (Decimal("0.05"), Decimal("0.04"), Decimal("1.91"))
    assert rows["azure_di"]["left_usd"] is None  # no overall budget for it


def test_a_correction_moves_what_is_left_both_ways(work) -> None:
    ob.set_total("jev", "2", note="set", actor="Owner")
    assert ob.correct("jev", "0.50", note="spent on a deleted copy", actor="Owner")["left_usd"] == Decimal("1.41")
    row = ob.correct("jev", "-0.10", note="refunded", actor="Owner")
    assert row["left_usd"] == Decimal("1.51") and row["corrections_usd"] == Decimal("0.40")
    assert [(k["usd"], k["note"]) for k in row["corrections"]] == [(Decimal("-0.10"), "refunded"),
                                                                    (Decimal("0.50"), "spent on a deleted copy")]
    with pytest.raises(ob.BudgetValueError, match="changes nothing"):
        ob.correct("jev", "0", note="nothing", actor="Owner")
    with pytest.raises(ob.BudgetValueError, match="why"):
        ob.correct("jev", "0.1", note="", actor="Owner")


def _copy_of_work(work: Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(work))) as s, closing(sqlite3.connect(str(target))) as d:
        s.backup(d)
    return target


def test_other_stores_calls_are_imported_once_and_the_work_store_s_never(work, tmp_path) -> None:
    ob.set_total("openai", "20", note="set", actor="Owner")
    copy = _copy_of_work(work, tmp_path / "runs" / "measure-1" / "copy.sqlite")  # the work store's calls: not again
    with closing(sqlite3.connect(str(copy))) as c, c:
        _call(c, "m1", "openai", "succeeded", "0.40", "1.00")  # made on the copy
        _call(c, "m1", "jev", "failed", None, "0.02", step="j")  # failed, cost unknown: held at its maximum
        _call(c, "m1", "openai", "reserved", None, "0.70", step="open")  # still open there: held at its maximum
    _copy_of_work(copy, tmp_path / "store" / "backups" / "20261202" / "jav.sqlite")  # a backup: left out, counted
    (tmp_path / "runs" / "broken.sqlite").write_text("not a store", encoding="utf-8")
    out = ob.import_stores([tmp_path, work, tmp_path / "no-such-folder"])
    assert out["added_usd"] == {"openai": Decimal("0.40")} and out["stores_read"] == 1
    assert out["held_usd"] == {"jev": Decimal("0.02"), "openai": Decimal("0.70")} and out["backups_left_out"] == 1
    assert len(out["skipped"]) == 3 and out["skipped"][0].endswith("no-such-folder: no such file or folder")
    assert any("broken.sqlite" in s for s in out["skipped"])
    assert f"{work.resolve()}: the work store itself (its calls are in its own call log)" in out["skipped"]
    row = _by(ob.status())["openai"]
    assert (row["spent_elsewhere_usd"], row["held_usd"]) == (Decimal("0.40"), Decimal("0.95"))
    assert row["left_usd"] == Decimal("18.15")
    assert _by(ob.status())["jev"]["held_usd"] == Decimal("0.06")  # 0.04 here, 0.02 elsewhere
    again = ob.import_stores([tmp_path])
    assert again["added_usd"] == {} and again["held_usd"] == {}  # never twice
    with closing(sqlite3.connect(str(copy))) as c, c:  # the open call closed on the copy since
        c.execute("UPDATE invocations SET status='succeeded', cost_usd='0.65', cost_known=1 WHERE step_id='open'")
    assert ob.import_stores([tmp_path])["added_usd"] == {"openai": Decimal("0.65")}
    row = _by(ob.status())["openai"]
    assert (row["spent_elsewhere_usd"], row["held_usd"], row["left_usd"]) == (Decimal("1.05"), Decimal("0.25"), Decimal("18.20"))


def test_a_call_on_a_copy_is_recorded_held_while_open_and_with_its_cost_once_settled(work, tmp_path) -> None:
    copy = _copy_of_work(work, tmp_path / "copy.sqlite")
    with store.use_store(copy):
        with store.connect() as c:
            done = _call(c, "m2", "jev", "succeeded", "0.03", "0.10", step="new")
            still = _call(c, "m2", "jev", "uncertain", None, "0.10", step="open")
        ob.record_call(done)
        ob.record_call(done)  # once
        ob.record_call(still)  # its outcome not known: held at its maximum
        with ob.not_counted():
            other = _call_on(copy, "m3")
            ob.record_call(other)  # a stand-in round records nothing
    rows = _elsewhere()
    assert [(r["usd"], r["known"], r["store"]) for r in rows] == [("0.03", 1, str(copy)), ("0.10", 0, str(copy))]
    assert _by(ob.status())["jev"]["held_usd"] == Decimal("0.14")  # 0.04 here, 0.10 on the copy
    with store.use_store(copy):
        with store.connect() as c:  # settled on the copy
            c.execute("UPDATE invocations SET status='failed', cost_usd='0.07', cost_known=1 WHERE id=?", (still,))
        ob.record_call(still)
    assert [(r["usd"], r["known"]) for r in _elsewhere()] == [("0.03", 1), ("0.07", 1)]
    with store.connect(store.STORE_PATH) as c:
        mine = _call(c, "w1", "jev", "succeeded", "0.01", "0.10")
    ob.record_call(mine)  # a call of the work store itself is in its own log already
    assert len(_elsewhere()) == 2


def _elsewhere() -> list:
    with store.connect(store.STORE_PATH) as c:
        return c.execute("SELECT call_key, usd, known, how, store FROM overall_budget_elsewhere ORDER BY usd").fetchall()


def _call_on(path: Path, run: str) -> int:
    with store.use_store(path), store.connect() as c:
        return _call(c, run, "jev", "succeeded", "0.09", "0.10", step="x")


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), RuntimeError("schema too new")])
def test_a_record_that_fails_is_told_never_raised(work, tmp_path, monkeypatch, caplog, error) -> None:
    copy = _copy_of_work(work, tmp_path / "copy.sqlite")
    with store.use_store(copy):
        with store.connect() as c:
            done = _call(c, "m4", "openai", "succeeded", "0.03", "0.10", step="new")

        def broken(*args, **kwargs):
            raise error

        monkeypatch.setattr(ob, "_record", broken)
        ob.record_call(done)
    assert (f"overall budget: the call {done} made on {copy} could not be recorded ({type(error).__name__}: {error}); "
            "`python -m jav.cli budget-import` from the main folder brings it in") in caplog.text


def test_left_is_none_inside_a_stand_in_round_and_for_another_name(work) -> None:
    ob.set_total("jev", "2", note="set", actor="Owner")
    with ob.not_counted():
        assert ob.left("jev") is None and not ob.counted()
    assert ob.left("jev") == Decimal("1.91") and ob.left("openai_decisions") is None and ob.left("nobody") is None


@pytest.mark.parametrize("typed", ["1.000", "2,500", "-1.250"])
def test_an_amount_that_reads_two_ways_is_refused(work, typed) -> None:
    with pytest.raises(ob.BudgetValueError, match="can be read two ways"):
        ob.correct("jev", typed, note="typed", actor="Owner")
    assert ob.correct("jev", "0.125", note="a small amount", actor="Owner")["corrections_usd"] == Decimal("0.125")
    assert ob.set_total("jev", Decimal("1.000"), note="a number, not text", actor="Owner")["total_usd"] == Decimal(1)


def _tables(path: Path) -> list[str]:
    with closing(sqlite3.connect(str(path))) as c:
        return sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'"))


def test_other_stores_are_only_read_and_a_file_without_a_call_log_is_named(work, tmp_path) -> None:
    other = tmp_path / "found" / "other.sqlite"
    other.parent.mkdir()
    with closing(sqlite3.connect(str(other))) as c, c:  # a store of an older version: only its call log
        c.execute("CREATE TABLE invocations (id INTEGER PRIMARY KEY, run_id TEXT, step_id TEXT, attempt INTEGER, provider TEXT,"
                  " status TEXT, max_cost_usd TEXT, cost_usd TEXT, cost_known INTEGER, created_at TEXT)")
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at) VALUES ('o','s',1,'jev','succeeded','0.10','0.08',1,?)", (WHEN,))
    unrelated = tmp_path / "found" / "notes.sqlite"
    with closing(sqlite3.connect(str(unrelated))) as c, c:
        c.execute("CREATE TABLE notes (text TEXT)")
    before = (_tables(other), _tables(unrelated))
    out = ob.import_stores([tmp_path / "found"])
    assert out["stores_read"] == 1 and out["added_usd"] == {"jev": Decimal("0.08")}
    assert out["skipped"] == [f"{unrelated.resolve()}: no call log (not a store of this system)"]
    assert (_tables(other), _tables(unrelated)) == before  # no schema, no migration, no write


def test_without_a_work_store_a_call_on_a_copy_writes_nothing(monkeypatch, tmp_path) -> None:
    missing = tmp_path / "work" / "jav.sqlite"
    monkeypatch.setattr(store, "STORE_PATH", missing)
    copy = tmp_path / "copy.sqlite"
    with store.use_store(copy):
        with store.connect() as c:
            done = _call(c, "m5", "jev", "succeeded", "0.03", "0.10")
        ob.record_call(done)
    assert not missing.exists()  # no work store is made, nothing is recorded


def test_a_call_held_by_two_stores_in_one_import_is_reported_once(work, tmp_path) -> None:
    first = _copy_of_work(work, tmp_path / "runs" / "a" / "copy.sqlite")
    with closing(sqlite3.connect(str(first))) as c, c:
        _call(c, "m6", "openai", "succeeded", "0.40", "1.00")
        _call(c, "m6", "jev", "uncertain", None, "0.05", step="j")
    _copy_of_work(first, tmp_path / "runs" / "b" / "copy.sqlite")  # the same measurement's store, copied
    out = ob.import_stores([tmp_path / "runs"])
    assert out["stores_read"] == 2
    assert out["added_usd"] == {"openai": Decimal("0.40")} and out["held_usd"] == {"jev": Decimal("0.05")}

