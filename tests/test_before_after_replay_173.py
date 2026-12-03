"""Running before/after snapshot (plan 170, E0b): the processing replayed from earlier answers, without any provider.

Guarantees tested: a replay taken twice is the same and leaves the backup, the environment and the default store as
they were; a missing earlier answer becomes a to-do, never a call; the gate names every call that was not an earlier
answer; the sample takes every stratum once, then shares the rest out by size, keeps an email with its attachments and
leaves stopped runs out; the queue hands over one given job.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from typesafe_sdk import Choice, SystemOneResponse

from jav.evals import before_after, before_after_replay
from jav.app import work, work_readiness, work_recipes, work_runs
from jav.core import answer_store, store
from jav.ai import jev as jev_mod
from jav.runtime import worker
from jav.core import queue
from jav.documents import azure_di, ocr
from jav.cli import maintenance_cli
from tests.pdfgen import INVOICE_LINES, write_text_pdf


class FakeClient:
    def __init__(self) -> None:
        self.calls = 0

    def system_one(self, *, state, questions, model):
        self.calls += 1
        answers = {}
        for qid, q in questions.items():
            if isinstance(q, Choice):
                first = next(iter(q.criteria))
                answers[qid] = {"type": "choice", "choice": first, "confidence": 0.97,
                                "probabilities": {k: (0.97 if k == first else 0.03 / max(len(q.criteria) - 1, 1)) for k in q.criteria}}
            else:
                answers[qid] = {"type": "noul", "noul": 0.95}
        return SystemOneResponse.model_validate({"model": model, "usage": {"input_tokens": 500, "output_tokens": 0}, "answers": answers})


def _versions(cache: Path) -> None:
    """The alias resolution as the work cache keeps it; long expired, so the replay must use it without a probe (200: with
    the configured model pinned the replay needs no resolution; the file stays for an alias configuration)."""
    cache.mkdir(parents=True, exist_ok=True)
    (cache / jev_mod.MODEL_VERSIONS_FILE).write_text(json.dumps(
        {"jev-latest": {"model": "jev-1.13.0", "resolved_at": "2026-01-01T00:00:00+00:00"}}), encoding="utf-8")


@pytest.fixture()
def processed(tmp_path: Path, monkeypatch):
    """A backup of a store with one trial run over two synthetic invoices, answered by a fake JEV into a cache."""
    monkeypatch.setattr(before_after_replay, "_network_closed", lambda: None)  # no connection attempt in the tests
    client = FakeClient()
    cache = tmp_path / "jev-cache"
    _versions(cache)
    folder = tmp_path / "incoming"
    folder.mkdir()
    write_text_pdf(folder / "invoice_1.pdf", INVOICE_LINES)
    write_text_pdf(folder / "invoice_2.pdf", [line.replace("MINTA-2026-001", "MINTA-2026-002") for line in INVOICE_LINES])
    live = tmp_path / "live" / "jav.sqlite"
    # 200: the answers under the configured model's key, which the replay reads (a pinned version since then)
    adapter = jev_mod.JevAdapter(client=client, cache_dir=cache)
    with store.use_store(live), jev_mod.use_adapter(adapter):
        wp = work.create_from_folder(folder, name="Synthetic invoices")
        work_recipes.assign_recipe(wp["id"], "invoice-extraction", params={"arm": "S", "doc_type": "invoice_hu"},
                           expected_revision=0, actor="t")
        ready = work_readiness.readiness(wp["id"])
        run_id = work_runs.start_run(wp["id"], mode="shadow", expected_assignment_revision=1, input_hash=ready["input_hash"],
                                actor="t")["run_id"]
        assert worker.run_worker(once=True)["processed"] == 2
        original = {i["item_id"]: i["final_status"] for i in work_runs.get_run(run_id)["items"]}
    backup = tmp_path / "backup" / "20261018-120000"
    backup.mkdir(parents=True)
    shutil.copyfile(live, backup / "jav.sqlite")
    if (live.parent / "sources").is_dir():
        shutil.copytree(live.parent / "sources", backup.parent / "sources")
    return {"backup": backup, "cache": cache, "client": client, "run_id": run_id, "original": original, "tmp": tmp_path}


def test_a_replay_taken_twice_is_the_same_and_asks_no_one(processed) -> None:
    tmp, backup = processed["tmp"], processed["backup"]
    stored = (backup / "jav.sqlite").read_bytes()
    default, environment, asked = store.STORE_PATH, dict(os.environ), processed["client"].calls
    first, second = tmp / "first.jsonl", tmp / "second.jsonl"
    summary = before_after_replay.running_snapshot(backup, tmp / "work", first, jev_cache=processed["cache"])
    before_after_replay.running_snapshot(backup, tmp / "work", second, jev_cache=processed["cache"])
    assert before_after.diff(first, second) == []
    assert summary["live_calls"] == 0 and summary["passed"] is True
    assert summary["units"] == 2 and summary["items"] == 2 and summary["missing_answers"] == 0
    assert summary["answered_strata"] == 1  # the first round's unit had its answers: the second added the other
    assert summary["same_as_original"] == 2
    assert summary["unregistered_todos"] == {}  # 177: every replayed to-do is of a registered kind
    assert processed["client"].calls == asked
    assert (backup / "jav.sqlite").read_bytes() == stored
    assert store.STORE_PATH == default and dict(os.environ) == environment
    meta, views = before_after.load(first)
    assert meta["kind"] == "replay" and meta["gate"] == {"live_calls": 0, "passed": True}
    run_id = processed["run_id"]
    for item_id, final in processed["original"].items():
        assert views[f"replay/{run_id}/{item_id}/result"]["body"]["final_status"] == final
        assert views[f"replay/{run_id}/{item_id}/view"]["status"] == 200
        rows = views[f"replay/{run_id}/{item_id}/rows"]["body"]
        assert rows["datapoints"] and all(r["arm"] == "S" for r in rows["datapoints"])
        assert rows["ledger"] and all(r["cached"] == 1 for r in rows["ledger"])
    assert views[f"replay/{run_id}/run"]["status"] == 200
    with pytest.raises(before_after.SnapshotError, match="already exists"):
        before_after_replay.running_snapshot(backup, tmp / "work", first, jev_cache=processed["cache"])


def test_a_missing_earlier_answer_becomes_a_to_do_not_a_call(processed) -> None:
    tmp = processed["tmp"]
    empty = tmp / "other-cache"  # 284 (W1): answers of other questions only, so this one has none
    _versions(empty)
    (empty / ("0" * 64 + ".json")).write_text("{}", encoding="utf-8")
    out = tmp / "missing.jsonl"
    summary = before_after_replay.running_snapshot(processed["backup"], tmp / "work", out, jev_cache=empty)
    assert summary["live_calls"] == 0 and summary["passed"] is True
    assert summary["missing_answers"] > 0 and summary["same_as_original"] == 0
    # the stratum's first unit lacked an answer, so the second round gives it no more
    assert summary["units"] == 1 and summary["answered_strata"] == 0
    _, views = before_after.load(out)
    run_id = processed["run_id"]
    rows = [v for k, v in views.items() if k.startswith(f"replay/{run_id}/") and k.endswith("/rows")]
    assert len(rows) == 1
    assert "jev_unavailable:budget_exceeded" in [r["reason"] for r in rows[0]["body"]["reasons"]]
    assert processed["client"].calls > 0  # the fixture's own run; the replay added nothing (no client to call)


def _ledger_provider(backup: Path, provider: str, *, error: str | None = None) -> None:
    """One of the backup's answered ledger rows, as if that service had answered it (or failed, with `error`)."""
    with sqlite3.connect(backup / "jav.sqlite") as c:
        row = c.execute("SELECT MIN(rowid) FROM ledger WHERE error IS NULL AND cache_key IS NOT NULL").fetchone()[0]
        assert row is not None
        c.execute("UPDATE ledger SET provider = ?, error = ? WHERE rowid = ?", (provider, error, row))


