"""Burr state machine: processes one invoice-type document on the S (select) or G (generate+verify) path.

    load_pdf ─┬─ ocr_pdf ─── needs_ocr                       (no text layer; OCR unavailable / returned no text)
              │     ├─────────────────────────────┐          (OCR text: same route as a text layer)
    load_text ┤     │                             │          (190: a text or table input, laid out like a PDF)
              ├─ find_candidates → jev_select → normalize_picks ─┐        [S]
              └─ extract_llm ─┬─ jev_verify ──┬─ normalize_llm ──┤        [G]
                              ├─ code_verify ─┘                  │  (085: G without JEV)
                              └─ decide_route (LLM error)        │
                                                    validate ←───┘
                                                    decide_route → ground → save ─┬─ done
                                                                                  └─ needs_review

One run takes exactly one path: `arm` is S or G, chosen by the recipe or the measurement. There is no agreement gate
between the two paths; the route (auto or review) comes from the policy (`jav/ai/policy.py`, thresholds in
`configs/policy.json`), the pack's required and high-stakes fields and the validators. `ground` (045) finds each
field's source location on the word layer, in code, before the save.

Typed Pydantic state (`FlowState`), `@action.pydantic` actions. Every AI call goes through the adapter layer
(`jav.ai.jev`); the `run_id` is the backbone: the ledger, datapoints and review_queue refer to it. The review latch
is additive.

The graph is type-independent: the type pack of `state.doc_type` (`jav/ai/typepack.py`, `configs/types/<type>.json`)
supplies the field list, the candidate profile, the call sites, the prompt / schema, the validators and the required /
high-stakes fields. Every pack in `configs/types/` runs on it, e.g. `invoice_hu` (Hungarian invoice), `invoice_foreign`
(foreign invoice, ported on 2026-09-20) and the utility-bill packs.

190 (plan 189 A2b): a pack whose `inputs` name `text` or `table` also reads a document given as text (an email's own
text, `source_text`) or a text or table file; such a run enters at `load_text` instead of `load_pdf`, and from there
on the graph is the same. A PDF's run is unchanged.
"""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Any

from burr.core import ApplicationBuilder, Condition, action, default, expr, when
from burr.core.application import Application
from burr.integrations.pydantic import PydanticTypingSystem

from jav.ai import checks, policy
from jav.core import card_numbers, cfg, store, trace
from jav.core.config import TRACKER_PROJECTS
from jav.ai import engine as engines
from jav.ai.engine import with_engine
from jav.ai.models import FlowState
from jav.flows import persistence
from jav.ai.typepack import get as get_pack
from jav.core.digest import file_sha256 as _sha256

TERMINALS = ["done", "needs_review", "needs_ocr"]
PARTITION = "invoice"  # partition of the durable state store (066 Á08: the worker finds the saved state by it)
# 188 (plan 185 T3b): the record was `invoice` in the state; a state saved before is read under `record`
persistence.rename_saved_keys(PARTITION, {"invoice": "record"})
persistence.rename_saved_keys(PARTITION, {"jev": "engine"}, convert={"jev": engines.of_flag})  # 265: the engine's name


def tracker_project(doc_type: str) -> str:
    return TRACKER_PROJECTS.get(doc_type, TRACKER_PROJECTS.get("invoice", "jav_invoice"))


def _year_hint(path: str) -> int | None:
    m = re.search(r"(20\d{2})", Path(path).name) or re.search(r"[\\/](20\d{2})[\\/]", path)
    return int(m.group(1)) if m else None


# --- actions ---------------------------------------------------------------------------


@action.pydantic(reads=["source_path", "read_path", "needs_review", "review_reasons"],
                 writes=["text", "lines", "page_count", "has_text_layer", "layout", "doc_id", "text_source", "source_layer_id",
                         "needs_review", "review_reasons", "ocr_conf", "ocr_low_conf_ratio", "ocr_engine", "ocr_escalated",
                         "ocr_escalation"])
def load_pdf(state: FlowState) -> FlowState:
    from jav.documents import pdf_input, source_layer

    pdf, state.doc_id, coverage = pdf_input.read_source(state.source_path, state.read_path)
    state.text = pdf.text
    state.lines = pdf.lines
    state.layout = pdf.layout
    state.page_count = pdf.page_count
    state.has_text_layer = pdf.has_text_layer
    state.text_source = pdf.text_source
    if pdf.has_text_layer:  # for a PDF without text the OCR step saves the layer
        state.source_layer_id = source_layer.save_from_pdftext(state.doc_id, pdf)
        policy.require_review(state, *coverage)
        policy.require_review(state, *_scanned_page_reasons(state, pdf))
    return state


