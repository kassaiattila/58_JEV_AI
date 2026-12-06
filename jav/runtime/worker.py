"""Worker (040 K1): runs the job queue's `run_item` jobs, with resumable Burr state and a budget.

231 (stage E, E1; the owner's decisions of 2026-10-29): several workers may run on one store, as many as the service
configuration says (`configs/service.json` `workers`, one by default). Each takes a numbered slot (an operating-system
lock next to the store, `lock_path(slot)`; the first slot's is the old `worker.lock`), claims its jobs with its
process's holder, and frees the claims of a stopped process at start-up and every `RECOVER_EVERY_S` seconds
(`queue.recover_orphans`), so a crashed worker's items go back to the queue while the others' stay theirs. Only the
first slot runs the scheduled ticks (the watched folders, the mailbox schedules, the cases' due turns), so they never
run twice at once. A stop request (`request_stop`) stops every worker after its item in progress. At start-up:
`calls.recover_uncertain()` (unsettled paid attempts of stopped processes become uncertain and are not retried
automatically).

Processing one item:
1. check the frozen input: whether the source's content hash matches (otherwise `source_changed`, no retry); a document
   over an input or PDF-reader limit (`DocumentTooLarge`, `PdfReaderLimit`, 077) fails without a retry too;
2. the recipe's flow (`flow`) is built with the same identifier (`<run_id>:<item_id[:16]>`) and a durable state
   persister, so after a restart it resumes from the next step;
3. after every step, check for a cancellation request (`queue.check_cancellation`);
4. provider calls stay within the run's budget (`calls.use_run(budget_scope=run_id)`);
5. 190 (plan 189 A2f): a stage whose final state names a follow-up (`follow_up`: a flow and its parameters, e.g. the
   extraction of an email's own text) runs it as the item's next stage, under `<identifier>-<flow>`; the follow-up's
   to-dos are raised on the item too, so they are this run's own and hold back its approval.
"""

from __future__ import annotations

import json
import logging
import socket
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from burr.integrations.serde import pydantic as burr_pydantic

from jav.ai import engine as engines
from jav.app import app_settings, capabilities, intake, item_kinds, rule_defaults, work, work_readiness, work_runs, workflows
from jav.documents import image_input, isolated_pdf, pdf
from jav.core import cfg, store
from jav.runtime import job_kinds, pdf_status
from jav import flows
from jav.flows import persistence
from jav.core import applog, calls, lock, observability, queue
from jav.core.process import engine as process_engine
from jav.flows.persistence import ClosingSQLitePersister
from jav.core.digest import file_sha256 as _sha256_file

log = logging.getLogger("jav.worker")

burr_pydantic.set_allowlist(["jav"])  # only the project's own models when state is loaded back

BACKOFF_S = 30.0


def error_text(exc: BaseException, *, limit: int | None = None) -> str:
    """The stored form of an item or job error: type and message, with secrets masked (075, S04; `applog.error_line`)."""
    return applog.error_line(exc, limit=limit)


class SourceChanged(RuntimeError):
    """The item's source has changed or disappeared since the start; content that differs from the frozen input is not
    processed."""

    code = "source_changed"


class InstanceDamaged(SourceChanged):
    """The copy kept when the document was added (its source instance) is missing or no longer matches its
    fingerprint."""

    code = "instance_damaged"


# 064: of a finished item's saved flow states only the last one is kept (otherwise the store grows by ~0.7 MB per item)
PRUNE_FINISHED_STATE = True


def persister_path() -> Path:
    return store.current_path().with_name("burr_state.sqlite")


def _json_default(value: Any) -> Any:
    """Burr's pydantic serialiser dumps in Python mode (date and Decimal stay as they are); we convert these to JSON
    form. When loaded back, the typed fields (e.g. `date`, `Decimal`) are restored by pydantic validation."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


class StatePersister(ClosingSQLitePersister):
    """Burr's SQLite state persister with JSON-safe value handling (dates, money) and safe closing."""

    def save(self, partition_key, app_id, sequence_id, position, state, status, **kwargs):
        partition_key = partition_key if partition_key is not None else ClosingSQLitePersister.PARTITION_KEY_DEFAULT
        json_state = json.dumps(state.serialize(**self.serde_kwargs), default=_json_default)
        self.connection.execute(
            f"INSERT INTO {self.table_name} (partition_key, app_id, sequence_id, position, state, status) VALUES (?, ?, ?, ?, ?, ?)",
            (partition_key, app_id, sequence_id, position, json_state, status))
        self.connection.commit()


