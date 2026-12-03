"""The settings' addresses of the local service (195, plan G-tidy R4; 057: until then in `jav/service/api.py` `create_app`).

Plain-language summary: the addresses of the settings pages: the user list, the watched work folders (and scanning one
now), the output folder of the named copies, and the application's AI engine. A folder is checked like any typed
path. They moved here from `jav/service/api.py` as they were: the same paths, request models and answers, in the same order.
`jav.service.api.create_app` adds this module last, before the unknown address's answer.

Layer: UI/CLI (the local service) → `jav.app.app_settings`.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from fastapi import Path as PathParam
from pydantic import Field

from jav.ai import engine as engines
from jav.core import identity, overall_budget
from jav.app import app_settings, work_views
from jav.service.service_shared import Empty, In, actor_unless_first_users, allowed_roots, checked_path, human_actor

log = logging.getLogger("jav.service.api")


# 285 (S3): the version of a list the page read (`app_settings.users_version`, `folders_version`); left out: not checked
ListVersion = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]


class SaveUsers(In):
    users: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=200)]
    expected_version: ListVersion | None = None


class SaveFolders(In):
    folders: Annotated[list[app_settings.WatchedFolder], Field(max_length=50)]
    expected_version: ListVersion | None = None


class SaveOutputFolder(In):
    path: str | None = Field(default=None, max_length=1024)  # empty: no output folder


class SaveEngine(In):
    engine: engines.EngineId  # 160-D/265: an engine of configs/engines.json


# 289: an amount as the person typed it (a decimal point or comma); the core checks it is a number
Amount = Annotated[str, Field(min_length=1, max_length=24)]
Reason = Annotated[str, Field(min_length=1, max_length=500)]
BudgetId = Annotated[str, PathParam(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class SetOverallBudget(In):
    usd: Amount
    note: Reason
    expected_version: Annotated[int, Field(ge=0)] | None = None  # the active version the page read; 0: none set


class CorrectOverallBudget(In):
    usd: Amount
    note: Reason


def routes(app: FastAPI, r: str) -> None:
    """The settings' addresses under the service's prefix `r`."""

    # --- settings (057): users, watched work folders ---

    @app.get(r + "/settings/users")
    def settings_users() -> dict[str, Any]:
        names = app_settings.users()
        return {"users": names, "version": app_settings.users_version(names)}

    @app.put(r + "/settings/users")
    def settings_save_users(body: SaveUsers, who: Annotated[identity.Actor | None, Depends(actor_unless_first_users)]) -> dict[str, Any]:
        saved = app_settings.save_users(body.users, expected_version=body.expected_version)
        log.info("user list saved by %s: %d names", who.name if who else "(first setup)", len(saved))  # 066 Á35
        return {"users": saved, "version": app_settings.users_version(saved)}

    @app.get(r + "/settings/folders")
    def settings_folders() -> dict[str, Any]:
        rows = app_settings.folders()
        return work_views.jsonable({"folders": rows, "version": app_settings.folders_version(rows),
                                    "roots": [str(p) for p in allowed_roots()]})

    @app.put(r + "/settings/folders")
    def settings_save_folders(body: SaveFolders, _who: Annotated[identity.Actor, Depends(human_actor)]) -> dict[str, Any]:
        """Replaces the whole list; every path must be an existing folder (under the allowed roots when restricted)."""
        saved = app_settings.save_folders(body.folders, check_dir=lambda raw: checked_path(raw, want_dir=True),
                                          expected_version=body.expected_version)
        return work_views.jsonable({"folders": saved, "version": app_settings.folders_version(saved),
                                    "roots": [str(p) for p in allowed_roots()]})

    @app.get(r + "/settings/output-folder")
    def settings_output_folder() -> dict[str, Any]:
        """078: where the content-named copies of a run are written."""
        return {"path": app_settings.output_folder()}

    @app.put(r + "/settings/output-folder")
    def settings_save_output_folder(body: SaveOutputFolder, who: Annotated[identity.Actor, Depends(human_actor)]) -> dict[str, Any]:
        """An existing folder that does not overlap a watched folder (the watcher would take the copies in again)."""
        return {"path": app_settings.save_output_folder(body.path, check_dir=lambda raw: checked_path(raw, want_dir=True), actor=who)}

    @app.get(r + "/settings/engine")
    def settings_engine() -> dict[str, Any]:
        """160-D: the application's AI engine, the default of every new processing setting that does not name one."""
        return app_settings.engine_setting()

    @app.put(r + "/settings/engine")
    def settings_save_engine(body: SaveEngine, who: Annotated[identity.Actor, Depends(human_actor)]) -> dict[str, Any]:
        """Saved settings and started runs keep their own engine; only new settings follow."""
        return app_settings.save_engine_default(body.engine, actor=who)

    @app.get(r + "/settings/overall-budget")
    def settings_overall_budget() -> dict[str, Any]:
        """289: the owner's overall budget per paid budget: what is set (with its history), spent, held and left."""
        return work_views.jsonable({"budgets": overall_budget.status()})

    @app.put(r + "/settings/overall-budget/{budget_id}")
    def settings_set_overall_budget(budget_id: BudgetId, body: SetOverallBudget,
                                    who: Annotated[identity.Actor, Depends(human_actor)]) -> dict[str, Any]:
        """A new version of the overall budget, active at once, with who set it and why."""
        return work_views.jsonable({"budget": overall_budget.set_total(
            budget_id, body.usd, note=body.note, actor=who, expected_version=body.expected_version)})

    @app.post(r + "/settings/overall-budget/{budget_id}/corrections")
    def settings_correct_overall_budget(budget_id: BudgetId, body: CorrectOverallBudget,
                                        who: Annotated[identity.Actor, Depends(human_actor)]) -> dict[str, Any]:
        """A correction of what is spent (positive: spent where no call log shows it; negative: given back)."""
        return work_views.jsonable({"budget": overall_budget.correct(budget_id, body.usd, note=body.note, actor=who)})

    @app.post(r + "/settings/folders/{folder_id}/scan")
    def settings_scan_folder(folder_id: Annotated[str, PathParam(pattern=r"^wf-[0-9a-f]{10}$")], body: Empty,
                             who: Annotated[identity.Actor, Depends(human_actor)]) -> dict[str, Any]:
        """Scan now (without waiting for the schedule)."""
        return work_views.jsonable(app_settings.scan(folder_id, actor=who))
