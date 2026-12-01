"""285 (S3, the last writer no longer wins): a package's own settings (its name, owner, visibility and scope), its
deletion, the user list and the watched folders are saved against the version the person's page read. A change made
meanwhile is refused (409, `revision_conflict`) and nothing is written; a call that names no version (a script's own)
is not checked. Renaming a package never steps the version of a run's input. Synthetic data, no AI call."""

from __future__ import annotations

from pathlib import Path

import pytest

from jav.app import app_settings, package_scope, work
from jav.core import store
from tests import test_api
from tests.test_api import HUMAN, _ready_wp

env = test_api.env


def _wp(c, folder) -> dict:
    return c.get(f"/api/workpackages/{_ready_wp(c, folder)['id']}").json()["workpackage"]


def _conflict(r) -> None:
    assert r.status_code == 409, r.text
    assert r.json()["error"] == "revision_conflict"


def test_a_package_starts_at_its_own_settings_first_version_and_each_change_steps_it(env):
    c = env["client"]
    wp = _wp(c, env["folder"])
    assert wp["meta_revision"] == 0
    r = c.post(f"/api/workpackages/{wp['id']}/rename", headers=HUMAN, json={"name": "Renamed", "expected_meta_revision": 0})
    assert r.status_code == 200, r.text
    after = r.json()["workpackage"]
    assert (after["name"], after["meta_revision"]) == ("Renamed", 1)
    assert after["revision"] == wp["revision"]  # a run's input is not out of date because of a new name


@pytest.mark.parametrize("path, body", [
    ("rename", {"name": "Someone else's name"}),
    ("owner", {"owner": None}),
    ("archive", {}),
    ("restore", {}),
    ("scope", {"period_start": "2026-01-01", "period_end": "2026-01-31"}),
    ("scope/clear", {}),
])
def test_a_change_against_an_older_version_is_refused_and_writes_nothing(env, path, body):
    c = env["client"]
    wp = _wp(c, env["folder"])
    assert c.post(f"/api/workpackages/{wp['id']}/rename", headers=HUMAN,
                  json={"name": "Changed meanwhile", "expected_meta_revision": 0}).status_code == 200
    before = c.get(f"/api/workpackages/{wp['id']}").json()["workpackage"]
    events = len(work.workpackage_events(wp["id"]))
    _conflict(c.post(f"/api/workpackages/{wp['id']}/{path}", headers=HUMAN, json={**body, "expected_meta_revision": 0}))
    after = c.get(f"/api/workpackages/{wp['id']}").json()["workpackage"]
    assert after == before and len(work.workpackage_events(wp["id"])) == events
    assert package_scope.stored(wp["id"]) is None


@pytest.mark.parametrize("path, body", [
    ("owner", {"owner": None}),
    ("archive", {}),
    ("scope", {"period_start": "2026-01-01", "period_end": "2026-01-31"}),
])
def test_a_change_against_the_version_read_goes_through_and_steps_it(env, path, body):
    c = env["client"]
    wp = _wp(c, env["folder"])
    r = c.post(f"/api/workpackages/{wp['id']}/{path}", headers=HUMAN, json={**body, "expected_meta_revision": 0})
    assert r.status_code == 200, r.text
    assert r.json()["workpackage"]["meta_revision"] == 1


def test_clearing_the_scope_and_restoring_step_the_version_too(env):
    c = env["client"]
    wp = _wp(c, env["folder"])
    for n, (path, body) in enumerate([("scope", {"period_start": "2026-01-01", "period_end": "2026-01-31"}),
                                      ("scope/clear", {}), ("archive", {}), ("restore", {})]):
        r = c.post(f"/api/workpackages/{wp['id']}/{path}", headers=HUMAN, json={**body, "expected_meta_revision": n})
        assert r.status_code == 200, (path, r.text)
        assert r.json()["workpackage"]["meta_revision"] == n + 1
    assert package_scope.stored(wp["id"]) is None


def test_a_call_that_names_no_version_is_not_checked(env):
    """A script's own call (and an earlier interface) is let through, and still steps the version."""
    c = env["client"]
    wp = _wp(c, env["folder"])
    for n in range(2):
        r = c.post(f"/api/workpackages/{wp['id']}/rename", headers=HUMAN, json={"name": f"Name {n}"})
        assert r.status_code == 200 and r.json()["workpackage"]["meta_revision"] == n + 1