@pytest.mark.parametrize("provider", ["jev", "openai_decisions"])
def test_the_replay_stops_when_an_answer_cache_the_backup_used_is_empty(processed, provider) -> None:
    """284 (W1, T-visszajatszas-kornyezet-282): a replay from a worktree without the shared run folder read empty answer
    caches, and every question of that service became a to-do; the replay stops instead and names the folder."""
    tmp, backup = processed["tmp"], processed["backup"]
    cache = processed["cache"]
    if provider == "jev":
        cache = tmp / "versions-only"  # the alias file is not an answer
        _versions(cache)
    else:
        _ledger_provider(backup, provider)  # the JEV answers are there; the Decisions folder under them is not
    default, out = store.STORE_PATH, tmp / "stopped.jsonl"
    folder = cache / "decisions" if provider == "openai_decisions" else cache
    with pytest.raises(before_after.SnapshotError, match="answer cache") as stopped:
        before_after_replay.running_snapshot(backup, tmp / "work", out, jev_cache=cache)
    assert f"{provider}: {folder} holds no answer" in str(stopped.value)  # the guard's own line for this service
    assert not out.exists() and store.STORE_PATH == default
    assert not (tmp / "work").exists()  # before anything: the fresh copy is never made


def test_a_failed_call_leaves_no_answer_so_it_needs_no_cache(processed) -> None:
    """284 (W1): a ledger row of a failed call (or a refused one, a probe: no cache key) left no answer in any cache,
    so a service whose rows are all such needs none."""
    backup, cache = processed["backup"], processed["cache"]
    _ledger_provider(backup, "openai_decisions", error="missing_key")
    assert not (cache / "decisions").exists()
    assert before_after_replay.empty_caches(backup, cache) == []
    with sqlite3.connect(backup / "jav.sqlite") as c:
        c.execute("UPDATE ledger SET cache_key = NULL WHERE provider = 'jev'")
    assert before_after_replay.empty_caches(backup, processed["tmp"] / "nowhere") == []