def _scanned_page_reasons(state: FlowState, pdf: Any) -> list[str]:
    """282: the recognised scans of a text document: their signals go into the state raw, and their to-dos follow the
    same quality rule as a scanned document's (`policy.ocr_review_reasons`, the owner's decision of 2026-11-29). Only
    when a recognised page gave usable text: a page without it is still unread, and its `pdf:pages_without_text` to-do
    says so. V3: the escalation's decision goes into the state to be traced with the save, and a blocked escalation
    raises its to-do (`ocr:escalation_blocked:*`), as for a scanned document."""
    from jav.documents.ocr import escalation_review_reasons

    signals = pdf.page_recognition
    if not signals:
        return []
    state.ocr_conf, state.ocr_low_conf_ratio = signals.get("mean_conf"), signals.get("low_conf_ratio")
    state.ocr_engine = signals.get("engine")
    state.ocr_escalated = "escalated_from" in signals
    state.ocr_escalation = signals.get("escalation")
    blocked = escalation_review_reasons(signals)
    if not set(pdf.recognised_pages) - set(pdf.pages_without_text):
        return blocked
    return [*policy.ocr_review_reasons(state.ocr_conf, state.ocr_low_conf_ratio), *blocked]


@action.pydantic(reads=["source_path", "read_path", "source_text", "needs_review", "review_reasons"],
                 writes=["text", "lines", "page_count", "has_text_layer", "layout", "doc_id", "text_source",
                         "needs_review", "review_reasons"])
def load_text(state: FlowState) -> FlowState:
    """190 (plan 189 A2b): a document given as text (`source_text`, an email's own text; its identity is the text's
    digest) or a text or table file (its identity is the file's digest, as a PDF's), laid out by the PDF reader's line
    and cell builder (`jav.documents.text_document`). No word layer. An empty text has nothing to extract: a `text:empty` to-do,
    straight to the decision."""
    from jav.documents import text_document

    if state.source_text is not None:
        doc, state.doc_id = text_document.layout_text(state.source_text), text_document.text_digest(state.source_text)
    else:
        path = state.read_path or state.source_path
        doc, state.doc_id = text_document.layout_text(text_document.read_file(path), path=path), _sha256(path)
    state.text, state.lines, state.layout = doc.text, doc.lines, doc.layout
    state.page_count, state.has_text_layer, state.text_source = doc.page_count, doc.has_text_layer, doc.text_source
    if doc.text_source is None:
        policy.require_review(state, "text:empty")
    return state


@action.pydantic(
    reads=["source_path", "read_path", "page_count", "doc_id", "needs_review", "review_reasons"],
    writes=["text", "lines", "layout", "text_source", "ocr_conf", "ocr_low_conf_ratio", "ocr_engine", "ocr_escalated", "needs_review", "review_reasons",
            "source_layer_id", "ocr_escalation"],
)
def ocr_pdf(state: FlowState) -> FlowState:
    """PDF without text: OCR (jav/documents/ocr.py, with a disk cache) -> the same layout (lines, cells) as for a text layer.
    The OCR quality signals go into the state raw; weak OCR raises reviews per the policy's `ocr` thresholds. No
    engine / no usable text: `text_source` stays None -> `needs_ocr` terminal (the flow does not crash)."""
    from jav.documents import pdf_input, source_layer
    from jav.documents.ocr import escalation_review_reasons

    recognised = pdf_input.recognise(state.source_path, state.read_path, state.doc_id, state.page_count)
    if recognised.pdf is None:
        policy.require_review(state, recognised.unavailable)
        return state
    pdf, signals = recognised.pdf, recognised.signals
    state.text, state.lines, state.layout = pdf.text, pdf.lines, pdf.layout
    state.text_source = pdf.text_source
    state.ocr_conf = signals.get("mean_conf")
    state.ocr_low_conf_ratio = signals.get("low_conf_ratio")
    state.ocr_engine = signals.get("engine")
    state.ocr_escalated = recognised.escalated
    state.ocr_escalation = signals.get("escalation")  # 218 (P3b): what the escalation's decision read, traced with the save

    state.source_layer_id = source_layer.save_from_pdftext(state.doc_id, pdf) if pdf.text_source else None
    if pdf.text_source is None:
        policy.require_review(state, "ocr:no_text")
    policy.require_review(state, *policy.ocr_review_reasons(state.ocr_conf, state.ocr_low_conf_ratio))
    policy.require_review(state, *policy.ocr_coverage_reasons(state.page_count, signals.get("pages_ocr")))
    policy.require_review(state, *escalation_review_reasons(signals))  # 075: Azure blocked by the budget
    return state


