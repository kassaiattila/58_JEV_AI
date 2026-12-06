"""320 (batch scan split): the local service's and the command line's ways to look at a PDF item's suggestion and split,
to split it and to undo the split. Invented PDFs, no paid call."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jav.app import item_split, split_suggestions, work
from jav.cli import work_cli
from jav.core import store
from jav.service import api
from tests.pdfgen import write_mixed_pdf

HUMAN = {"X-Actor": "teszt.elek"}


@pytest.fixture
def env(tmp_path: Path, monkeypatch, intake_follow_ups):
    root = tmp_path / "root"
    folder = root / "incoming"
    folder.mkdir(parents=True)
    write_mixed_pdf(folder / "scan.pdf", [("text", ["Page 1 of 1", "INVOICE", "Number: MINTA-001"]),
                                          ("text", ["Page 1 of 1", "INVOICE", "Number: MINTA-002"]),
                                          ("text", ["."])])
    monkeypatch.setenv("JAV_API_ROOTS", str(root))
    db = tmp_path / "split.sqlite"
    client = TestClient(api.create_app(store_path=db), base_url="http://127.0.0.1:8930")
    with store.use_store(db):
        r = client.post("/api/workpackages", headers=HUMAN, json={"folder": str(folder), "name": "Batch scan"})
        assert r.status_code == 201, r.text
        wp = r.json()["workpackage"]
        yield {"client": client, "wp": wp, "item": wp["items"][0]["item_id"]}


def _url(env, tail: str = "") -> str:
    return f"/api/workpackages/{env['wp']['id']}/items/{env['item']}/split{tail}"


def test_the_view_shows_the_pages_and_the_suggestion_once_it_is_made(env) -> None:
    c = env["client"]
    view = c.get(_url(env)).json()
    assert view["page_count"] == 3 and view["split"] is None and view["part_of"] is None
    assert view["suggestion"]["state"] == "queued"  # the intake queued it
    split_suggestions.process(env["wp"]["id"], env["item"])
    view = c.get(_url(env)).json()
    assert view["suggestion"]["state"] == "done" and view["suggestion"]["suggestion"]["several"]


def test_a_person_splits_and_undoes_through_the_service(env) -> None:
    c = env["client"]
    body = {"expected_revision": env["wp"]["revision"], "parts": [[1], [2]], "left_out": {"3": "blank page"}}
    assert c.post(_url(env), json=body).status_code in (401, 403, 422)  # nobody named: refused
    r = c.post(_url(env), headers=HUMAN, json=body)
    assert r.status_code == 200, r.text
    after = r.json()["workpackage"]
    split = item_split.active(env["wp"]["id"])[env["item"]]
    assert split["created_by"] == "teszt.elek" and split["left_out"] == {3: "blank page"}
    part = split["parts"][1]["item_id"]
    assert c.get(f"/api/workpackages/{env['wp']['id']}/items/{part}/split").json()["part_of"] == {
        "original": env["item"], "pages": [2]}
    stale = c.post(_url(env), headers=HUMAN, json={**body, "parts": [[1, 2]], "left_out": {"3": "blank"}})
    assert stale.status_code == 409  # the page was read before the split
    undo = c.post(_url(env, "/undo"), headers=HUMAN, json={"expected_revision": after["revision"], "reason": "one document"})
    assert undo.status_code == 200, undo.text
    assert item_split.active(env["wp"]["id"]) == {}


@pytest.mark.parametrize("body, status", [
    ({"parts": [[1], [2]]}, 422),  # page 3 is not accounted for
    ({"parts": [[1, 3], [2]]}, 422),  # not pages that follow one another
    ({"parts": [[0], [1, 2, 3]]}, 422),  # not a page
    ({"parts": [[1], [2]], "left_out": {"3": ""}}, 422),  # a reason is required
    ({"parts": [[1], [2, 3]], "extra": 1}, 422),
])
def test_a_wrong_plan_is_refused_with_its_reason(env, body, status) -> None:
    r = env["client"].post(_url(env), headers=HUMAN, json={"expected_revision": env["wp"]["revision"], **body})
    assert r.status_code == status, r.text
    assert item_split.active(env["wp"]["id"]) == {}


def test_the_command_line_shows_splits_and_undoes(env, capsys) -> None:
    parser = work_cli.argparse.ArgumentParser()
    sub = parser.add_subparsers()
    work_cli.register(sub)

    def run(*argv: str) -> int:
        args = parser.parse_args(list(argv))
        return args.fn(args)

    wp_id, item = env["wp"]["id"], env["item"]
    assert run("wp-split", wp_id, item) == 0
    assert "3 page(s)" in capsys.readouterr().out
    assert run("wp-split", wp_id, item, "--parts", "1,2", "--leave-out", "3=blank page", "--actor", "cli-tester") == 0
    assert "Split into 2 part(s)" in capsys.readouterr().out
    assert item_split.active(wp_id)[item]["created_by"] == "cli-tester"
    assert run("wp-split", wp_id, item, "--json") == 0
    assert json.loads(capsys.readouterr().out)["split"]["left_out"] == {"3": "blank page"}
    assert run("wp-split", wp_id, item, "--parts", "1-x") == 2
    assert run("wp-split", wp_id, item, "--undo") == 2  # no reason
    assert run("wp-split", wp_id, item, "--undo", "--reason", "one document") == 0
    assert item_split.active(wp_id) == {} and len(work.get(wp_id)["items"]) == 1


def _rows(env, removed: bool = False) -> tuple[list[dict], list[dict]]:
    scope = {"workpackage_id": env["wp"]["id"], **({"removed": "1"} if removed else {})}
    answer = env["client"].post("/api/datasets/workpackage_items/query", json={"scope": scope, "query": {}}).json()
    return answer["columns"], answer["rows"]


def test_the_item_list_shows_the_split_signal_only_where_there_is_one(env) -> None:
    columns, rows = _rows(env)
    assert "split" not in [c["key"] for c in columns]  # nothing to say yet: no column
    split_suggestions.process(env["wp"]["id"], env["item"])
    columns, rows = _rows(env)
    keys = [c["key"] for c in columns]
    assert keys[keys.index("state") + 1:keys.index("state") + 3] == ["split", "split_parts"]
    assert (rows[0]["split"], rows[0]["split_parts"], rows[0]["_pages"]) == ("suggested", 2, 3)
    c = env["client"]
    r = c.post(_url(env), headers=HUMAN, json={"expected_revision": env["wp"]["revision"], "parts": [[1], [2]],
                                               "left_out": {"3": "blank page"}})
    assert r.status_code == 200, r.text
    _columns, rows = _rows(env)
    by_id = {row["item_id"]: row for row in rows}
    original = by_id.pop(env["item"])
    assert (original["state"], original["split"], original["split_parts"]) == ("split", "split", 2)
    assert [(row["split"], row["split_parts"]) for row in by_id.values()] == [("part", None), ("part", None)]
    undo = c.post(_url(env, "/undo"), headers=HUMAN, json={"expected_revision": r.json()["workpackage"]["revision"],
                                                          "reason": "one document"})
    assert undo.status_code == 200, undo.text
    _columns, rows = _rows(env, removed=True)
    assert {(row["state"], row["split"]) for row in rows} == {("pending", "suggested"), ("removed", None)}


def test_the_package_s_tally_counts_a_split_original_as_split(env) -> None:
    from jav.app import work_views

    c = env["client"]
    assert work_views.item_counts(work.get(env["wp"]["id"])) == {"pending": 1}
    r = c.post(_url(env), headers=HUMAN, json={"expected_revision": env["wp"]["revision"], "parts": [[1], [2, 3]]})
    assert r.status_code == 200, r.text
    assert r.json()["item_counts"] == {"split": 1, "pending": 2}


def test_the_command_line_refuses_conflicting_options(env, capsys) -> None:
    parser = work_cli.argparse.ArgumentParser()
    work_cli.register(parser.add_subparsers())

    def run(*argv: str) -> int:
        args = parser.parse_args(list(argv))
        return args.fn(args)

    wp_id, item = env["wp"]["id"], env["item"]
    assert run("wp-split", wp_id, item, "--leave-out", "3=blank") == 2
    assert item_split.active(wp_id) == {}
    assert "--leave-out needs --parts" in capsys.readouterr().out
    assert run("wp-split", wp_id, item, "--parts", "1,2-3") == 0
    assert run("wp-split", wp_id, item, "--undo", "--reason", "x", "--parts", "1,2") == 2  # which one was meant?
    assert item_split.active(wp_id)[item]["version"] == 1  # the split stays


def test_the_command_line_names_a_refusal_of_the_view(env, monkeypatch, capsys) -> None:
    parser = work_cli.argparse.ArgumentParser()
    work_cli.register(parser.add_subparsers())

    def gone(*_a, **_k):
        raise work.RevisionConflict("the source file changed or disappeared since it was added")

    monkeypatch.setattr(item_split, "view", gone)
    args = parser.parse_args(["wp-split", env["wp"]["id"], env["item"]])
    assert args.fn(args) == 2
    assert "refused: the source file changed" in capsys.readouterr().out