def test_a_store_that_never_asked_anyone_needs_no_answer_cache(tmp_path) -> None:
    """284 (W1): without a ledger (a store no run ever asked anything) no cache is required, and an empty or missing
    one is then no reason to stop; a ledger without rows of a service needs no cache for it either."""
    bare = tmp_path / "bare.sqlite"
    sqlite3.connect(bare).close()
    assert before_after_replay.empty_caches(bare, tmp_path / "nowhere") == []
    with sqlite3.connect(tmp_path / "jev-only.sqlite") as c:
        c.execute("CREATE TABLE ledger (provider TEXT, error TEXT, cache_key TEXT)")
        c.execute("INSERT INTO ledger VALUES ('jev', NULL, 'k')")
    cache = tmp_path / "cache"
    _versions(cache)
    (cache / ("2" * 64 + ".json")).write_text("{}", encoding="utf-8")
    assert before_after_replay.empty_caches(tmp_path / "jev-only.sqlite", cache) == []  # no Decisions answer needed
    assert before_after_replay.answer_caches(cache) == {"jev": cache, "openai_decisions": cache / "decisions"}


def test_the_decisions_answers_follow_the_named_cache_and_the_record_names_every_cache(processed, monkeypatch) -> None:
    """284 (W1): `--jev-cache` names the answer cache folder, the Decisions answers in its `decisions` folder; the
    record names each cache read and how many files it held. 291: GPT's kept answers are read from its `answers`
    folder, nothing is kept there during the replay, and the record names it too."""
    tmp, cache = processed["tmp"], processed["cache"]
    (cache / "decisions").mkdir()
    (cache / "decisions" / ("1" * 64 + ".json")).write_text("{}", encoding="utf-8")
    seen: list[Path] = []
    replay = before_after_replay._replay
    ocr_cache = tmp / "ocr-cache-read"
    ocr_cache.mkdir()
    (ocr_cache / ("3" * 64 + ".json")).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ocr, "CACHE_DIR", ocr_cache)

    gpt: list[tuple[Path, str]] = []
    (cache / "answers" / "openai").mkdir(parents=True)
    (cache / "answers" / "openai" / ("4" * 64 + ".json")).write_text("{}", encoding="utf-8")  # one kept GPT answer

    def watched(units):
        with jev_mod.use_judge("decisions"):
            seen.append(Path(jev_mod.get_adapter().cache_dir))
        gpt.append((answer_store.folder(), answer_store.save("openai", "0" * 64, {"response": 1}, model=None,
                                                             asked_at=None)))
        replay(units)

    monkeypatch.setattr(before_after_replay, "_replay", watched)
    out = tmp / "caches.jsonl"
    before_after_replay.running_snapshot(processed["backup"], tmp / "work", out, jev_cache=cache)
    assert seen and set(seen) == {cache / "decisions"}
    meta, _ = before_after.load(out)
    answers = len(list(cache.glob("*.json"))) - 1  # the alias file is not an answer
    recorded = meta["answer_caches"]
    assert set(recorded) == {"jev", "openai_decisions"}  # every judgement service of the engine registry
    assert answers >= 1 and recorded["jev"]["path"] == str(cache) and recorded["jev"]["answers"] == answers
    assert recorded["openai_decisions"] == {"path": str(cache / "decisions"), "answers": 1, "versions": {}}
    assert meta["ocr_cache"] == {"path": str(ocr_cache), "files": 1}  # the one read, not the work copy
    assert gpt and set(gpt) == {(cache / "answers", answer_store.SKIPPED)}  # the named folder, read only
    gpt_facts = meta["gpt_answers"]
    assert {k: gpt_facts[k] for k in ("path", "answers")} == {"path": str(cache / "answers" / "openai"), "answers": 1}
    assert len(gpt_facts["digest"]) == 16  # names, sizes and change times: a replaced answer changes it