@action.pydantic(reads=["layout", "doc_type"], writes=["candidates"])
def find_candidates(state: FlowState) -> FlowState:
    from jav.ai.jev_select import find_candidates as s_path_candidates

    state.candidates = s_path_candidates(state.layout, get_pack(state.doc_type))  # 231 (F2c): the S path's own profile
    return state


@action.pydantic(reads=["layout", "candidates", "run_id", "use_cache", "doc_type", "needs_review", "review_reasons"], writes=["picks", "jev_calls", "needs_review", "review_reasons"])
def jev_select(state: FlowState) -> FlowState:
    from jav.ai.jev import JevUnavailableError, get_adapter
    from jav.ai.jev_select import select_fields

    try:
        picks, calls = select_fields(get_adapter(), state.layout, state.candidates, run_id=state.run_id, use_cache=state.use_cache, pack=get_pack(state.doc_type))
    except JevUnavailableError as exc:  # JEV unavailable (ledgered): no picks, record to manual queue; flow survives
        picks, calls = {}, []
        policy.require_review(state, engines.unavailable_todo(exc))
    state.picks = picks
    state.jev_calls = list(calls)  # 272 (K5): the step's own calls (it does not read the field, so nothing came before)
    return state


@action.pydantic(reads=["layout", "picks", "candidates", "doc_type", "needs_review", "review_reasons"], writes=["record", "needs_review", "review_reasons"])
def normalize_picks(state: FlowState) -> FlowState:
    from jav.ai.jev_select import picks_to_record

    inv, reasons = picks_to_record(state.picks, state.candidates, pack=get_pack(state.doc_type), lines=state.layout)
    state.record = inv
    policy.require_review(state, *reasons)
    return state


@action.pydantic(reads=["text", "run_id", "doc_type", "needs_review", "review_reasons"], writes=["llm_output", "llm_token_p", "needs_review", "review_reasons"])
def extract_llm(state: FlowState) -> FlowState:
    from jav.ai.extract_llm import OutputTruncated, extract_scored

    try:
        scored = extract_scored(state.text, run_id=state.run_id, pack=get_pack(state.doc_type))
        state.llm_output, state.llm_token_p = scored.output, scored.token_p  # 091: and its token probabilities
    except OutputTruncated:  # 167 (AI-7): the answer was cut off at its output cap; not asked again, its own to-do
        state.llm_output, state.llm_token_p = None, None
        policy.require_review(state, "llm:truncated")
    except Exception as exc:  # an error is a review reason, not the end of the flow
        # 265 (code review AI-05): with its traceback in the log, so the to-do's cause can be found; by the run, which
        # the step reads (it named the document id, which the step does not read: the log line itself failed)
        logging.getLogger(__name__).exception("the extraction failed in %s", state.run_id)
        state.llm_output, state.llm_token_p = None, None
        policy.require_review(state, f"llm:failed:{type(exc).__name__}")
    return state


@action.pydantic(reads=["layout", "llm_output", "run_id", "use_cache", "doc_type", "source_layer_id", "needs_review", "review_reasons"],
                 writes=["verdicts", "jev_calls", "needs_review", "review_reasons"])
def jev_verify(state: FlowState) -> FlowState:
    from jav.ai.jev import JevUnavailableError, get_adapter
    from jav.ai.jev_verify import code_verdicts, verify

    try:
        verdicts, call = verify(get_adapter(), state.layout, state.llm_output or {}, run_id=state.run_id, use_cache=state.use_cache,
                                pack=get_pack(state.doc_type), layer=_word_layer(state))  # 160 (AI-9): the word layer too
    except JevUnavailableError as exc:  # without verification the extract cannot be accepted automatically
        # 085: the code's own source check and the required fields still count (before 085 they were dropped too)
        state.verdicts = code_verdicts(state.layout or [], state.llm_output or {}, pack=get_pack(state.doc_type),
                                       layer=_word_layer(state))
        policy.require_review(state, engines.unavailable_todo(exc))
        return state
    state.verdicts = verdicts
    state.jev_calls = [call]  # 272 (K5): the step's own call (it does not read the field, so nothing came before)
    return state


@action.pydantic(reads=["layout", "llm_output", "doc_type", "source_layer_id"], writes=["verdicts"])
def code_verify(state: FlowState) -> FlowState:
    """085: the G path without JEV: only the code's own source check (every extracted value must be printed on the
    document); no JEV question, so the remaining checks are the pack's validators and its required fields. 092: the
    word layer too, by the box's rules, so a value with a box is never reported as not printed."""
    from jav.ai.jev_verify import code_verdicts

    state.verdicts = code_verdicts(state.layout or [], state.llm_output or {}, pack=get_pack(state.doc_type),
                                   layer=_word_layer(state))
    return state


