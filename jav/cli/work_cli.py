"""Work package and run commands (040 K1): a thin command-line interface over `jav.app.work` and `jav.runtime`.

  recipes                                  every recipe with its status (080: the UI offers only the active one)
  processing-migrate [--write]             080: move packages and watched folders onto the default processing;
                                           265: save the old JEV switch again under its engine's name
  wp-create <folder> [--name N]            work package from the PDFs in a folder
  wp-create --files <pdf>... --name N      work package from the given files (possibly from several folders)
  wp-list | wp-show <wp>                   work packages; one package's items, recipe and readiness
  wp-assign <wp> <recipe> [--arm S|G] [--doc-type T] [--engine jev|gpt] [--note N]   assign a recipe (keeps the settings it does not name)
  run-start <wp> [--mode shadow|apply] [--pending]   start a run with the input pinned by the current readiness check
                                           (idempotent); --pending: only the package's pending items (160-C S3)
  run-list [<wp>] | run-show <run>         runs; one run's items, work queue, cost and to-dos
  run-cancel <run> | run-approve <run> --actor A [--review-version V]
  run-names <run> [--zip F | --to-output]  content-based names of the run's documents; the copies into a ZIP or the
                                           output folder (078; the originals are only read)
  worker [--once] [--max-jobs N]           worker: runs the work-queue items (one instance at a time, with a lock)
  worker-status | worker-stop              is a worker running; request a clean stop (after the current item)
  serve [--port P]                         local service (040 K2, 127.0.0.1 only; endpoint list: /api/openapi.json)
  calls-uncertain | calls-resolve <id> [--cost USD] --note N   paid calls with an uncertain outcome; manual resolution
                                                               (066 Á30)
  budget | budget-set <budget> <usd> --note N --actor A | budget-correct <budget> <usd> --note N --actor A |
  budget-import <folder|store> ...         the owner's overall budget per paid budget: what is spent and left; set it;
                                           correct what is spent; read the calls of other store copies (289)
  answers-save <folder|store> ...          keep the GPT answers of stores' call logs in the answer folder (290)

The commands call the same business operations as the UI; the rules (revision conflict, readiness, approval) live in
`jav.app.work`, not here. `--json` gives machine-readable output.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def _out(args: argparse.Namespace, data: Any, text: str) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=1, default=str) if getattr(args, "json", False) else text)
    return 0


def _usd(v: Decimal | str | None) -> str:
    return "-" if v is None else f"{Decimal(v):.6f} USD"


def cmd_recipes(args):
    """080: every recipe with its status (the UI offers only the active one; `internal` is for the command line)."""
    from jav.app import work_recipes, work_views
    rows = work_views.recipe_catalog(every_status=True)
    text = "\n".join(f"- {r['id']} v{r['version']} [{work_recipes.recipe_status(r)}]: {r['title']} — {r['description']}" for r in rows)
    return _out(args, rows, text)


def cmd_processing_migrate(args):
    """080: moves every package and watched folder still on an internal or retired recipe onto the default processing,
    keeping its settings; 265: saves an active recipe's settings that name the AI engine with the old JEV switch again
    under the engine's name, on the same recipe. Without --write it only lists them."""
    from jav.app import app_settings, work_recipes
    packages = work_recipes.migrate_assignments(write=args.write)
    folders = app_settings.migrate_folder_recipes(write=args.write)
    target, verb = work_recipes.default_recipe()["id"], "saved" if args.write else "would save"
    lines = [f"{verb}: {p['workpackage_id']}  {p['from']} {p['from_params']} -> {p['to']} {p['params']}" for p in packages]
    lines += [f"{verb}: watched folder {f['id']} ({f['name']})  {f['from']} -> {target} {f['params']}" for f in folders]
    lines.append(f"{len(packages)} package(s), {len(folders)} watched folder(s)" + ("" if args.write else "; run with --write to apply"))
    return _out(args, {"packages": packages, "folders": folders, "written": args.write}, "\n".join(lines))