def test_every_judgement_service_of_the_registry_reads_its_own_cache(processed, monkeypatch) -> None:
    """284: the answer caches follow the engine registry's judgement services (`configs/engines.json` `judges`): a third
    service would be redirected by the named cache folder, guarded and recorded too, under its adapter's folder."""
    from jav.ai import engine as engines

    class ThirdAdapter(jev_mod.JevAdapter):
        provider, judge, cache_subdir = "third_provider", "third", "third"

    judges, provider, adapter = engines.judges, engines.judge_provider, engines.judge_adapter
    monkeypatch.setattr(engines, "judges", lambda: [*judges(), "third"])
    monkeypatch.setattr(engines, "judge_provider", lambda j: "third_provider" if j == "third" else provider(j))
    monkeypatch.setattr(engines, "judge_adapter", lambda j: ThirdAdapter if j == "third" else adapter(j))
    tmp, backup, cache = processed["tmp"], processed["backup"], processed["cache"]
    assert before_after_replay.answer_caches(cache) == {"jev": cache, "openai_decisions": cache / "decisions",
                                                        "third_provider": cache / "third"}
    seen: list[Path] = []
    replay = before_after_replay._replay

    def watched(units):
        with jev_mod.use_judge("third"):
            seen.append(Path(jev_mod.get_adapter().cache_dir))
        replay(units)

    monkeypatch.setattr(before_after_replay, "_replay", watched)
    out = tmp / "third.jsonl"
    before_after_replay.running_snapshot(backup, tmp / "work", out, jev_cache=cache)  # no answer of it: no stop
    assert seen and set(seen) == {cache / "third"}
    meta, _ = before_after.load(out)
    assert meta["answer_caches"]["third_provider"] == {"path": str(cache / "third"), "answers": 0, "versions": {}}
    _ledger_provider(backup, "third_provider")  # now the backup holds one of its answers, and its folder none
    assert before_after_replay.empty_caches(backup, cache) == [
        f"third_provider: {cache / 'third'} holds no answer, though the backup's ledger records 1 answered questions "
        "of that service"]


def test_the_diff_warns_when_two_replays_read_different_caches(tmp_path, capsys) -> None:
    """284 (W1): a view may differ because the replays read different caches (a folder, how many files it held, the
    concrete model of an alias); the diff says so first. Only the facts both records hold count: a static snapshot
    names no cache, and an older replay named the JEV cache's folder and models but counted its files otherwise."""
    pinned = {"jev-latest": {"model": "jev-1.14.0", "resolved_at": "2026-11-30T08:00:00+00:00"}}
    facts = {"answer_caches": {"jev": {"path": "a", "answers": 5, "versions": pinned},
                               "openai_decisions": {"path": "a/decisions", "answers": 2, "versions": {}}},
             "ocr_cache": {"path": "o", "files": 7}}
    other = {"answer_caches": {**facts["answer_caches"],
                               "openai_decisions": {"path": "a/decisions", "answers": 0, "versions": {}}},
             "ocr_cache": {"path": "p", "files": 7}}
    assert before_after_replay.cache_differences(facts, facts) == []
    assert before_after_replay.cache_differences(facts, other) == ["ocr cache path: o -> p",
                                                                   "openai_decisions cache answers: 2 -> 0"]
    assert before_after_replay.cache_differences({}, other) == []
    with_gpt = {**facts, "gpt_answers": {"path": "a/answers/openai", "answers": 3}}  # 291: GPT's kept answers
    assert before_after_replay.cache_differences(facts, with_gpt) == []  # a record before 291 names none
    assert before_after_replay.cache_differences(with_gpt, {**facts, "gpt_answers": {
        "path": "a/answers/openai", "answers": 4}}) == ["gpt_answers cache answers: 3 -> 4"]
    replaced = {**facts, "gpt_answers": {"path": "a/answers/openai", "answers": 3, "digest": "0123456789abcdef"}}
    assert before_after_replay.cache_differences(replaced, {**facts, "gpt_answers": {
        "path": "a/answers/openai", "answers": 3, "digest": "fedcba9876543210"}}) == [
        "gpt_answers cache digest: 0123456789abcdef -> fedcba9876543210"]  # the same count, an answer replaced
    resolved_again = {"jev-latest": {**pinned["jev-latest"], "resolved_at": "2026-12-01T08:00:00+00:00"}}
    later = {"answer_caches": {**facts["answer_caches"], "jev": {"path": "a", "answers": 5, "versions": resolved_again}},
             "ocr_cache": facts["ocr_cache"]}
    assert before_after_replay.cache_differences(facts, later) == []  # resolved again, to the same model
    moved = {"jev-latest": {"model": "jev-1.15.0", "resolved_at": "2026-12-01T08:00:00+00:00"}}
    later["answer_caches"]["jev"] = {"path": "a", "answers": 5, "versions": moved}
    assert before_after_replay.cache_differences(facts, later) == [
        "jev cache models: {'jev-latest': 'jev-1.14.0'} -> {'jev-latest': 'jev-1.15.0'}"]
    older = {"jev_cache": {"path": "a", "files": 6, "versions": pinned}}  # a replay recorded before 284
    assert before_after_replay.cache_differences(older, facts) == []
    assert before_after_replay.cache_differences(older, {**facts, "answer_caches": {
        "jev": {"path": "b", "answers": 5, "versions": pinned}}}) == ["jev cache path: a -> b"]
    # a replay of 284's first stage named the JEV and the Decisions cache by their own keys
    first_stage = {"jev_cache": facts["answer_caches"]["jev"], "decisions_cache": facts["answer_caches"]["openai_decisions"],
                   "ocr_cache": facts["ocr_cache"]}
    assert before_after_replay.cache_differences(first_stage, facts) == []
    assert before_after_replay.cache_differences(first_stage, other) == ["ocr cache path: o -> p",
                                                                        "openai_decisions cache answers: 2 -> 0"]
    files = []
    for name, meta in (("before", facts), ("after", other)):
        path = tmp_path / f"{name}.jsonl"
        path.write_text(json.dumps({"meta": {"kind": "replay", **meta}}) + "\n", encoding="utf-8")
        files.append(path)
    args = argparse.Namespace(before=str(files[0]), after=str(files[1]), places=20, show=10)
    assert maintenance_cli.cmd_before_after_diff(args) == 0  # no view differs: only the warning
    shown = capsys.readouterr().out
    assert shown.startswith("WARNING: the two replays read different caches")
    assert "openai_decisions cache answers: 2 -> 0" in shown
    assert "no difference" in shown