def _word_layer(state: FlowState):
    """The item's word layer for the code's source check (None: an item without one, e.g. an old state)."""
    from jav.documents import source_layer

    return source_layer.load(state.source_layer_id) if state.source_layer_id else None


@action.pydantic(reads=["layout", "llm_output", "doc_type", "needs_review", "review_reasons"], writes=["record", "needs_review", "review_reasons"])
def normalize_llm(state: FlowState) -> FlowState:
    from jav.core.dates import document_date_order
    from jav.core.numbers import document_convention

    # 081: a value GPT copied in the document's own notation ("28.000") is read with that notation, never as 28; 084: a
    # date GPT copied as printed ("04/12/2022") follows the document's own day/month order, or gets a to-do
    texts = [ln.text for ln in state.layout or []]
    convention = document_convention(texts)
    inv, reasons = get_pack(state.doc_type).normalize(state.llm_output or {}, convention=convention,
                                                      date_order=document_date_order(texts))
    state.record = inv
    policy.require_review(state, *reasons)
    return state


@action.pydantic(reads=["record", "doc_type", "doc_id"], writes=["validation"])
def validate(state: FlowState) -> FlowState:
    from jav.ai.validators import run_all

    # 121: the document's identity, for the checks that compare it with earlier documents (party_orientation)
    state.validation = (run_all(state.record, get_pack(state.doc_type).validators, doc_id=state.doc_id, doc_type=state.doc_type)
                        if state.record else [])
    return state


@action.pydantic(
    reads=["arm", "picks", "verdicts", "validation", "record", "doc_type", "doc_id", "engine", "llm_token_p", "needs_review",
           "review_reasons"],
    writes=["route", "needs_review", "review_reasons", "route_inputs", "check_traces"],
)
def decide_route(state: FlowState) -> FlowState:
    # 126: the duplicate check compares the document with the earlier ones in the store (worker runs only); 218 (P3b):
    # what the decision read is kept for its trace (`route_inputs`)
    state.route = policy.decide(state)
    return state


def _gpt_confidence(state: FlowState) -> None:
    """091 (backlog F-gpt-field-confidence): on the G path without a JEV verification, every field's confidence is the
    token probability of its value capped by the code's evidence (`policy.gpt_field_confidence`); the basis is kept
    with it, so the review and the measurement can tell the two apart. The to-do of a low one comes earlier, in
    `decide_route`, from the same token probability (092, `policy.apply_gpt_confidence_policy`)."""
    failed = {c.name.split(":", 1)[1] for c in state.validation if not c.ok and ":" in c.name}
    measure = policy.GPT_FIELD_CONFIDENCE["measure"]
    for f, entry in state.provenance.items():
        token_p = (state.llm_token_p or {}).get(f)
        entry["confidence"] = policy.gpt_field_confidence(token_p, entry.get("status"), failed_check=f in failed)
        entry["confidence_basis"] = {"source": "gpt", "measure": measure,
                                     "token": token_p.get(measure) if token_p else None, "failed_check": f in failed}


@action.pydantic(reads=["arm", "doc_type", "source_layer_id", "picks", "candidates", "record", "verdicts", "llm_token_p", "validation"],
                 writes=["provenance"])
def ground(state: FlowState) -> FlowState:
    """045: per-field source location on the word layer (code, no AI call). S path: the chosen candidate on its own
    line, plus the other candidates with their probabilities; G path: the value is searched for with its label context.
    An error here does not stop the process: the field goes on without a source location (`status=error`), the reason
    is logged."""
    from jav.ai import grounding
    from jav.documents import source_layer

    pack = get_pack(state.doc_type)
    fields = {f: pack.kind(f) for f in pack.header_fields}
    values = state.record.to_datapoints(pack.header_fields) if state.record is not None else {}
    try:
        layer = source_layer.load(state.source_layer_id) if state.source_layer_id else None
        if state.arm == "S":
            from jav.ai.jev_select import field_confidence

            conf = field_confidence(state.picks)
            state.provenance = grounding.ground_picks(layer, fields=fields, values=values, picks=state.picks,
                                                      candidates=state.candidates, confidence=conf)
        else:
            flags = state.verdicts.flags if state.verdicts else {}
            conf = {f: round(1 - max(d.values()), 4) for f, d in flags.items() if d}
            state.provenance = grounding.ground_values(layer, fields=fields, values=values, confidence=conf)
            if state.verdicts is not None and state.verdicts.source == "code":
                _gpt_confidence(state)
        if state.record is not None and pack.list_fields:  # 053: locations of the line-item list rows
            record = state.record.to_datapoints(pack.record_fields)
            lists = {f: record.get(f) or [] for f in pack.list_fields}
            state.provenance.update(grounding.ground_lists(layer, lists=lists, kinds={f: dict(v) for f, v in pack.list_fields.items()}))
    except Exception as exc:  # source location is auxiliary; saving the result must not depend on it
        # 265 (R5): by the source layer, which the step reads (the document id it named is not, so the warning failed)
        logging.getLogger(__name__).warning("grounding failed on layer %s: %s", state.source_layer_id, exc, exc_info=True)
        state.provenance = {f: {"status": "error", "method": None, "error": f"{type(exc).__name__}"} for f in fields}
    return state