def cmd_wp_create(args):
    from jav.app import work
    if (args.folder is None) == (not args.files):
        print("Give either a folder or --files (not both).")
        return 2
    if args.files and not args.name:
        print("A batch made from files needs --name.")
        return 2
    wp = (work.create_from_files([Path(f) for f in args.files], name=args.name) if args.files
          else work.create_from_folder(Path(args.folder), name=args.name, recursive=args.recursive,
                                       exclude=_output_folder() if args.recursive else []))
    return _out(args, wp, f"Batch: {wp['id']} ‘{wp['name']}’, {len(wp['items'])} item(s) (revision {wp['revision']})")


def _output_folder() -> list[Path]:
    """081: with the subfolders, the output folder of the named copies is left out (as in the local service)."""
    from jav.app import app_settings
    out = app_settings.output_folder()
    return [Path(out)] if out else []


def cmd_wp_list(args):
    from jav.app import work_views
    rows = work_views.workpackage_list()
    lines = [f"{r['id']}  {r['name']}  items: {r['items']}  recipe: {r['recipe_id'] or '-'}  last run: {r['last_run_id'] or '-'}"
             f"  open to-dos: {r['open_reasons']}" for r in rows]
    return _out(args, rows, "\n".join(lines) or "Nincs munkacsomag.")


def cmd_wp_show(args):
    from jav.app import work_views
    view = work_views.workpackage_view(args.wp)
    wp, ready = view["workpackage"], view["readiness"]
    a = wp["assignment"]
    lines = [f"{wp['id']}  ‘{wp['name']}’  source: {wp['source_kind']} {wp['source_ref'] or ''}  revision: {wp['revision']}",
             f"Recipe: {a['recipe_id']} v{a['recipe_version']} {a['params']} (assignment {a['revision']})" if a
             else "Processing: the default settings (saved when a run starts)",
             f"Items ({len(wp['items'])}):"]
    lines += [f"  - {Path(i['source_path']).name}  {i['item_id'][:12]}" for i in wp["items"]]
    lines.append("Readiness: " + ("can start" if ready["ready"] else "CANNOT start"))
    lines += [f"  blocker: {b['message']}" for b in ready["blockers"]]
    lines += [f"  warning: {w['message']}" for w in ready["warnings"]]
    if ready["budget"]:
        lines.append("  keret: " + ", ".join(f"{p} {_usd(v)}" for p, v in ready["budget"].items()))
    return _out(args, view, "\n".join(lines))


def cmd_wp_assign(args):
    """160 (plan F-csak-gpt, L2): a reassignment of the same recipe keeps the settings it does not name (it used to
    reset them to the recipe's defaults, so a package without JEV silently got JEV back)."""
    from jav.app import work_recipes
    current = work_recipes.current_assignment(args.wp)
    r = work_recipes.recipe(args.recipe)
    kept = current["params"] if current and current["recipe_id"] == args.recipe else {}
    named = {k: v for k, v in {"arm": args.arm, "doc_type": args.doc_type, "jev_cache": args.jev_cache}.items() if v is not None}
    if args.engine is not None:
        if work_recipes.ENGINE_PARAM not in r["params"]:
            print(f"the recipe {args.recipe!r} has no engine setting")
            return 2
        named[work_recipes.ENGINE_PARAM] = args.engine
    params = {**{k: v for k, v in kept.items() if k in r["params"]}, **named}
    a = work_recipes.assign_recipe(args.wp, args.recipe, params=params, expected_revision=current["revision"] if current else 0,
                           actor=args.actor, note=args.note)
    return _out(args, a, f"Assigned: {a['recipe_id']} {a['params']} (assignment {a['revision']})")


def _pages_plan(text: str) -> list[list[int]]:
    """320: "1-2,3,5-7" -> [[1, 2], [3], [5, 6, 7]]."""
    parts = []
    for chunk in text.split(","):
        first, _, last = chunk.strip().partition("-")
        try:
            a, b = int(first), int(last or first)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"not a page or a page range: {chunk.strip()!r}") from exc
        parts.append(list(range(a, b + 1)))
    return parts


def _left_out(texts: list[str]) -> dict[int, str]:
    """320: ["4=blank page"] -> {4: "blank page"}."""
    out = {}
    for text in texts:
        page, _, reason = text.partition("=")
        try:
            out[int(page)] = reason.strip()
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"not a page=reason: {text!r}") from exc
    return out