def test_the_gate_names_every_call_that_was_not_an_earlier_answer(tmp_path) -> None:
    rid = "run-aaaaaaaaaaaa"
    with store.use_store(tmp_path / "s.sqlite"):
        from jav.core import calls  # noqa: F401 - registers the call log's tables

        with store.connect() as c:
            insert = ("INSERT INTO invocations(run_id, step_id, attempt, provider, request_hash, budget_scope, status,"
                      " max_cost_usd, note, created_at) VALUES (?,?,1,?,?,?,?,?,?,?)")
            c.execute(insert, (f"{rid}:item-1", "jev:a", "jev", "h1", rid, "succeeded", "0", "reused_answer:5", "t"))
            c.execute(insert, (f"{rid}:item-1", "gpt:b", "openai", "h2", rid, "succeeded", "0.01", None, "t"))
            c.execute(insert, (f"{rid}:item-2-doc_detect", "jev:c", "jev", "h3", rid, "failed", "0.01", None, "t"))
            c.execute(insert, ("run-bbbbbbbbbbbb:item-1", "jev:d", "jev", "h4", "run-bbbbbbbbbbbb", "succeeded", "0.01", None, "t"))
        for flow_id, cached in ((f"{rid}:item-1", 1), (f"{rid}:item-1", 0), ("run-bbbbbbbbbbbb:item-1", 0)):
            store.ledger_add(run_id=flow_id, step="s", provider="jev", model="jev-1.13.0", input_tokens=1,
                             output_tokens=0, cost_usd=0.0, seconds=0.0, cached=bool(cached), cache_key="k",
                             config_hash=None)
        with store.connect() as c:
            found = before_after_replay.live_calls(c, [rid])
    assert [(f["source"], f["step"]) for f in found] == [("invocations", "gpt:b"), ("invocations", "jev:c"), ("ledger", "s")]


def _seed(path: Path) -> dict[str, str]:
    """Runs written straight into a store: a trial invoice run with ten documents, a live email run with an email and
    its two attachments plus a loose document, and a stopped run."""
    invoice = {"flow": "invoice"}
    email = {"flow": "document", "flows": {"email": "email"}}
    with store.use_store(path):
        a = work.create_workpackage(name="A", source_kind="folder", source_ref=None)
        b = work.create_workpackage(name="B", source_kind="mailbox", source_ref=None)
        with store.connect() as c:
            def run(run_id, wp, mode, status, recipe, items, created):
                c.execute("INSERT INTO runs(run_id, workpackage_id, dedup_key, mode, assignment_revision, recipe_id,"
                          " recipe_version, recipe_hash, recipe, params, input, input_hash, status, actor, created_at)"
                          " VALUES (?,?,?,?,1,'r','1','h',?,?,?,'i',?,'t',?)",
                          (run_id, wp, run_id, mode, json.dumps(recipe), json.dumps({"arm": "auto"}),
                           json.dumps({"items": items}), status, created))
                for item in items:
                    c.execute("INSERT INTO run_items(run_id, item_id, status, final_status, flow_run_id, updated_at)"
                              " VALUES (?,?,?,?,?,?)", (run_id, item["item_id"], "done", "done",
                                                        work_runs.flow_run_id(run_id, item["item_id"]), created))

            run("run-000000000001", a["id"], "shadow", "done", invoice,
                [{"item_id": f"doc-{n:02d}", "kind": "document", "source_path": f"C:/x/{n}.pdf", "sha256": "s"}
                 for n in range(10)], "2026-10-01T10:00:00+00:00")
            run("run-000000000002", b["id"], "apply", "done", email,
                [{"item_id": "mail-1", "kind": "email", "source_path": "C:/x/m/message.json", "sha256": "s"},
                 {"item_id": "att-1", "kind": "document", "source_path": "C:/x/m/a.pdf", "sha256": "s", "parent_item_id": "mail-1"},
                 {"item_id": "att-2", "kind": "document", "source_path": "C:/x/m/b.pdf", "sha256": "s", "parent_item_id": "mail-1"},
                 {"item_id": "loose-1", "kind": "document", "source_path": "C:/x/c.pdf", "sha256": "s"}],
                "2026-09-01T10:00:00+00:00")
            run("run-000000000003", a["id"], "apply", "cancelled", invoice,
                [{"item_id": f"stop-{n}", "kind": "document", "source_path": f"C:/x/s{n}.pdf", "sha256": "s"}
                 for n in range(3)], "2026-10-02T10:00:00+00:00")
    return {"a": a["id"], "b": b["id"]}


