"""290: the stores of this system found under the paths given and read only (`jav/core/store_copies.py`), the one way
the overall budget's import (289) and the answers' import (290) find them: a backup (under any folder named
`backups`: the backup's own folder and its second location) and a free estimate's store copy (by its name, or under
an estimate's output folder) are left out and counted; a missing path or an unreadable file is named.

Invented files only.
"""

from decimal import Decimal
from pathlib import Path

from jav.core import overall_budget, store, store_copies
from jav.evals import measure_estimate


def _store(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with store.connect(path):
        pass  # the store's tables, empty
    return path


def test_each_kind_of_left_out_store_is_told_apart(tmp_path) -> None:
    kept = [_store(tmp_path / "runs" / "measure-289" / "jav-copy.sqlite"),
            _store(tmp_path / "runs" / "backups.sqlite"),  # a file's own name is no backup folder
            _store(tmp_path / "runs" / "estimate_notes" / "copy.sqlite")]  # a folder that only begins so
    _store(tmp_path / "store" / "backups" / "20261203-051157" / "jav.sqlite")
    _store(tmp_path / "nas" / "58_JAV_AI" / "backups" / "20261203-051157" / "jav.sqlite")  # the second location
    _store(tmp_path / "runs" / "plain" / measure_estimate.STORE_COPY)  # the round estimate's copy, by name
    _store(tmp_path / "runs" / "plain" / store_copies.JEV_ESTIMATE_STORE)  # the JEV estimate's store, by name
    _store(tmp_path / "runs" / "20261203_051654_measure_estimate" / "other-name.sqlite")  # under an estimate's folder
    found = store_copies.find([tmp_path])
    assert found.files == sorted(p.resolve() for p in kept)
    assert (found.backups, found.estimates, found.skipped) == (2, 3, [])


def test_the_work_store_and_a_missing_path_are_named(tmp_path) -> None:
    work = _store(tmp_path / "store" / "jav.sqlite")
    found = store_copies.find([tmp_path / "store", tmp_path / "no-such-folder"], work=work)
    assert found.files == []
    assert found.skipped == [f"{tmp_path / 'no-such-folder'}: no such file or folder",
                             f"{work.resolve()}: the work store itself (its calls are in its own call log)"]


def test_a_store_is_read_only_and_one_that_cannot_be_read_is_named(tmp_path) -> None:
    good = _store(tmp_path / "good.sqlite")
    before = good.read_bytes()
    plain = tmp_path / "plain.sqlite"
    plain.write_bytes(b"")  # an empty file opens as an empty database: no call log
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(bytes(range(256)) * 16)
    skipped: list[str] = []
    assert store_copies.read(good, "SELECT COUNT(*) AS n FROM invocations", skipped=skipped)[0]["n"] == 0
    assert store_copies.read(plain, "SELECT 1", skipped=skipped) is None
    assert store_copies.read(broken, "SELECT 1", skipped=skipped) is None
    assert good.read_bytes() == before and plain.read_bytes() == b""  # nothing written, no schema made
    assert skipped[0] == f"{plain}: no call log (not a store of this system)"
    assert skipped[1].startswith(f"{broken}: DatabaseError")


def test_the_overall_budget_s_import_leaves_an_estimate_s_stand_in_costs_out(tmp_path) -> None:
    with store.connect(store.STORE_PATH):
        pass
    estimate = _store(tmp_path / "runs" / "20261203_051654_measure_estimate" / measure_estimate.STORE_COPY)
    with store.use_store(estimate), store.connect() as c:
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at) VALUES ('est', 's', 1, 'openai', 'succeeded', '1', '0.54', 1, '2026-12-03T05:00:00+00:00')")
    out = overall_budget.import_stores([tmp_path / "runs"])
    assert (out["stores_read"], out["estimates_left_out"], out["added_usd"]) == (0, 1, {})
    assert overall_budget.status("openai")[0]["spent_elsewhere_usd"] == Decimal(0)


def test_a_json_file_kept_in_place_stays_and_no_temporary_file_is_left(tmp_path) -> None:
    from jav.core import jsonfile

    path = tmp_path / "answers" / "kept.json"
    assert jsonfile.write_atomic(path, {"v": "first"}, keep_existing=True)
    assert not jsonfile.write_atomic(path, {"v": "second"}, keep_existing=True)  # the first one stays
    assert jsonfile.read_tolerant(path) == {"v": "first"}
    assert [p.name for p in path.parent.iterdir()] == ["kept.json"]  # the write not used leaves no temporary file
    assert jsonfile.write_atomic(path, {"v": "third"})  # without it, replaced as before
    assert jsonfile.read_tolerant(path) == {"v": "third"} and [p.name for p in path.parent.iterdir()] == ["kept.json"]