def cmd_wp_split(args):
    """320: a batch's PDF item - its suggestion and split shown, split by the given parts, or the split undone."""
    from jav.app import item_split, work
    if args.undo and (args.parts or args.leave_out):
        print("--undo takes no --parts or --leave-out")
        return 2
    if args.leave_out and not args.parts:
        print("--leave-out needs --parts")
        return 2
    try:
        if args.undo:
            if not args.reason:
                print("an undo needs --reason")
                return 2
            wp = item_split.undo_split(args.wp, args.item, expected_revision=work.get(args.wp)["revision"],
                                       actor=args.actor, reason=args.reason)
            return _out(args, wp, f"Split undone; the batch is at version {wp['revision']}")
        if args.parts:
            wp = item_split.split_item(args.wp, args.item, parts=_pages_plan(args.parts),
                                       left_out=_left_out(args.leave_out or []),
                                       expected_revision=work.get(args.wp)["revision"], actor=args.actor)
            split = item_split.active(args.wp).get(args.item) or {}
            return _out(args, split, f"Split into {len(split.get('parts', []))} part(s); the batch is at version "
                                     f"{wp['revision']}")
    except (KeyError, ValueError, argparse.ArgumentTypeError, work.RevisionConflict) as exc:
        print(f"refused: {exc}")
        return 2
    try:
        view = item_split.view(args.wp, args.item)
    except (KeyError, ValueError, work.RevisionConflict) as exc:
        print(f"refused: {exc}")
        return 2
    lines = [f"{view['name']}: {view['page_count']} page(s)"]
    kept = view["suggestion"]
    if kept is None:
        lines.append("Suggestion: not made yet")
    elif kept["suggestion"]:
        s = kept["suggestion"]
        lines.append(f"Suggestion: {len(s['parts'])} part(s) {s['parts']}" + (" (sure)" if s["sure"] else " (not sure)"))
    else:
        lines.append(f"Suggestion: none ({kept['state']})")
    if view["split"]:
        lines.append(f"Split (version {view['split']['version']}): " + ", ".join(str(p["pages"]) for p in view["split"]["parts"])
                     + "".join(f"; page {k} left out: {v}" for k, v in view["split"]["left_out"].items()))
    if view["part_of"]:
        lines.append(f"A part of {view['part_of']['original']} (pages {view['part_of']['pages']})")
    return _out(args, view, "\n".join(lines))


def cmd_run_start(args):
    from jav.app import work_readiness, work_runs
    ready = work_readiness.readiness(args.wp)
    offer = ready
    if args.pending:  # 160-C S3: only the pending items, with their own budget and input
        offer = ready.get("supplement", {}).get(args.mode)
        if offer is None:
            print(f"No pending items to start on their own in {args.mode} mode (no {args.mode} run has finished some"
                  " of the package's items while others wait).")
            return 2
    if not offer["ready"]:
        print("Cannot start:\n" + "\n".join(f"  - {b['message']}" for b in offer["blockers"]))
        return 2
    # 289: a refusal by the overall budget is said where the command line starts every command (`jav.cli.main`)
    res = work_runs.start_run(args.wp, mode=args.mode, expected_assignment_revision=ready["assignment_revision"],
                              input_hash=offer["input_hash"], actor=args.actor, scope="pending" if args.pending else "all")
    note = "(it existed already, the same run)" if res["deduped"] else "(new; the worker runs it: python -m jav.cli worker)"
    return _out(args, res, f"Run: {res['run_id']} {note}")


def cmd_run_list(args):
    from jav.app import work_views
    runs = work_views.run_list(args.wp)
    lines = [f"{r['run_id']}  {r['workpackage_id']}  {r['recipe_id']}  mode: {r['mode']}  status: {r['status']}"
             f"  approval: {r['approval'] or '-'}  jobs: {r['jobs']}" for r in runs]
    return _out(args, runs, "\n".join(lines) or "No run.")