def test_a_change_the_system_makes_puts_a_persons_older_page_out_of_date(env):
    """A routing or a clean-up names no version, yet a person's page read before it is refused afterwards."""
    c = env["client"]
    wp = _wp(c, env["folder"])
    package_scope.set_scope(wp["id"], party_id=None, period_start="2026-02-01", period_end="2026-02-28", role_name=None,
                            actor="machine")
    _conflict(c.post(f"/api/workpackages/{wp['id']}/rename", headers=HUMAN, json={"name": "Late", "expected_meta_revision": 0}))
    assert work.get(wp["id"])["name"] == wp["name"]


def test_a_scope_the_system_writes_or_takes_away_puts_a_persons_older_page_out_of_date(env):
    """Every writer of the scope steps the version (a case step binding its package, a process adopting one)."""
    c = env["client"]
    wp = _wp(c, env["folder"])
    with store.connect() as conn:
        store.begin_immediate(conn)
        package_scope.save(conn, wp["id"], parts={"owner": "case:synthetic"}, actor="machine")
    assert work.get(wp["id"])["meta_revision"] == 1
    _conflict(c.post(f"/api/workpackages/{wp['id']}/rename", headers=HUMAN, json={"name": "Late", "expected_meta_revision": 0}))
    with store.connect() as conn:
        store.begin_immediate(conn)
        assert package_scope.remove(conn, wp["id"])
        assert not package_scope.remove(conn, wp["id"])  # nothing left to take away: no step
    assert work.get(wp["id"])["meta_revision"] == 2
    _conflict(c.post(f"/api/workpackages/{wp['id']}/rename", headers=HUMAN, json={"name": "Late", "expected_meta_revision": 1}))


def _bare_wp(c, folder) -> dict:
    """A package without runs (it can be deleted), with its items."""
    r = c.post("/api/workpackages", headers=HUMAN, json={"folder": str(folder), "name": "To delete"})
    assert r.status_code == 201, r.text
    return r.json()["workpackage"]


def test_deletion_against_older_items_or_settings_is_refused_and_keeps_the_package(env):
    c = env["client"]
    wp = _bare_wp(c, env["folder"])
    _conflict(c.post(f"/api/workpackages/{wp['id']}/delete", headers=HUMAN,
                     json={"expected_revision": wp["revision"] + 1, "expected_meta_revision": 0}))
    _conflict(c.post(f"/api/workpackages/{wp['id']}/delete", headers=HUMAN,
                     json={"expected_revision": wp["revision"], "expected_meta_revision": 1}))
    assert work.get(wp["id"])["name"] == "To delete"
    assert "delete" not in [e["action"] for e in work.workpackage_events(wp["id"])]
    r = c.post(f"/api/workpackages/{wp['id']}/delete", headers=HUMAN,
               json={"expected_revision": wp["revision"], "expected_meta_revision": 0})
    assert r.status_code == 200, r.text
    with pytest.raises(KeyError):
        work.get(wp["id"])


@pytest.mark.parametrize("path, body", [
    ("rename", {"name": "x", "expected_meta_revision": -1}),
    ("delete", {"expected_revision": -1}),
])
def test_a_version_that_is_not_a_count_is_refused(env, path, body):
    c = env["client"]
    wp = _bare_wp(c, env["folder"])
    r = c.post(f"/api/workpackages/{wp['id']}/{path}", headers=HUMAN, json=body)
    assert r.status_code == 422, r.text
    assert work.get(wp["id"])["name"] == "To delete"


# --- the lists -----------------------------------------------------------------------------------------------


def test_the_user_list_is_saved_against_the_version_read(env):
    c = env["client"]
    first = c.get("/api/settings/users").json()
    r = c.put("/api/settings/users", json={"users": ["Minta Anna"], "expected_version": first["version"]})
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["version"] == c.get("/api/settings/users").json()["version"] != first["version"]
    stale = c.put("/api/settings/users", headers={"X-Actor": "Minta%20Anna"},
                  json={"users": ["Minta Anna", "Teszt Elek"], "expected_version": first["version"]})
    _conflict(stale)
    assert c.get("/api/settings/users").json()["users"] == ["Minta Anna"]
    ok = c.put("/api/settings/users", headers={"X-Actor": "Minta%20Anna"},
               json={"users": ["Minta Anna", "Teszt Elek"], "expected_version": saved["version"]})
    assert ok.status_code == 200 and ok.json()["users"] == ["Minta Anna", "Teszt Elek"]