def _attachment_reads(items: list[dict[str, Any]], email_item_id: str) -> dict[str, str]:
    """The email's attachments that are items of the run with an intact source instance: resolved original path ->
    instance. A damaged instance is left out (its own document item fails with `instance_damaged`)."""
    from jav.documents import source_instances

    out = {}
    for i in items:
        if i.get("parent_item_id") == email_item_id and i.get("instance"):
            instance = work.source_file(i)
            if source_instances.intact(instance, i["sha256"]):
                out[str(Path(i["source_path"]).resolve())] = str(instance)
    return out


def _flow_module(name: str):
    """The module of a stored flow name (173: from the flow registry; imported on first use, heavy dependencies)."""
    return flows.get(name).load()


def arm_for(doc_type: str, preferred: str) -> str:
    """The effective path (arm) for the type (the rule is in `typepack.resolve_arm`; 065: the budget reservation uses it
    too)."""
    from jav.ai import typepack

    return typepack.resolve_arm(doc_type, preferred)


def _stages(recipe: dict[str, Any], params: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The recipe's stages: (flow, parameters). The `document` recipe (047 T1.3) has two stages: detection, then
    extraction of the detected detailed type; the second stage's parameters come from the first one's result
    (`_next_params`). 160 (review AI-4): the detection follows the run's AI engine (265: `engine`; saved before, the
    JEV switch `jev`) and its "earlier answers" setting too, so a live run asks the detection again. 173: the stages are
    the registry's (`flows`)."""
    spec = flows.get(recipe["flow"])
    if spec.stages:
        detect, extract = spec.stages
        return [(detect, {k: params[k] for k in ("engine", "jev", "jev_cache") if k in params}), (extract, dict(params))]
    if spec.doc_type == "params" and "doc_type" in params:  # path from the type pack (auto or unsupported request)
        return [(spec.name, {**params, "arm": arm_for(params["doc_type"], _requested_arm(params))})]
    return [(recipe["flow"], dict(params))]


# 190: settings whose default the frozen recipe gives when the run's settings lack it (an assignment saved before the
# setting existed), as the run's budget counts them (`work_readiness.item_budget`); a run started before the setting has a frozen
# recipe without it, and keeps the earlier behaviour
FILLED_SETTINGS = ("email_text",)