def cmd_run_show(args):
    from jav.app import work_views
    view = work_views.run_view(args.run)
    run, usage = view["run"], view["budget"]
    lines = [f"{run['run_id']}  {run['recipe_id']} v{run['recipe_version']} {run['params']}  mode: {run['mode']}  status: {run['status']}",
             f"Batch: {run['workpackage_id']} (revision {run['input']['workpackage_revision']})  jobs: {run['jobs']}",
             "Keret: " + (", ".join(f"{p}: {_usd(v['committed_usd'])} / {_usd(v['limit_usd'])}" for p, v in usage["providers"].items()) or "-")]
    names = {i["item_id"]: Path(i["source_path"]).name for i in run["input"]["items"]}
    for i in run["items"]:
        reasons = [r["reason"] for r in view["open_reasons"].get(i["item_id"], [])]
        earlier = len(view["earlier_open_reasons"].get(i["item_id"], []))
        lines.append(f"  - {names.get(i['item_id'], i['item_id'][:12])}: {i['status']} / {i['final_status'] or '-'}"
                     + (f"  error: {i['error']}" if i["error"] else "") + (f"  to-dos: {', '.join(reasons)}" if reasons else "")
                     + (f"  (an earlier open to-do on the document: {earlier})" if earlier else ""))
    waiting = [n for k, n in names.items() if k not in {i["item_id"] for i in run["items"]}]
    lines += [f"  - {n}: not run yet" for n in waiting]
    if run["approval"]:
        lines.append(f"Approved by: {run['approved_by']} ({run['approved_at']})")
    return _out(args, view, "\n".join(lines))


def cmd_run_cancel(args):
    from jav.app import work, work_runs
    try:
        res = work_runs.cancel_run(args.run)
    except work.RevisionConflict as exc:  # 160 (review R-3): a finished run is superseded, not stopped
        print(exc)
        return 2
    return _out(args, res, f"Stop: {res or 'no item running or queued'}")


def cmd_run_approve(args):
    from jav.app import work_runs
    run = work_runs.approve_run(args.run, actor=args.actor, review_version=args.review_version)
    return _out(args, run, f"Approved: {run['run_id']} ({run['approved_by']})")


def cmd_run_names(args):
    """078: the content-based names of the run's documents; with `--zip` or `--to-output` also the copies."""
    from jav.app import app_settings, naming
    if args.zip and args.to_output:
        print("Give either --zip or --to-output, not both.")
        return 2
    copies = naming.plan(args.run)
    data: dict[str, Any] = {"copies": [{"path": c.path, "status": c.status, "why": naming.reason_text(c.reasons),
                                        "original": c.original, "item_id": c.item_id} for c in copies]}
    lines = [f"  {c.path}  <- {c.original}" + (f"  ({naming.reason_text(c.reasons)})" if c.reasons else "") for c in copies]
    lines.insert(0, f"{sum(c.status == 'ready' for c in copies)} ready, {sum(c.status == 'review' for c in copies)} to review:")
    if args.zip:
        with open(args.zip, "xb") as fh:  # never overwrites an existing file
            data["written"] = {"zip": str(Path(args.zip).resolve()), **naming.write_zip(args.run, fh)}
    elif args.to_output:
        folder = app_settings.output_folder()
        if not folder:
            print("No output folder is set (Settings > Work folders in the UI).")
            return 2
        data["written"] = naming.write_to_folder(args.run, Path(folder))
    if "written" in data:
        w = data["written"]
        lines.append(f"Written: {w.get('zip') or w.get('path')} ({w['ready']} ready, {w['review']} to review, {w['skipped']} skipped)")
    return _out(args, data, "\n".join(lines))


def worker_log_name(slot: int | None) -> str:
    """265 (code review CORE-02): the log of the worker of `slot` (1-based): `worker` for the first (or an unnamed one),
    `worker-<n>` for a further one."""
    return "worker" if slot in (None, 1) else f"worker-{slot}"


def cmd_worker(args):
    from jav.runtime import worker
    from jav.core import applog, lock
    # 063: persistent rotating log (runs/logs/worker.log): start, errors with traceback, stop; 265 (code review CORE-02):
    # a further slot's worker its own (`worker-<n>.log`): two processes rotating one file lost entries on Windows
    applog.setup(worker_log_name(args.slot))
    try:
        info = worker.run_worker(once=args.once, max_jobs=args.max_jobs,
                                 slot=args.slot - 1 if args.slot is not None else None)
    except lock.AlreadyRunning as exc:  # 231 (E1): the slot asked for, or every configured one, is taken
        print(f"No worker slot is free on this store ({exc}); configs/service.json `workers` says how many may run.")
        return 3
    note = ", stopped on request" if info["stopped"] else ""
    return _out(args, info, f"Worker: start-up {info['startup']}, processed {info['processed']}, results {info['results']}{note}")