@action.pydantic(
    reads=["run_id", "doc_id", "doc_type", "arm", "source_path", "has_text_layer", "text_source", "page_count", "record", "picks", "verdicts",
           "validation", "route", "review_reasons", "needs_review", "provenance", "source_layer_id", "detail_probabilities",
           "route_inputs", "ocr_escalation", "check_traces"],
    writes=[],
)
def save(state: FlowState) -> FlowState:
    """Durable save: documents + datapoints (+ review_queue if it goes to a person). Idempotent per run_id. 218 (P3b):
    the document, its record, its to-dos and the route decision's trace in one write transaction: the store's own
    writes join it as savepoints (`store.session`), so a stop in between leaves none of them (before: four to six)."""
    with store.session(), store.connect() as c:
        store.begin_immediate(c)
        _save(state, c)
    return state


def _trace(c: Any, state: FlowState) -> None:
    """The route's decision, in the save's transaction (and the OCR escalation's of a document without a text layer); a
    state decided before the trace (resumed at its save) has none."""
    from jav.documents import ocr

    ocr.trace_escalation(c, state.ocr_escalation, doc_id=state.doc_id, run_id=state.run_id)
    for t in state.check_traces:  # the cross-document checks' decisions, before the route they feed
        trace.record_in(c, t["point"], subject=("document", state.doc_id), inputs=t["inputs"],
                        outcome=trace.point(t["point"]).rule(t["inputs"]), keys=t["keys"], run_id=state.run_id)
    if state.route_inputs is not None:
        trace.record_in(c, policy.ROUTE_POINT, subject=("document", state.doc_id), inputs=state.route_inputs,
                        outcome=policy.route_rule(state.route_inputs), keys=policy.route_keys(state.route_inputs),
                        run_id=state.run_id)


def _save(state: FlowState, c: Any) -> None:
    pack = get_pack(state.doc_type)
    store.upsert_document(
        doc_id=state.doc_id,
        source_path=state.source_path,
        has_text=state.text_source is not None,  # text layer OR OCR text
        page_count=state.page_count,
        year=_year_hint(state.source_path),
        doc_type=pack.parent or pack.key,  # 047: coarse (M1) category here; the detailed type is in datapoints
        run_id=state.run_id,
    )
    store.review_close(subject_kind="document", subject_id=state.doc_id, producer=policy.OCR_REVIEW_PRODUCER, run_id=state.run_id)  # 066: there is text now
    if state.record is not None:
        rec_conf = None
        evidence = None
        if state.arm == "S":
            from jav.ai.jev_select import field_confidence, record_conf, site_for

            field_conf = field_confidence(state.picks)
            rec_conf = record_conf(state.picks)
            evidence = {f: {"line_no": p.line_no, "present_p": p.present_p} for f, p in state.picks.items() if p.n_options > 0}
            config_hash = site_for(pack.key).config_hash
        else:
            from jav.ai.jev_verify import site_for as verify_site_for

            field_conf = {f: max(d.values()) for f, d in (state.verdicts.flags.items() if state.verdicts else [])}
            # 085: without a JEV verification the result rests on the pack (extraction, code checks), not on the call site
            code_only = state.verdicts is not None and state.verdicts.source == "code"
            config_hash = cfg.combine(pack.config_hash, "code_verify") if code_only else verify_site_for(pack.key).config_hash
        store.insert_datapoints(
            run_id=state.run_id,
            doc_id=state.doc_id,
            doc_type=state.doc_type,
            arm=state.arm,
            # 153 (review C4): a full card number is never saved (a card statement processed as a document)
            datapoints=card_numbers.mask_values(state.record.to_datapoints(pack.record_fields)),
            field_conf=field_conf,
            validation=[v.model_dump() for v in state.validation],
            route=state.route,
            review_reasons=state.review_reasons,
            final_status="needs_review" if state.needs_review else "done",
            config_hash=datapoint_config_hash(config_hash),
            record_conf=rec_conf,
            evidence=evidence,
            provenance=state.provenance or None,
            source_layer_id=state.source_layer_id,
        )
    if state.needs_review:
        store.review_enqueue(
            subject_kind="document",
            subject_id=state.doc_id,
            run_id=state.run_id,
            reasons=state.review_reasons,
            producer=f"m2:{state.arm}",
            payload={"arm": state.arm, "doc_type": state.doc_type, "datapoints": state.record.to_datapoints(pack.record_fields) if state.record else None},
        )
    checks.saved(state)  # 149 (185: the finance domain's check, `own_parties.confirm_detail_by_direction`)
    _trace(c, state)