def test_the_sample_takes_every_stratum_once_then_shares_the_rest_by_size(tmp_path) -> None:
    path = tmp_path / "s.sqlite"
    _seed(path)
    with store.use_store(path), store.connect() as c:
        units = before_after_replay.sample(c, size=4)
        again = before_after_replay.sample(c, size=4)
        everything = before_after_replay.sample(c, size=100)
        documents = next(u for u in everything if u.run_id == "run-000000000001").stratum
        loose = next(u for u in everything if u.item_ids[0] == "loose-1").stratum
        to_documents = before_after_replay.sample(c, size=6, answered={documents})
        to_loose = before_after_replay.sample(c, size=6, answered={loose})
    assert units == again
    assert all(u.run_id != "run-000000000003" for u in everything)  # a stopped run is left out
    assert len(everything) == 10 + 2  # ten documents; the email with its attachments; the loose document
    assert sum(len(u.item_ids) for u in everything) == 14
    strata = {u.stratum for u in units}
    assert strata == {u.stratum for u in everything}  # every stratum is in the small sample too
    assert len(units) == 4
    mail = next(u for u in everything if u.item_ids[0] == "mail-1")
    assert mail.item_ids == ("mail-1", "att-1", "att-2")
    # the second round: beyond its first unit, only an answered stratum gets more (the loose one has no more)
    assert [u.run_id for u in to_documents].count("run-000000000001") == 4 and len(to_documents) == 6
    assert [u.run_id for u in to_loose].count("run-000000000001") == 1 and len(to_loose) == 3
    # three strata, one each and the fourth to the largest; in the order the runs were made, then the items' order
    assert [(u.run_id, u.item_ids[0]) for u in units][:2] == [("run-000000000002", "mail-1"), ("run-000000000002", "loose-1")]
    assert [u.run_id for u in units][2:] == ["run-000000000001"] * 2


def test_inside_offline_no_request_leaves_and_everything_is_put_back(tmp_path) -> None:
    from jav.documents import ocr
    from jav.core.config import API_KEY_ENV_VARS, OPENAI_KEY_ENV_VAR

    environment, cache = dict(os.environ), ocr.CACHE_DIR
    with before_after_replay.offline(tmp_path):  # the real check: a request to a provider fails at the closed port
        assert os.environ[OPENAI_KEY_ENV_VAR] == before_after_replay.PLACEHOLDER_KEY
        assert all(os.environ[name] == before_after_replay.PLACEHOLDER_KEY for name in API_KEY_ENV_VARS)
        assert os.environ["HTTPS_PROXY"] == before_after_replay.CLOSED_PROXY
        assert ocr.CACHE_DIR == tmp_path / "ocr-cache"
        # 281: the Azure client's own opener goes to the closed port too (refused there, not a name lookup that failed)
        with pytest.raises(urllib.error.URLError) as raised:
            azure_di._urlopen(urllib.request.Request("https://example.invalid/"), timeout=5)
        assert isinstance(raised.value.reason, ConnectionRefusedError), raised.value.reason
    assert dict(os.environ) == environment and ocr.CACHE_DIR == cache


_URLLIB_ENTRIES = {"urllib": (urllib.request, "urlopen"), "the Azure client": (azure_di, "_urlopen")}


def _refusing_probes(monkeypatch, *, but: str | None = None) -> None:
    """Every probe but `but` is refused as at the closed port, so only the probe under test decides, even on a machine
    where something listens on that port (281)."""
    import httpx2

    def refused_urllib(request, timeout):
        raise urllib.error.URLError(ConnectionRefusedError(10061, "refused"))

    def refused_httpx2(self, url, **kwargs):
        raise _connect_error(ConnectionRefusedError(10061, "refused"))

    for entry, target in _URLLIB_ENTRIES.items():
        if entry != but:
            monkeypatch.setattr(*target, refused_urllib)
    if but != "httpx2":
        monkeypatch.setattr(httpx2.Client, "get", refused_httpx2)