def cmd_worker_status(args):
    from jav.app import work_views
    from jav.runtime import worker
    st = work_views.jsonable(worker.status())
    text = (f"Worker: {'running' if st['running'] else 'not running'}"
            f"{f' ({st['workers']} of {st['slots']} slots)' if st['slots'] > 1 else ''}"  # 231 (E1)
            f"{', stop requested' if st['stop_requested'] else ''}  jobs: {st['jobs']}")
    return _out(args, st, text)


def cmd_worker_stop(args):
    from jav.app import work_views
    from jav.runtime import worker
    worker.request_stop()
    st = work_views.jsonable(worker.status())
    return _out(args, st, "Stop requested; the worker exits after the item in progress." if st["running"]
                else "No worker is running (the request is cleared at the next start).")


def cmd_calls_uncertain(args):
    from jav.core import calls
    rows = calls.uncertain_list()
    lines = [f"{r['id']}  {r['run_id']} / {r['step_id']} ({r['provider']}, attempt {r['attempt']}): reserved {_usd(r['max_cost_usd'])}"
             for r in rows]
    return _out(args, {"uncertain": rows}, "\n".join(lines) or "No call with an uncertain outcome.")


def _budget_lines(rows: list[dict[str, Any]]) -> str:
    lines = []
    for r in rows:
        total = "not set" if r["total_usd"] is None else f"{_usd(r['total_usd'])} (version {r['version']})"
        lines.append(f"{r['label']} ({r['budget']}): overall budget {total}")
        lines.append(f"  spent: {_usd(r['spent_here_usd'])} in the call log, {_usd(r['spent_elsewhere_usd'])} elsewhere, "
                     f"{_usd(r['corrections_usd'])} by correction; held for calls of unknown cost: {_usd(r['held_usd'])}")
        lines.append(f"  reserved for queued and running runs (their budgets not spent yet): "
                     f"{_usd(r['reserved_for_runs_usd'])}")  # 298
        if r["left_usd"] is not None:
            lines.append(f"  left: {_usd(r['left_usd'])}")
    return "\n".join(lines)


def cmd_budget(args):
    """289: the owner's overall budget per paid budget: what is set, spent, held and left."""
    from jav.core import overall_budget
    rows = overall_budget.status()
    return _out(args, {"budgets": rows}, _budget_lines(rows))


def _budget_change(args, change) -> int:
    from jav.core import overall_budget
    try:
        row = change(args.budget, args.usd, note=args.note, actor=args.actor)
    except (overall_budget.BudgetValueError, overall_budget.UnknownBudget) as exc:
        print(f"Refused: {exc}.")
        return 2
    if row.get("status_error"):  # 308 (T-keret-uto-299): saved; only the status read after it failed
        return _out(args, {"budget": row}, f"Saved: {row['label']} ({row['budget']}). What is left cannot be read now "
                                           f"({row['status_error']}); see `python -m jav.cli budget`.")
    return _out(args, {"budget": row}, _budget_lines([row]))


def cmd_budget_set(args):
    """289: sets the overall budget (a new version, active at once, with who and why)."""
    from jav.core import overall_budget
    return _budget_change(args, overall_budget.set_total)


def cmd_budget_correct(args):
    """289: corrects what is spent (positive: spent where no call log shows it; negative: given back)."""
    from jav.core import overall_budget
    return _budget_change(args, overall_budget.correct)


def cmd_budget_import(args):
    """289: the calls of other store copies the work store's account does not hold yet, recorded once (read only)."""
    from jav.core import overall_budget
    out = overall_budget.import_stores([Path(p) for p in args.paths])
    code = 0 if out["stores_read"] else 1  # no store read (none found, or each skipped): not a success
    added = ", ".join(f"{b} {_usd(v)}" for b, v in out["added_usd"].items()) or "nothing new"
    held = ", ".join(f"{b} {_usd(v)}" for b, v in out["held_usd"].items()) or "nothing new"
    text = (f"Stores read: {out['stores_read']}; added as spent elsewhere: {added}; held for calls of unknown cost: {held}"
            f"\nbackups left out (copies of the work store): {out['backups_left_out']}"
            f"\nestimate stores left out (stand-in costs): {out['estimates_left_out']}")
    text += "".join(f"\nskipped: {s}" for s in out["skipped"])
    return _out(args, out, text) or code