@action.pydantic(reads=[], writes=["final_status"])
def done(state: FlowState) -> FlowState:
    state.final_status = "done"
    return state


@action.pydantic(reads=[], writes=["final_status"])
def needs_review(state: FlowState) -> FlowState:
    state.final_status = "needs_review"
    return state


@action.pydantic(reads=["run_id", "doc_id", "source_path", "page_count", "doc_type", "review_reasons", "ocr_escalation"],
                 writes=["final_status", "route"])
def needs_ocr(state: FlowState) -> FlowState:
    """218 (P3b): the document, its to-do and the OCR escalation's trace in one write transaction."""
    from jav.documents import ocr

    state.final_status = "needs_ocr"
    state.route = "ocr"
    with store.session(), store.connect() as c:
        store.begin_immediate(c)
        store.upsert_document(
            doc_id=state.doc_id, source_path=state.source_path, has_text=False, page_count=state.page_count,
            year=_year_hint(state.source_path), doc_type=get_pack(state.doc_type).parent or state.doc_type, run_id=state.run_id,
        )
        # 066 Á01: a document without text is a to-do, else the run would be "done" and approvable with nothing extracted
        store.review_enqueue(subject_kind="document", subject_id=state.doc_id, run_id=state.run_id, producer=policy.OCR_REVIEW_PRODUCER,
                             reasons=[r for r in state.review_reasons if r.startswith("ocr:")] or ["ocr:no_text"])
        ocr.trace_escalation(c, state.ocr_escalation, doc_id=state.doc_id, run_id=state.run_id)
    return state


TRANSITIONS = [
    ("load_text", "decide_route", expr("text_source is None")),
    ("load_text", "find_candidates", when(arm="S")),
    ("load_text", "extract_llm", when(arm="G")),
    ("load_pdf", "ocr_pdf", when(has_text_layer=False)),
    ("load_pdf", "find_candidates", when(arm="S")),
    ("load_pdf", "extract_llm", when(arm="G")),
    ("ocr_pdf", "needs_ocr", expr("text_source != 'ocr'")),
    ("ocr_pdf", "find_candidates", when(arm="S")),
    ("ocr_pdf", "extract_llm", when(arm="G")),
    ("find_candidates", "jev_select"),
    ("jev_select", "normalize_picks"),
    ("normalize_picks", "validate"),
    ("extract_llm", "code_verify", Condition(["llm_output", "engine"], lambda s: s["llm_output"] is not None
                                             and not engines.get(s["engine"]).judged,
                                             name="llm_output is not None and the engine has no judgement service")),
    ("extract_llm", "jev_verify", expr("llm_output is not None")),
    ("extract_llm", "decide_route", default),
    ("jev_verify", "normalize_llm"),
    ("code_verify", "normalize_llm"),
    ("normalize_llm", "validate"),
    ("validate", "decide_route"),
    ("decide_route", "ground"),
    ("ground", "save"),
    ("save", "done", when(route="auto")),
    ("save", "needs_review", default),
]