@pytest.mark.parametrize("entry", list(_URLLIB_ENTRIES))
@pytest.mark.parametrize("reached", ["answered", "http_error"])
def test_offline_does_not_start_when_a_urllib_entry_reaches_the_network(tmp_path, monkeypatch, entry, reached) -> None:
    """281: urllib's own entry and the Azure client's opener are both probed. Were either not sent to the closed port,
    the replay must not start: an answer, or an HTTP error, means the request left. Everything is put back."""
    def reaching(request, timeout):
        if reached == "answered":
            return io.BytesIO(b"{}")
        raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, io.BytesIO(b""))

    _refusing_probes(monkeypatch, but=entry)
    monkeypatch.setattr(*_URLLIB_ENTRIES[entry], reaching)
    environment = dict(os.environ)
    with pytest.raises(before_after.SnapshotError, match=f"the network is open for {entry}"):
        with before_after_replay.offline(tmp_path):
            pass
    assert dict(os.environ) == environment


def _as_urllib_raises(reason: OSError) -> None:
    """Raises `URLError` as urllib does: while it handles the socket's error, so that error is its context too."""
    try:
        raise reason
    except OSError as err:
        raise urllib.error.URLError(err)  # urllib's own form, without `from`


def _raises(error: BaseException) -> None:
    raise error


URLLIB_FAILURES = {  # how the probe failed, and the cause its refusal must name (none of it in the earlier message)
    "timeout": (lambda: _as_urllib_raises(TimeoutError("timed out")), "URLError; TimeoutError: timed out"),
    "lookup": (lambda: _as_urllib_raises(OSError("no such host")), "URLError; OSError: no such host"),
    "text_reason": (lambda: _raises(urllib.error.URLError("a reason that is no error")),
                    "URLError: <urlopen error a reason that is no error>"),
    "reset": (lambda: _raises(ConnectionResetError("reset while the answer was read")),
              "ConnectionResetError: reset while the answer was read"),
}


@pytest.mark.parametrize("entry", list(_URLLIB_ENTRIES))
@pytest.mark.parametrize("failure", list(URLLIB_FAILURES))
def test_offline_does_not_start_when_the_probe_fails_otherwise_than_at_the_closed_port(tmp_path, monkeypatch, entry,
                                                                                       failure) -> None:
    """281: only a connection refused at the closed port proves that nothing left; a timeout, a failed lookup or a
    reset while the answer was read may follow a request that did. The refusal names the failure and its cause."""
    make, expected = URLLIB_FAILURES[failure]

    def failing(request, timeout):
        make()

    _refusing_probes(monkeypatch, but=entry)
    monkeypatch.setattr(*_URLLIB_ENTRIES[entry], failing)
    environment = dict(os.environ)
    with pytest.raises(before_after.SnapshotError, match=f"the network check for {entry} failed otherwise") as raised:
        with before_after_replay.offline(tmp_path):
            pass
    assert dict(os.environ) == environment
    assert f"({expected})" in str(raised.value)


def _connect_error(cause: BaseException) -> Exception:
    import httpx2

    error = httpx2.ConnectError("the probe failed")
    error.__cause__ = cause
    return error


def _as_the_library_raises(cause: BaseException) -> Exception:
    """The chain the library builds: httpx2's error raised from httpcore2's, which the connection pool re-raised
    `from None`, so the socket error is a suppressed context two levels down."""
    import httpcore2

    lower = httpcore2.ConnectError("the connection failed")
    lower.__context__ = cause
    lower.__suppress_context__ = True
    return _connect_error(lower)


@pytest.mark.parametrize("failure", ["read_timeout", "read_error", "remote_protocol", "connect_lookup",
                                     "connect_lookup_as_raised"])
def test_offline_does_not_start_when_the_httpx2_probe_fails_otherwise_than_at_the_closed_port(tmp_path, monkeypatch,
                                                                                              failure) -> None:
    """281: the JEV and OpenAI clients' library too: only a connection refused at the closed port proves that nothing
    left; a timeout or a reset while the answer was read, or a name that could not be looked up, may not."""
    import httpx2

    def wrapped(error: Exception, cause: BaseException) -> Exception:  # as httpcore2 maps a socket error: `from` it
        error.__cause__ = cause
        return error

    errors = {"read_timeout": lambda: wrapped(httpx2.ReadTimeout("read"), TimeoutError("timed out")),
              "read_error": lambda: wrapped(httpx2.ReadError("read"), ConnectionResetError("reset")),
              "remote_protocol": lambda: httpx2.RemoteProtocolError("broken answer"),
              "connect_lookup": lambda: _connect_error(OSError("no such host")),
              "connect_lookup_as_raised": lambda: _as_the_library_raises(OSError("no such host"))}

    def failing(self, url, **kwargs):
        raise errors[failure]()

    _refusing_probes(monkeypatch, but="httpx2")
    monkeypatch.setattr(httpx2.Client, "get", failing)
    environment = dict(os.environ)
    with pytest.raises(before_after.SnapshotError, match="the network check for httpx2 failed otherwise") as raised:
        with before_after_replay.offline(tmp_path):
            pass
    assert dict(os.environ) == environment
    # 281: the library's failure (the stage it failed at) and its innermost cause are both named
    expected = {"read_timeout": "ReadTimeout; TimeoutError: timed out", "read_error": "ReadError; ConnectionResetError: reset",
                "remote_protocol": "RemoteProtocolError: broken answer",
                "connect_lookup": "ConnectError; OSError: no such host",
                "connect_lookup_as_raised": "ConnectError; OSError: no such host"}
    assert f"({expected[failure]})" in str(raised.value)