def cmd_answers_save(args):
    """290: the GPT answers in the call logs of the stores given, kept in the answer folder (read only)."""
    from jav.core import answer_store
    out = answer_store.import_stores([Path(p) for p in args.paths])
    # no store read (none found, or each skipped), or an answer that could not be written (logged): not a success
    code = 0 if out["stores_read"] and not out["not_kept"] else 1
    text = (f"Stores read: {out['stores_read']}; answers kept: {out['kept']} (an older one replaced: {out['replaced']};"
            f" already kept, as new or newer: {out['already_kept']}; not kept, see the log: {out['not_kept']}) in "
            f"{answer_store.folder()}\nbackups left out (copies of the work store): {out['backups_left_out']}"
            f"\nestimate stores left out (stand-in answers): {out['estimates_left_out']}")
    text += "".join(f"\nskipped: {s}" for s in out["skipped"])
    return _out(args, out, text) or code


def cmd_calls_resolve(args):
    from jav.core import calls
    try:
        cost = Decimal(args.cost) if args.cost is not None else None
    except InvalidOperation:
        print(f"Refused: --cost {args.cost!r} is not a number.")
        return 2
    try:
        calls.resolve_uncertain(args.invocation_id, cost_usd=cost, note=args.note)
    except calls.InvalidSettlement as exc:  # 167 (review R-9)
        print(f"Refused: {exc}.")
        return 2
    except calls.NotUncertain as exc:
        print(f"Not settled: {exc}.")
        return 2
    return _out(args, {"resolved": args.invocation_id, "cost_usd": cost},
                f"Settled: {args.invocation_id} ({'cost ' + _usd(cost) if cost is not None else 'unknown cost, the maximum stays reserved'}); "
                "the step can run with a new attempt.")


def cmd_serve(args):
    from jav.core import applog
    from jav.service import api

    try:
        api.serve(port=args.port)
    except api.PortInUseError as exc:
        print(f"The local service did not start: {exc}", file=sys.stderr)
        return 2
    except SystemExit as exc:  # 278: uvicorn's own start-up failure (exit code 3) says why only in the log
        if exc.code not in (None, 0):
            print(f"The local service did not start (exit code {exc.code}); the reason is in "
                  f"{applog.log_path('api')}", file=sys.stderr)
        raise
    return 0