CONTRACT = {  # graph declaration: FLOW.md + Mermaid + lint come from it (jav/flows/contract.py, `python -m jav.cli flows`)
    "name": "invoice",
    "phases": ["load", "extract", "normalize", "decide", "persist", "terminal"],
    "steps": [
        ("load_pdf", "load"), ("ocr_pdf", "load"), ("load_text", "load"),
        ("find_candidates", "extract"), ("jev_select", "extract"), ("extract_llm", "extract"), ("jev_verify", "extract"), ("code_verify", "extract"),
        ("normalize_picks", "normalize"), ("normalize_llm", "normalize"),
        ("validate", "decide"), ("decide_route", "decide"),
        ("ground", "persist"), ("save", "persist"),
        ("done", "terminal"), ("needs_review", "terminal"), ("needs_ocr", "terminal"),
    ],
    "edges": [
        ("load_text", "decide_route", "empty text"), ("load_text", "find_candidates", "S path"),
        ("load_text", "extract_llm", "G path"),
        ("load_pdf", "ocr_pdf", "no text layer"), ("load_pdf", "find_candidates", "S path"), ("load_pdf", "extract_llm", "G path"),
        ("ocr_pdf", "needs_ocr", "no OCR / no text"), ("ocr_pdf", "find_candidates", "S path"), ("ocr_pdf", "extract_llm", "G path"),
        ("find_candidates", "jev_select"), ("jev_select", "normalize_picks"), ("normalize_picks", "validate"),
        ("extract_llm", "code_verify", "extract, without JEV"), ("extract_llm", "jev_verify", "an extraction"),
        ("extract_llm", "decide_route", "LLM error"),
        ("jev_verify", "normalize_llm"), ("code_verify", "normalize_llm"), ("normalize_llm", "validate"),
        ("validate", "decide_route"), ("decide_route", "ground"), ("ground", "save"),
        ("save", "done", "route auto"), ("save", "needs_review", "otherwise"),
    ],
    "step_meta": {
        "load_pdf": {"kind": "det", "note": "pdfplumber word-level reconstruction, sha256 doc_id; the text-layer test of the document and of each page; the scanned pages without text of their own (images over the share in configs/ocr.json scanned_pages) are recognised locally by their own page numbers, a weak local recognition is escalated to Azure DI for those pages only by a scanned document's rule (within the run's Azure budget; a block raises ocr:escalation_blocked:*), a weak recognition that goes on gives the ocr:* to-dos of a scanned document, and a page still unread is the pdf:pages_without_text to-do; the word layer (word boxes, the recognised pages marked) is saved"},
        "load_text": {"kind": "det", "note": "A pack that reads text or tables: an email's own text (the text's digest is the doc_id) or a text / table file (the table through the isolated native reader), laid out by the PDF reader's line and cell builder (three spaces = a column); no word layer; an empty text is a text:empty to-do"},
        "ocr_pdf": {"kind": "det", "note": "a PDF without text: page images (pypdfium2) and tesseract word boxes (native; a weak result is escalated to Azure DI within the run's budget) -> the same line and cell building; the word layer is saved; a disk cache in runs/ocr/; the quality signals raw, weak OCR a review reason (policy ocr)"},
        "find_candidates": {"kind": "det", "note": "S path: deterministic, ordered, masking candidate finders with the S path's candidate profile (configs/candidate_profiles.json): iban -> tax_id -> date -> invoice_number -> money; names and addresses on cells"},
        "jev_select": {"kind": "jev", "note": "S path: batched Choice requests (parties / header / money) from the pack's select call site, a focused state, none always an option, a presence Noul per field (also without candidates, for the optional fields checked, only within an existing request)"},
        "extract_llm": {"kind": "llm", "note": "G path: GPT extraction with the pack's legacy prompt and schema (Pydantic AI), the one generative step"},
        "jev_verify": {"kind": "jev", "note": "G path: evidence matching in code (unsupported), then a Noul fan-out in one request (off_target, wrong_kind, incomplete, absence_wrong, and the document-level questions whose fields the extraction has) from the pack's verify call site"},
        "code_verify": {"kind": "det", "note": "the G path without JEV: the code's own source check only (every extracted value must be printed on the document, otherwise a source:not_found to-do); no JEV question"},
        "normalize_picks": {"kind": "det", "note": "S path: label -> a typed value by the pack's field kinds (Decimal, date), consistency reasons from code"},
        "normalize_llm": {"kind": "det", "note": "G path: the extraction dictionary -> a normalised record by the pack's field kinds"},
        "validate": {"kind": "det", "note": "the pack's validators (the legacy rules.json): the VAT equation, the date order, the tax number's check digit, IBAN mod-97, format patterns"},
        "decide_route": {"kind": "det", "note": "policy.decide: thresholds (configs/policy.json), the pack's required and high-stakes fields, the additive review latch -> auto | human"},
        "ground": {"kind": "det", "note": "each field's source place on the word layer (S: the chosen candidate's line and the other candidates; G: a code search with the label, configs/grounding.json); on an error it goes on without a source place"},
        "save": {"kind": "store", "note": "documents + datapoints (a confidence per field, the call site's config_hash) + review_queue; an uncertain detailed type between an outgoing and an incoming pack is settled by the own parties' direction (confirm_detail_by_direction); one write transaction with the route decision's trace (extract.route) and the OCR escalation's (ocr.escalation)"},
        "done": {"kind": "terminal", "note": "auto - accepted"},
        "needs_review": {"kind": "terminal", "note": "human - in the review queue, with reasons"},
        "needs_ocr": {"kind": "terminal", "note": "a PDF without text, and OCR gave no usable text either (or there is no OCR engine): documents has_text=0; a to-do (producer `ocr`, ocr:*), closed by a save with text; one write transaction with the OCR escalation's trace (ocr.escalation)"},
    },
    "terminals": TERMINALS,
    "doc_note": "M2 data-point extraction - one graph with two extraction paths, and every run takes exactly one of them (arm S: code candidates + JEV Choice; arm G: GPT extraction + JEV Noul verification, or the code's own source check without JEV). There is no agreement gate between the paths: the route (auto or review) comes from the policy's thresholds (configs/policy.json), the pack's required and high-stakes fields, the validators and the additive review latch. Type-independent: the type pack (configs/types/<type>.json: invoice_hu, invoice_foreign, the utility bills, ...) supplies the fields, questions, prompt and validators. A PDF without a text layer goes through the OCR step (ocr_pdf) onto the same layout. Every AI call goes through the adapter layer (cache + ledger + config_hash).",
}