def test_the_probe_failure_is_masked_and_cut(tmp_path, monkeypatch) -> None:
    """281: the cause a refusal names goes through the shared error line: a key in it is masked before the cut, and a
    long one is cut to 200 characters."""
    import httpx2

    from jav.core import applog
    from tests.test_secret_redaction_075 import FAKE_KEY

    monkeypatch.setenv("JAV_TEST_API_KEY", FAKE_KEY)
    applog.reset_secrets()
    inner = OSError(f"no such host Bearer {FAKE_KEY} " + "y" * 400)

    def failing(self, url, **kwargs):
        raise _as_the_library_raises(inner)

    _refusing_probes(monkeypatch, but="httpx2")
    monkeypatch.setattr(httpx2.Client, "get", failing)
    try:
        with pytest.raises(before_after.SnapshotError) as raised:
            with before_after_replay.offline(tmp_path):
                pass
    finally:
        applog.reset_secrets()
    text = str(raised.value)
    assert FAKE_KEY not in text and "OSError: no such host Bearer ***" in text
    cause = text.split("(ConnectError; ", 1)[1].rsplit("): the replay does not start", 1)[0]
    assert len(cause) == 200 and cause.endswith("y")


def test_a_connection_refused_deep_in_the_chain_counts_as_refused() -> None:
    assert before_after_replay._refused(_connect_error(ConnectionRefusedError(10061, "refused")))
    assert not before_after_replay._refused(_connect_error(OSError("no such host")))
    two_levels = _connect_error(_connect_error(ConnectionRefusedError(10061, "refused")))  # as httpx2 wraps httpcore2
    assert before_after_replay._refused(two_levels)
    by_context = _connect_error(OSError("wrapped"))
    by_context.__cause__.__context__ = ConnectionRefusedError(10061, "refused")  # raised while handling, not from
    assert before_after_replay._refused(by_context)
    hidden = _connect_error(OSError("the pool's connect error"))
    hidden.__cause__.__context__ = ConnectionRefusedError(10061, "refused")
    hidden.__cause__.__suppress_context__ = True  # as httpcore2's pool re-raises it `from None`: still the refusal
    assert before_after_replay._refused(hidden)
    looping = _connect_error(OSError("a loop"))
    looping.__cause__.__cause__ = looping  # a chain that comes back to itself ends, without a refusal
    assert not before_after_replay._refused(looping)


def test_random_identifiers_repeat_per_item_inside_a_replay_only() -> None:
    import uuid

    from jav.documents import native_results
    from jav.documents.readers import pipeline

    real = uuid.uuid4
    with before_after_replay._fixed_ids() as ids:
        ids.item("run-a:item-1")
        first = [uuid.uuid4(), native_results.uuid4(), pipeline.uuid4()]
        ids.item("run-a:item-2")
        other = uuid.uuid4()
        ids.item("run-a:item-1")
        again = [uuid.uuid4(), native_results.uuid4(), pipeline.uuid4()]
    assert first == again and len(set(first)) == 3 and other not in first
    assert all(u.version == 4 for u in first)
    assert uuid.uuid4 is real and native_results.uuid4 is real and pipeline.uuid4 is real
    assert uuid.uuid4() != uuid.uuid4()


def test_the_queue_hands_over_one_given_job(tmp_path) -> None:
    with store.use_store(tmp_path / "q.sqlite"):
        first = queue.enqueue("run_item", run_id="r", payload={"n": 1}, dedup_key="a")
        later = queue.enqueue("run_item", run_id="r", payload={"n": 2}, dedup_key="b", delay_s=3600)
        claimed = queue.claim_job(later.id, "w")  # not yet available to the worker; a replay takes it anyway
        assert claimed is not None and claimed.id == later.id and claimed.status == "claimed"
        assert queue.claim_job(later.id, "w") is None  # already claimed
        assert queue.claim("w").id == first.id