def register(sub) -> None:
    def add(name: str, fn, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--json", action="store_true", help="machine-readable (JSON) output")
        p.set_defaults(fn=fn)
        return p

    add("recipes", cmd_recipes, "every recipe with its status (configs/recipes.json)")
    p = add("processing-migrate", cmd_processing_migrate,
            "move packages and watched folders off internal or retired recipes onto the default processing, and save"
            " the old JEV switch again under its engine's name")
    p.add_argument("--write", action="store_true", help="apply the changes (without it: only list them)")
    p = add("wp-create", cmd_wp_create, "a batch from a folder's PDFs or from the files given")
    p.add_argument("folder", nargs="?")
    p.add_argument("--files", nargs="+")
    p.add_argument("--name")
    p.add_argument("--recursive", action="store_true", help="the PDFs of the subfolders too")
    add("wp-list", cmd_wp_list, "the batches")
    p = add("wp-show", cmd_wp_show, "a batch's items, recipe and readiness")
    p.add_argument("wp")
    p = add("wp-assign", cmd_wp_assign, "assign a recipe to a batch")
    p.add_argument("wp")
    p.add_argument("recipe")
    p.add_argument("--arm", choices=["S", "G"])
    p.add_argument("--doc-type")
    p.add_argument("--jev-cache", choices=["reuse", "live"], help="live: without reading the JEV cache (a live trial)")
    from jav.ai import engine as engines

    p.add_argument("--engine", choices=engines.ids(),  # 265: the engine registry's (configs/engines.json)
                   help="; ".join(f"{e} = {engines.get(e).label}" for e in engines.ids()))
    p.add_argument("--note")
    p.add_argument("--actor", default="cli")
    p = add("wp-split", cmd_wp_split, "a batch's PDF item: its boundary suggestion and split, split it, or undo it")
    p.add_argument("wp")
    p.add_argument("item", help="the item's fingerprint")
    p.add_argument("--parts", help='the parts in page order, e.g. "1-2,3,5-7"')
    p.add_argument("--leave-out", action="append", metavar="PAGE=REASON", help="a page left out, with its reason")
    p.add_argument("--undo", action="store_true", help="undo the split (with --reason)")
    p.add_argument("--reason")
    p.add_argument("--actor", default="cli")
    p = add("run-start", cmd_run_start, "start a run with a fixed input (idempotent)")
    p.add_argument("wp")
    p.add_argument("--mode", choices=["shadow", "apply"], default="shadow")
    p.add_argument("--pending", action="store_true", help="Only the package's pending items")
    p.add_argument("--actor", default="cli")
    p = add("run-list", cmd_run_list, "runs (a batch's, or the last 50)")
    p.add_argument("wp", nargs="?")
    p = add("run-show", cmd_run_show, "a run's items, job queue, budget and to-dos")
    p.add_argument("run")
    p = add("run-cancel", cmd_run_cancel, "stop a run (a queued item at once, a running one at its next step boundary)")
    p.add_argument("run")
    p = add("run-approve", cmd_run_approve, "approve a live run (only without open to-dos)")
    p.add_argument("run")
    p.add_argument("--actor", required=True)
    p.add_argument("--review-version", help="approve exactly this reviewed result version; required for native documents")
    p = add("run-names", cmd_run_names, "content-based names of a run's documents; --zip or --to-output writes the copies")
    p.add_argument("run")
    p.add_argument("--zip", help="write the copies and the manifest into this new ZIP file")
    p.add_argument("--to-output", action="store_true", help="write them into a new subfolder of the output folder")
    p = add("worker", cmd_worker, "the worker: runs the job queue's items")
    p.add_argument("--once", action="store_true", help="run until the queue is empty, then exit")
    p.add_argument("--max-jobs", type=int)
    p.add_argument("--slot", type=int, help="The worker's slot, from 1 (default: the first free one of the"
                                            " configured slots, configs/service.json workers)")
    add("worker-status", cmd_worker_status, "whether a worker runs, and how many jobs wait")
    add("worker-stop", cmd_worker_stop, "ask the worker to stop cleanly")
    add("calls-uncertain", cmd_calls_uncertain, "paid calls with an uncertain outcome (waiting to be settled by hand)")
    p = add("calls-resolve", cmd_calls_resolve, "settle an uncertain call by hand (checked on the provider's site)")
    p.add_argument("invocation_id", type=int)
    p.add_argument("--cost", help="the actual cost in USD, if known")
    p.add_argument("--note", required=True)
    add("budget", cmd_budget, "the owner's overall budget per paid budget: what is set, spent, held and left")
    for name, fn, what in (("budget-set", cmd_budget_set, "set the overall budget (a new version, with who and why)"),
                           ("budget-correct", cmd_budget_correct,
                            "correct what is spent (positive: spent where no call log shows it; negative: given back)")):
        p = add(name, fn, what)
        p.add_argument("budget", help="openai (OpenAI Decisions spends it too), jev or azure_di")
        p.add_argument("usd")
        p.add_argument("--note", required=True, help="why it changes")
        p.add_argument("--actor", required=True)
    p = add("budget-import", cmd_budget_import, "read the paid calls of other store copies (folders searched for "
                                                 "*.sqlite) into the overall budget's account, once each")
    p.add_argument("paths", nargs="+")
    p = add("answers-save", cmd_answers_save, "keep the GPT answers of stores' call logs (folders searched for *.sqlite) "
                                              "in the answer folder, for runs on other stores; only reads them")
    p.add_argument("paths", nargs="+")
    p = add("serve", cmd_serve, "the local service for the interface (127.0.0.1 only)")
    p.add_argument("--port", type=int)