def _with_defaults(recipe: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    defaults = {k: ((recipe.get("params") or {}).get(k) or {}).get("default") for k in FILLED_SETTINGS}
    return {**{k: v for k, v in defaults.items() if v is not None}, **params}


def _requested_arm(params: dict[str, Any]) -> str:
    """086: without a judgement service (265: the setting's engine, `jav.ai.engine.of_params`) only the G path runs,
    whatever path was asked for."""
    return "G" if not engines.of_params(params).judged else params.get("arm", "auto")


def _build(recipe: dict[str, Any], params: dict[str, Any], source_path: str, app_id: str, persister,
           read_path: str | None = None, attachment_reads: dict[str, str] | None = None,
           *, run_id: str | None = None, item: dict[str, Any] | None = None, recipe_hash: str | None = None):
    """`read_path`: where a document's bytes are read from (its source instance); the file name, the year hint and
    the stored path stay those of `source_path`, the original. `attachment_reads`: for an email, the source instances
    of its attachments that are items of the package. 173: each flow's way of building is its registry entry's."""
    spec = flows.get(recipe["flow"])
    if spec.build is None:
        raise flows.UnknownFlow(f"the worker does not run the flow {spec.name!r}")
    mod = spec.load()
    app = spec.build(mod, flows.Build(params=params, source_path=source_path, app_id=app_id, persister=persister,
                                      engine=engines.of_params(params).id, use_cache=reuse_answers(params), read_path=read_path,
                                      attachment_reads=attachment_reads, run_id=run_id, item=item,
                                      recipe_hash=recipe_hash))
    return app, mod.TERMINALS


def _run_stage(recipe: dict[str, Any], params: dict[str, Any], source_path: str, app_id: str, persister, *, run_id: str,
               job_id: int, after_step: Callable[[str], None] | None, read_path: str | None = None,
               attachment_reads: dict[str, str] | None = None, item: dict[str, Any] | None = None,
               recipe_hash: str | None = None):
    """Runs one stage with persistence: a stage that already reached a terminal state does not run again (resume after
    a crash). The saved state is looked up under the flow's own partition (066 Á08: the email flow saves under
    `email_intent`, but the lookup used the recipe name `email`, so a finished email ran again and the job died)."""
    mod = _flow_module(recipe["flow"])
    saved = persister.load(mod.PARTITION, app_id)
    if saved and saved["position"] in mod.TERMINALS:
        return saved["state"]
    app, terminals = _build(recipe, params, source_path, app_id, persister, read_path, attachment_reads,
                            run_id=run_id, item=item, recipe_hash=recipe_hash)
    state = None
    with calls.use_run(budget_scope=run_id, reuse=reuse_answers(params)):
        for action, _result, state in app.iterate(halt_after=terminals):
            if after_step is not None:
                after_step(action.name)
            queue.check_cancellation(job_id)
    return state


def reuse_answers(params: dict[str, Any]) -> bool:
    """090: the run's "earlier answers" setting (`jev_cache`, the saved key since 040): `reuse` (the default) lets JEV
    read its cache and GPT reuse an earlier answer to the same question; `live` asks every question again."""
    return params.get("jev_cache", "reuse") != "live"


def _next_params(params: dict[str, Any], detect_state) -> dict[str, Any] | None:
    """After detection: the detailed type's pack and the path (the requested one if the pack supports it). No detailed
    type, or a document without text → None."""
    detail = detect_state.get("detail")
    key = (detail.get("key") if isinstance(detail, dict) else getattr(detail, "key", None)) if detail else None
    if not key or detect_state.get("final_status") != "done":
        return None
    # 149: the detection's answer goes along, so the parties can settle an uncertain direction after the extraction
    probabilities = _field(detail, "probabilities") or {}
    return {**params, "doc_type": key, "arm": arm_for(key, _requested_arm(params)), "detail_probabilities": dict(probabilities)}


def _field(value: Any, name: str) -> Any:
    """A field of a saved state value (a dict after persistence, a model in the same process)."""
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def unknown_documents(recipe: dict[str, Any], params: dict[str, Any]) -> str:
    """120: the run's `unknown_documents` setting; a run started before the setting existed keeps the earlier stop."""
    default = ((recipe.get("params") or {}).get("unknown_documents") or {}).get("default", "review")
    return params.get("unknown_documents", default)


def reading_path(item: dict[str, Any], src: Path) -> str | None:
    """The file the flows read for a verified item: its source instance (None: the original path, which the flows read
    themselves). 279: an image is read through the PDF of its pixels (`jav/documents/image_input.py`), kept once under
    the image's fingerprint, so its recognition and any Azure call are the same on every run."""
    if image_input.is_image(item["source_path"]):
        return str(image_input.pdf_for(src, item["sha256"]))
    return str(src) if item.get("instance") else None


def native_fallback(params: dict[str, Any], item: dict[str, Any], detect_state) -> dict[str, Any] | None:
    """120 (the owner's decisions of 2026-10-06): a PDF whose recognised type has no fitting type pack continues
    into the native source-bound facts on the G path, when `unknown_documents` is `facts`. A text PDF is read as it
    is, except for the scanned pages detection named (282: `native_ocr_pages`), which the native reader's local OCR
    reads, or takes over from detection's Azure recognition of those pages (284: `native_recognition`); when detection
    only had OCR text (a scan), the native reader uses its own local OCR (`native_ocr`), and
    such a reading is always partial, so it keeps a to-do. It does not continue after a failed classification step (JEV
    or GPT unavailable), without any text, or for a type that has a fitting pack. Returns the native stage's
    parameters, or None."""
    from jav.documents.native_contracts import NATIVE_FALLBACK_SUFFIXES

    if params.get("unknown_documents") != "facts" or not item_kinds.of(item).detected:  # 177: a document only
        return None
    if Path(item["source_path"]).suffix.lower() not in NATIVE_FALLBACK_SUFFIXES:
        return None
    if detect_state.get("final_status") != "done" or detect_state.get("text_source") not in ("pdf", "ocr"):
        return None
    doc_type = _field(detect_state.get("result"), "doc_type")
    if doc_type is None:
        return None
    if doc_type != "unknown":
        detail = detect_state.get("detail")
        asked = ("no_candidate", "gpt", *engines.judges())  # 265: any judgement service's open answer
        if detail is None or _field(detail, "key") is not None or _field(detail, "method") not in asked:
            return None
        failed = (*engines.unavailable_prefixes(), "detect_detail:gpt_failed")
        if any(str(r).startswith(failed) for r in detect_state.get("detail_reasons") or []):
            return None
    out = {**params, "arm": "G", "native_ocr": detect_state.get("text_source") == "ocr"}
    # 282 (V4): a text document's scanned pages are recognised by the native reader's local OCR, those pages only
    if (pages := detect_state.get("scanned_pages")) and not out["native_ocr"]:
        out["native_ocr_pages"] = sorted(int(p) for p in pages)
    # 124: the Azure recognition whose text detection used is taken over by the native reader; 284 (W2): for a text
    # document, the recognition of its scanned pages, for those pages
    recognition = (detect_state.get("ocr_recognition") if out["native_ocr"]
                   else detect_state.get("scanned_pages_recognition") if out.get("native_ocr_pages") else None)
    return {**out, "native_recognition": recognition} if recognition else out


def _follow_up(state, run_params: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """190: the follow-up stage a finished stage names (`follow_up` in its final state): (flow, the run's settings with
    the follow-up's own parameters), with the path of the parameters' type pack (the requested one if the pack has it,
    as for a detected document; without JEV the G path)."""
    follow = state.get("follow_up") if state is not None else None
    if not follow:
        return None
    params = {**run_params, **follow["params"]}
    if "doc_type" in params:
        params["arm"] = arm_for(params["doc_type"], _requested_arm(params))
    return follow["flow"], params


def _attachment_follow_ups(state, run_params: dict[str, Any]) -> list[tuple[str, dict[str, Any], str, str]]:
    """192 (B6c): the follow-ups on an email's table attachments (`attachment_follow_ups`): (flow, its settings, the
    attachment's path, its stage), each on the path of its type pack like the text's follow-up."""
    out = []
    for follow in (state.get("attachment_follow_ups") if state is not None else None) or []:
        params = {**run_params, **follow["params"]}
        params["arm"] = arm_for(params["doc_type"], _requested_arm(params))
        out.append((follow["flow"], params, follow["source_path"], follow["stage"]))
    return out


def _after_follow_up(run_id: str, item: dict[str, Any], final: str, follow_state, flow_name: str) -> str:
    """190: the item's status after its follow-up: the follow-up's to-dos are raised on the item (the follow-up's
    document is not an item of the package, so its to-dos would neither show nor hold back the approval), and an item
    whose follow-up did not finish cleanly needs review."""
    reasons = list(follow_state.get("review_reasons") or []) if follow_state is not None else []
    status = follow_state.get("final_status") if follow_state is not None else None
    if status != "done" and not reasons:
        reasons = [f"follow_up:{status or 'unfinished'}"]
    work.raise_item_reasons(run_id, item, reasons, producer=f"follow_up:{flow_name}")
    return "needs_review" if reasons and final == "done" else final


@store.one_connection
def process(job: queue.Job, *, after_step: Callable[[str], None] | None = None) -> str:
    """Processes one claimed job and returns its resulting state. `after_step`: test hook (fault injection)."""
    run_id, item_id = job.payload["run_id"], job.payload["item_id"]
    run = work_runs.get_run(run_id)
    item = next(i for i in run["input"]["items"] if i["item_id"] == item_id)
    app_id = work_runs.flow_run_id(run_id, item_id)
    try:
        # an item with a source instance is read from it (a change to the original does not matter); without one, from
        # the original, which must still be the content that was added
        src = work.source_file(item)
        name = Path(item["source_path"]).name
        if not src.exists() or _sha256_file(src) != item["sha256"]:
            if item.get("instance"):
                raise InstanceDamaged(f"the copy of {name} kept when it was added is missing or damaged")
            raise SourceChanged(f"{name} differs from the frozen input")
        read_path = reading_path(item, src)
        attachment_reads = _attachment_reads(run["input"]["items"], item_id) if item_kinds.of(item).attachments else None
        persister = StatePersister(str(persister_path()))
        persister.initialize()
        rule = work.package_rule(run["workpackage_id"])  # 140: what the package's kind adds (a statement package)
        try:
            # 058 K5.2: a recipe handling several item kinds (email + attachment) chooses the flow per kind
            run_params = _with_defaults(run["recipe"], run["params"])  # 190: as the run's budget counts them
            stages = _stages({**run["recipe"], "flow": work_readiness.flow_for(run["recipe"], item)}, run_params)
            final, state = None, None
            for n, (flow_name, params) in enumerate(stages):
                stage_id = app_id if n == len(stages) - 1 else f"{app_id}-{flow_name}"
                continued = False
                if n > 0:
                    detected = state
                    stop = rule.after_detection(run, item, detected) if rule and rule.after_detection else None
                    if stop is not None:  # 140: the package's kind takes no such document: no extraction, a to-do
                        work.raise_item_reasons(run_id, item, stop, producer="package_rule:detection")
                        final = "needs_review"
                        break
                    params = _next_params(params, detected)
                    if params is None:  # 120: no fitting type pack: a text PDF may continue into general facts
                        params = native_fallback({**stages[n][1], "unknown_documents": unknown_documents(
                            run["recipe"], run["params"])}, item, detected)
                        flow_name, continued = "native", params is not None
                    if params is None:  # detailed type left open: nothing to extract, the to-do belongs to detection
                        final = "needs_review"
                        break
                state = _run_stage({**run["recipe"], "flow": flow_name}, params, item["source_path"], stage_id, persister,
                                   run_id=run_id, job_id=job.id, after_step=after_step, read_path=read_path,
                                   attachment_reads=attachment_reads, item=item, recipe_hash=run["recipe_hash"])
                final = state.get("final_status")
                if continued:  # the facts exist now: "no extraction for this type" no longer holds
                    kind, subject = work_runs.review_subject(item)
                    store.review_close(subject_kind=kind, subject_id=subject, reason_prefix="detect:no_type_pack",
                                       run_id=f"{app_id}-doc_detect")
                    # the type's own uncertainty stays a to-do beside the facts
                    open_type = [r for r in detected.get("detail_reasons") or [] if not str(r).startswith("detect:no_type_pack")]
                    if final == "done" and (detected.get("uncertain") or open_type or detected.get("review_reasons")):
                        final = "needs_review"
            follow = _follow_up(state, run_params) if final is not None else None
            if follow is not None:  # 190: e.g. the extraction of an email's own text after its intent
                flow_name, params = follow
                follow_state = _run_stage({**run["recipe"], "flow": flow_name}, params, item["source_path"],
                                          f"{app_id}-{flow_name}", persister, run_id=run_id, job_id=job.id,
                                          after_step=after_step, item=item, recipe_hash=run["recipe_hash"])
                final = _after_follow_up(run_id, item, final, follow_state, flow_name)
            for flow_name, params, source_path, stage in (_attachment_follow_ups(state, run_params) if final is not None else []):
                # 192 (B6c): an email's table attachment as a part of its request (an Excel or CSV request list)
                follow_state = _run_stage({**run["recipe"], "flow": flow_name}, params, source_path, f"{app_id}-{stage}",
                                          persister, run_id=run_id, job_id=job.id, after_step=after_step, item=item,
                                          recipe_hash=run["recipe_hash"])
                final = _after_follow_up(run_id, item, final, follow_state, stage)
            if rule and rule.after_item and final is not None:  # 140: e.g. the statement's account and its party
                if added := rule.after_item(run, item):
                    work.raise_item_reasons(run_id, item, added, producer="package_rule:item")
                    final = "needs_review"
            for item_rule in item_kinds.rules():  # 177: e.g. 154, an attachment of a suspicious email (the email domain's)
                if final is not None and item_rule.after_item(run, item):
                    final = "needs_review"
        finally:
            persister.cleanup()
    except queue.JobCancelled:
        work_runs.record_item_result(run_id, item_id, status="cancelled", flow_run_id=app_id)
        result = queue.finish_cancelled(job.id)
    except SourceChanged as exc:
        work_runs.record_item_result(run_id, item_id, status="failed", flow_run_id=app_id, error=f"{exc.code}: {applog.redact(str(exc))}")
        result = queue.fail(job.id, f"{exc.code}: {applog.redact(str(exc))}", max_attempts=1, backoff_s=0)
    except (pdf.DocumentTooLarge, isolated_pdf.PdfReaderLimit, image_input.ImageUnreadable) as exc:
        # 077: a retry would hit the same limit (a timeout would hold the worker for as long again): final at once;
        # 279: so would an image that cannot be read
        log.warning("item %s of %s is over a document limit: %s", item_id, run_id, exc)
        work_runs.record_item_result(run_id, item_id, status="failed", flow_run_id=app_id, error=error_text(exc, limit=300))
        result = queue.fail(job.id, error_text(exc), max_attempts=1, backoff_s=0)
    except Exception as exc:  # every other error is item-level; the queue's attempt limit decides
        log.exception("item %s of %s failed", item_id, run_id)  # 063: full traceback to the log (item: 300 chars)
        work_runs.record_item_result(run_id, item_id, status="failed", flow_run_id=app_id, error=error_text(exc, limit=300))
        result = queue.fail(job.id, error_text(exc), max_attempts=int(run["recipe"].get("max_attempts", 2)),
                            backoff_s=BACKOFF_S)
    else:
        work_runs.record_item_result(run_id, item_id, status="done", final_status=final, flow_run_id=app_id)
        result = queue.complete(job.id)
    if result in queue.TERMINAL and PRUNE_FINISHED_STATE:
        _prune_state(app_id)
    work_runs.refresh_run_status(run_id)
    return result


def _prune_state(app_id: str) -> None:
    """064: of a finished item's flow states only the last one is kept (that is the only one ever read back). A pruning
    error does not affect the item's result; it is logged."""
    try:
        persistence.prune_to_last(persister_path(), app_id=app_id)
    except Exception:  # store pruning must never block processing
        log.exception("could not prune the saved state of %s", app_id)


def startup() -> dict[str, int]:
    """Start-up: settles a stopped process's claims and marks unsettled paid calls. The result of an item that became
    dead or cancelled shows on the run too (063: otherwise the run's item would be left without a result)."""
    from jav.documents import native_results  # noqa: F401 - register native tables before the startup store connection

    return _recover()


def _settle_abandoned(job: queue.Job, status: str, error: str) -> None:
    """Settles the job's owner when the job ended without normal processing: the run's item, or (185) what a domain's
    kind of job names (`jav/runtime/job_kinds.py`; the email domain's mailbox download)."""
    if job.kind == work.JOB_KIND:
        run_id, item_id = job.payload["run_id"], job.payload["item_id"]
        work_runs.record_item_result(run_id, item_id, status=status, flow_run_id=work_runs.flow_run_id(run_id, item_id), error=error[:300])
        if PRUNE_FINISHED_STATE:
            _prune_state(work_runs.flow_run_id(run_id, item_id))
        work_runs.refresh_run_status(run_id)
    elif (own := job_kinds.of(job.kind)) is not None:
        own.abandon(job, error)


def _fail_unexpected(job: queue.Job, exc: Exception) -> str:
    """063: the worker loop's safety net — an unexpected error closes the job (no retry), and the loop carries on."""
    error = f"unexpected: {error_text(exc)}"
    result = queue.fail(job.id, error, max_attempts=1, backoff_s=0)
    try:
        _settle_abandoned(job, "failed", error)
    except Exception:  # a settling error must not stop the worker either; logged
        log.exception("could not settle job %s after an unexpected error", job.id)
    return result


RECOVER_EVERY_S = 30.0  # E1: how often a running worker frees a stopped process's claims


def slots() -> int:
    """E1: how many workers may run on a store (`configs/service.json` `workers`, at least one)."""
    return max(1, int(cfg.load("service").get("workers", 1)))


def lock_path(slot: int = 0) -> Path:
    """The lock of a worker slot (E1: slot 0 keeps the name of the single worker's lock)."""
    return store.current_path().with_name("worker.lock" if slot == 0 else f"worker-{slot + 1}.lock")


def running_slots() -> list[int]:
    """E1: the slots whose worker is running (its lock is held), the configured ones and any other lock file found."""
    found = {0, *range(slots())}
    for path in store.current_path().parent.glob("worker-*.lock"):
        number = path.stem.removeprefix("worker-")
        if number.isdigit() and int(number) >= 2:
            found.add(int(number) - 1)
    return [slot for slot in sorted(found) if lock.is_held(lock_path(slot))]


def running() -> bool:
    """Whether any worker runs on the store."""
    return bool(running_slots())


def stop_path() -> Path:
    return store.current_path().with_name("worker.stop")


def request_stop() -> None:
    """Requests an orderly stop: every worker exits after the item in progress (040 K2, start/stop script)."""
    stop_path().parent.mkdir(parents=True, exist_ok=True)
    stop_path().write_text("stop", encoding="utf-8")


def _stop_requested(started: float) -> bool:
    """E1: a stop request made since this worker started (an older one was meant for the workers before it)."""
    try:
        return stop_path().stat().st_mtime >= started
    except FileNotFoundError:
        return False


def status() -> dict[str, Any]:
    """Whether a worker is running (E1: how many, of how many slots), whether a stop was requested, and the job counts by
    state."""
    held = running_slots()
    return {"running": bool(held), "workers": len(held), "slots": slots(), "stop_requested": stop_path().exists(),
            "jobs": queue.counts(), "pdf_protection": pdf_status.worker_status(store.current_path(), running=bool(held))}


@contextmanager
def _slot(slot: int | None) -> Iterator[int]:
    """E1: holds the given slot's lock, or the first free one of the configured slots; `lock.AlreadyRunning` when it
    (or every one) is taken."""
    with ExitStack() as held:
        for candidate in [slot] if slot is not None else range(slots()):
            try:  # only the lock's taking: an error of the work inside is never taken for a busy slot
                held.enter_context(lock.single_instance(lock_path(candidate)))
            except lock.AlreadyRunning:
                if slot is not None:
                    raise
                continue
            yield candidate
            return
        raise lock.AlreadyRunning(f"every worker slot of the store is taken ({slots()})")


def _recover() -> dict[str, int]:
    """Frees a stopped process's claims and settles the items whose job became dead or cancelled (063: otherwise the
    run's item would be left without a result). 265 (code review CORE-01): first the stopped process's paid calls
    still reserved are settled (`calls.recover_uncertain`, which leaves a running process's calls alone), at start-up
    and in the running worker's recovery alike: before, a worker that died beside a running one left its calls reserved
    until a restart, and its requeued items met a false `uncertain_attempt` to-do."""
    uncertain = calls.recover_uncertain()
    rec = queue.recover_orphans()
    for job in [*rec.dead, *rec.cancelled]:
        status_ = "failed" if job in rec.dead else "cancelled"
        log.warning("orphaned job %s (%s) -> %s: %s", job.id, job.kind, job.status, job.error)
        _settle_abandoned(job, status_, job.error or "orphaned")
    return {"orphans_requeued": rec.requeued, "orphans_dead": len(rec.dead), "orphans_cancelled": len(rec.cancelled),
            "uncertain_marked": uncertain}


def claim_next(worker: str, holder: str | None) -> queue.Job | None:
    """The next job: a run's item or a kind a domain registered; 320: a background kind only when none of those is
    waiting (`job_kinds.JobKind.background`)."""
    known = job_kinds.kinds()
    job = queue.claim(worker, kinds=(work.JOB_KIND, *(k.kind for k in known if not k.background)), holder=holder)
    if job is None and (later := tuple(k.kind for k in known if k.background)):
        job = queue.claim(worker, kinds=later, holder=holder)
    return job


def handle(job: queue.Job) -> str:
    """One claimed job carried through: a run's item, or a kind a domain registered (`job_kinds`). 231 (B3): a job
    about a case (its package's id in the payload) runs with the case's own rule values over the rule files."""
    own = job_kinds.of(job.kind)
    if own is None:
        return process(job)
    with capabilities.case_rules((job.payload or {}).get("workpackage_id")):
        return own.process(job)


def run_worker(*, once: bool = False, idle_sleep_s: float = 2.0, max_jobs: int | None = None,
               name: str | None = None, slot: int | None = None) -> dict[str, Any]:
    """Worker loop. `once=True`: runs until the queue is empty, then exits (for the CLI and tests).

    E1: it takes `slot` (counted from 0), or the first free one of the configured slots (`lock.AlreadyRunning` when it
    is, or every one is, taken). On a stop request made since it started (`request_stop`) it exits after finishing the
    item in progress; the last worker to stop clears the request."""
    store.check_installation()  # 231 (E2): another installation's store stops the start, before anything is written
    worker = name or f"{socket.gethostname()}:{int(time.time())}"
    started = time.time()
    with _slot(slot) as mine, pdf_status.publish(store.current_path()):
        from jav.runtime import preload

        preload.preload()  # 091: all the code now, so later changes on disk cannot mix into this process
        rule_defaults.use()  # 231 (U4a): the installation's defaults over the rule files, outside a case
        observability.use_config()  # 231 (E4): the measurements into a local file, when switched on
        # an old request no worker is left to answer; 278: one made while this worker loaded is its own and stays (the
        # start script's stop right after a start was lost, and the worker was killed after the stop's time limit)
        if running_slots() == [mine] and not _stop_requested(started):
            stop_path().unlink(missing_ok=True)
        holder = calls.holder()  # E1: this process's claims stay its own while it runs
        info: dict[str, Any] = {"startup": startup(), "processed": 0, "results": {}, "stopped": False, "errors": 0,
                                "slot": mine}
        recovered_at = time.monotonic()
        log.info("worker %s (slot %s) started: %s", worker, mine + 1, info["startup"])
        while max_jobs is None or info["processed"] < max_jobs:
            if _stop_requested(started):
                if running_slots() == [mine]:
                    stop_path().unlink(missing_ok=True)
                info["stopped"] = True
                break
            if time.monotonic() - recovered_at >= RECOVER_EVERY_S:  # E1: another worker's crash frees its items
                recovered_at = time.monotonic()
                try:
                    _recover()
                except Exception:  # operational safety net, logged; tried again next time
                    log.exception("recovering stopped claims failed")
                    info["errors"] += 1
            # 048 T2: a download job for each due mailbox schedule (185: a domain's tick, `jav/runtime/job_kinds.py`);
            # 057: scan the watched work folders that are due. 063: a scheduler error does not stop the worker (the
            # error is logged and retried in the next round). 146: the workflows' automatic chain moves on (at most
            # every workflows.TICK_EVERY_S); 229: then every case of the process core with something to do now (an
            # event, a due timer, a ready step), of any process definition (before, only the workflows' cases)
            # 231 (C1b): the cases an email starts by itself (at most every intake.TICK_EVERY_S)
            # E1: only the first slot's worker runs the ticks, so a schedule never runs twice at once
            ticks = ((*((t.name, t.run) for t in job_kinds.ticks()), ("folders.tick", app_settings.tick),
                      ("workflows.tick", workflows.tick), ("intake.tick", intake.tick),
                      ("process.turn_due", process_engine.turn_due))) if mine == 0 else ()
            for name, tick in ticks:
                try:
                    tick()
                except Exception:  # operational safety net, logged
                    log.exception("%s failed", name)
                    info["errors"] += 1
            try:
                job = claim_next(worker, holder)
            except Exception:  # e.g. a store locked for long: wait, then try again
                log.exception("claim failed")
                info["errors"] += 1
                if once:
                    break
                time.sleep(idle_sleep_s)
                continue
            if job is None:
                if once:
                    break
                time.sleep(idle_sleep_s)
                continue
            try:
                res = handle(job)
            except Exception as exc:  # operational safety net: the job is closed, the loop carries on
                log.exception("job %s (%s) failed unexpectedly", job.id, job.kind)
                info["errors"] += 1
                res = _fail_unexpected(job, exc)
            info["processed"] += 1
            info["results"][res] = info["results"].get(res, 0) + 1
        log.info("worker %s (slot %s) stopped: processed=%s results=%s errors=%s", worker, mine + 1, info["processed"],
                 info["results"], info["errors"])
    return info