def test_the_user_lists_version_follows_its_names_not_their_order(env):
    assert app_settings.users_version(["B", "A"]) == app_settings.users_version(["A", "B"]) != app_settings.users_version(["A"])


def test_a_user_list_saved_without_a_version_is_not_checked(env):
    with store.use_store(env["db"]):
        app_settings.save_users(["Minta Anna"])
        assert app_settings.save_users(["Teszt Elek"]) == ["Teszt Elek"]


def test_the_folder_list_is_saved_against_the_version_read(env):
    c = env["client"]
    first = c.get("/api/settings/folders").json()
    folder = {"path": str(env["folder"]), "name": "Inbox"}
    r = c.put("/api/settings/folders", headers=HUMAN, json={"folders": [folder], "expected_version": first["version"]})
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["version"] == c.get("/api/settings/folders").json()["version"] != first["version"]
    stale = c.put("/api/settings/folders", headers=HUMAN,
                  json={"folders": [{**folder, "name": "Late"}], "expected_version": first["version"]})
    _conflict(stale)
    assert [f["name"] for f in c.get("/api/settings/folders").json()["folders"]] == ["Inbox"]
    [made] = saved["folders"]
    ok = c.put("/api/settings/folders", headers=HUMAN,
               json={"folders": [{**folder, "id": made["id"], "name": "Renamed"}], "expected_version": saved["version"]})
    assert ok.status_code == 200 and [f["name"] for f in ok.json()["folders"]] == ["Renamed"]


def test_the_worker_checking_a_folder_does_not_put_the_page_out_of_date(env):
    """The version is what a person sets; the worker's check times and results are left out."""
    c = env["client"]
    saved = c.put("/api/settings/folders", headers=HUMAN, json={"folders": [{"path": str(env["folder"])}]}).json()
    with store.connect() as conn:
        conn.execute("UPDATE watched_folders SET last_at=?, next_at=?, last_status='ok', last_result=?",
                     ("2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z", '{"new": 3}'))
    assert c.get("/api/settings/folders").json()["version"] == saved["version"]
    [made] = saved["folders"]
    r = c.put("/api/settings/folders", headers=HUMAN,
              json={"folders": [{"id": made["id"], "path": str(env["folder"]), "enabled": False}],
                    "expected_version": saved["version"]})
    assert r.status_code == 200, r.text


def test_a_worker_check_finished_while_the_list_is_saved_is_kept(env):
    """The worker's check time and result are taken as they are under the save's write lock, not as first read."""
    first = app_settings.save_folders([app_settings.WatchedFolder(path=str(env["folder"]))], check_dir=lambda raw: Path(raw))
    [made] = first

    def checked_meanwhile(raw: str) -> Path:  # the worker's check lands after the list was read, before the lock
        with store.connect() as conn:
            conn.execute("UPDATE watched_folders SET last_at=?, last_status='ok', last_result=?",
                         ("2026-12-01T10:00:00Z", '{"new": 3}'))
        return Path(raw)

    [kept] = app_settings.save_folders([app_settings.WatchedFolder(id=made["id"], path=str(env["folder"]), name="Renamed")],
                                       check_dir=checked_meanwhile, expected_version=app_settings.folders_version(first))
    assert (kept["name"], kept["last_at"], kept["last_result"]) == ("Renamed", "2026-12-01T10:00:00Z", {"new": 3})


def test_a_list_version_must_look_like_one(env):
    c = env["client"]
    r = c.put("/api/settings/users", json={"users": [], "expected_version": "not-a-version"})
    assert r.status_code == 422


def test_only_a_packages_two_versions_can_be_read_or_stepped(env):
    """The shared helper takes the column by name: anything but the two versions is refused before any SQL runs, a real
    column (whose SELECT would succeed) and a missing one (whose SELECT would fail with another error) alike."""
    c = env["client"]
    wp = _wp(c, env["folder"])
    for column in ("name", "no_such_column"):
        with store.connect() as conn, pytest.raises(ValueError, match="not a version of a work package"):
            work._versioned(conn, wp["id"], column, None, step=False)