def datapoint_config_hash(site_hash: str) -> str:
    """067 (066 Á18): a saved data point's config hash combines the call site's (with pack and instruction) and the
    policy's: the bands and thresholds also shape the result (to-do, route)."""
    return cfg.combine(site_hash, policy.config_hash())


def new_run_id(case_id: str, arm: str, run_no: int) -> str:
    return f"{case_id}-{arm}-r{run_no}-{uuid.uuid4().hex[:8]}"


def build_app(
    source_path: str, case_id: str, arm: str, run_no: int = 1, tracker: bool = True, use_cache: bool = True, *, doc_type: str,
    run_id: str | None = None, persister=None, read_path: str | None = None, engine: str = "jev",
    detail_probabilities: dict[str, float] | None = None, source_text: str | None = None,
) -> Application:
    """`persister` (040 K1, supplied by the worker): durable state persistence after every step; with the same `run_id`
    the run resumes at the next step. Without it, the earlier behaviour: a new identifier, no persistence.
    `read_path`: the document's bytes are read from here (its source instance); everything else uses `source_path`.
    `engine` (265): the AI engine (configs/engines.json); one without a judgement service (085: until 265 `jev=False`)
    runs only the G path, verified by the code alone (`code_verify`).
    `detail_probabilities` (149): the detection's answer on the detailed type, for the saved stage's direction check
    (`own_parties.confirm_detail_by_direction`). `source_text` (190): the document is this text (an email's own text), not
    the file; a text or table file is read as text too. Either needs a pack that takes that input (`inputs`)."""
    from jav.documents import text_document

    pack = get_pack(doc_type)  # unknown type pack -> error right here, not in the middle of the graph
    kind = "text" if source_text is not None else text_document.input_kind(source_path)
    if kind not in pack.inputs:
        raise ValueError(f"the {doc_type} type pack does not read {kind} input (it reads: {', '.join(pack.inputs)})")
    entry = "load_pdf" if kind == "pdf" else "load_text"
    if arm not in pack.arms:
        raise ValueError(f"the {doc_type} type pack runs only on these paths: {', '.join(pack.arms)} (asked: {arm})")
    e = engines.get(engine)
    if not e.judged and arm != "G":
        raise ValueError(f"without a judgement service only the G path runs (engine {e.id}, requested: {arm})")
    run_id = run_id or new_run_id(case_id, arm, run_no)
    initial = FlowState(source_path=source_path, read_path=read_path, case_id=case_id, arm=arm, run_no=run_no, run_id=run_id,
                        use_cache=use_cache, doc_type=doc_type, engine=e.id, detail_probabilities=detail_probabilities or {},
                        source_text=source_text)
    builder = (
        ApplicationBuilder()
        .with_typing(PydanticTypingSystem(FlowState))
        .with_actions(
            load_pdf, ocr_pdf, load_text, find_candidates, jev_select, normalize_picks, extract_llm, jev_verify, code_verify, normalize_llm,
            validate, decide_route, ground, save, done, needs_review, needs_ocr,
        )
        .with_transitions(*TRANSITIONS)
        .with_identifiers(app_id=run_id, partition_key=PARTITION if persister is not None else None)
    )
    if persister is not None:
        builder = (builder.initialize_from(persister, resume_at_next_action=True, default_state=initial.model_dump(),
                                           default_entrypoint=entry).with_state_persister(persister))
    else:
        builder = builder.with_state(initial).with_entrypoint(entry)
    if tracker:
        builder = builder.with_tracker("local", project=tracker_project(doc_type))
    return with_engine(builder, e).build()  # 160/265: the engine's judgement service; without one, a question is refused


def run_one(
    source_path: str, case_id: str, arm: str, run_no: int = 1, tracker: bool = True, use_cache: bool = True, *, doc_type: str,
    engine: str = "jev", source_text: str | None = None,
) -> FlowState:
    """`engine` (265): the AI engine; one without a judgement service runs the G path verified by the code alone (086).
    `source_text` (190): the document is this text."""
    app = build_app(source_path, case_id, arm, run_no=run_no, tracker=tracker, use_cache=use_cache, doc_type=doc_type,
                    engine=engine, source_text=source_text)
    _, _, state = app.run(halt_after=TERMINALS)
    return state.data
