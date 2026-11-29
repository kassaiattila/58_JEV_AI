# Architecture: Where each decision is made, and the procedure for a change

**Plain-language summary.** Each decision is made by the tool that measurement shows to be suited to it. Exact
calculations and the matching of numbers, dates and sources are done in code; JEV and GPT may each be used, separately
or together, to interpret, extract, classify and verify. This page names who decides what, which measurement follows
each kind of change (a description, an instruction, a threshold), and where a developer finds the rules and tools of
the work.

This page is one part of the [architecture](../ARCHITECTURE.md); the overview lists all of them.

## 3. Where each decision is made — the decision hierarchy in practice

1. **Code** (deterministic, tested): candidate finders, validators, body cleaning, anchor features, evidence matching,
   `next_flow`, the review latch. This is the mechanism.
2. **JEV** (judgement over a finite set of options): one of the tools for selection, presence and verification steps. One call site = one JSON config
   + one `build_state` + one `build_questions` + one `jev.ask(...)` through the adapter. Raw probability goes into the state,
   thresholds only into versioned rule files (the shared bands in `policy.json`; a domain's own rules in its own
   file, such as `email.json`): a named band set per call site (`band_for`), Noul no / uncertain / yes,
   Choice auto / uncertain / human (confidence threshold + gap to the second option); the `uncertain` band triggers review only
   with `uncertain_review: true`. Because of the request-hash cache, the same (concrete model version, state, questions) gives the same answer
   for $0; the configured model is a concrete version (`configs/models.json` `jev.model`, `jev-1.14.0`), so
   the answers do not change by themselves; the provider's moving name (`jev.watch_alias`, `jev-latest`) is only resolved
   with a probe by the daily backup (`runs/cache/_model_versions.json`, 24 h TTL; `jav/ai/jev_version.py`), and the
   start-up check and the Operations page say when it points to a newer version (switching is a decision with a
   measurement). An alias still works as the model and is resolved the same way. If JEV still
   does not answer after the SDK retries, the adapter writes a ledger entry (`error`) and raises `JevUnavailableError`; the flows turn this
   into a `jev_unavailable:<reason>` review (M1/M3 `final_status = jev_unavailable`) instead of crashing. A request refused
   for the token limit (`max_tokens_exceeded`) is remembered under its key and the concrete version that refused it
   (`runs/cache/too_large/`); it is refused again without a call, with the same reason, so the request-size frame
   (`jav/ai/jev_budget.py`) goes on to its tighter request at once and a free round can answer it. Processing without JEV
   is a guarantee (`jav/ai/engine.py`): a flow application built with an engine without a judgement service (`engine="gpt"`) runs every step inside `jev.disabled()`, so a
   JEV question asked anyway is refused before the model probe, the cache and the call log (`JevUnavailableError("disabled")`,
   the `jev_unavailable:disabled` to-do; `get_adapter()` refuses too, whatever adapter a run installed). In the tests the refusal
   fails the test (`tests/conftest.py`); a test of the refusal itself is marked `jev_refusal` (`tests/test_jev_safety_net_160.py`).
   The engine matrix (`configs/engine_matrix.json`, checked by `jav/devtools/engine_matrix.py` in the preflight) lists every JEV call
   site with its counterpart without JEV or a stated exception, and the tests that cover it; the paired tests
   (`tests/test_paired_*_160.py`) run each flow with JEV and with GPT only. Which engine a run uses: the application's AI engine
   (`app_settings.engine_default`, an `app_options` row; while nothing is saved, JEV and GPT, or GPT only on an installation without a JEV key, `configs/engines.json` `fallback`) is the default of every new
   processing setting that does not name one (`work_recipes.default_params`, `engine_params`): a package without saved settings, a
   mailbox download's package, a watched folder's package, an assignment without `engine`. Saved settings and started runs keep
   their own (a run freezes its settings when it starts); an assignment saved before the engine setting existed (recipes 1.9.0, 2026-10-02) has no `jev` and stays JEV and GPT.
3. **OpenAI, through Pydantic AI**: the existing G path and the general data proposal produce structured proposals and then apply source checking. The graphs described here neither restrict OpenAI to generating extracts nor make JEV the only tool for every interpretive decision: further interpreting, classifying and verifying roles are also permitted, for documents and emails alike. Any new division of labour must be built in on the basis of targeted measurement; source checking, separate cost accounting and manual activation apply to every role. The Burr states are plain Pydantic models, not Pydantic AI.
4. **OCR pipeline**: `jav/documents/ocr.py` + `configs/ocr.json` — PDF without text (a JPEG, PNG or TIFF image is first
   wrapped into a PDF of exactly its pixels, `jav/documents/image_input.py`, the same bytes every time) → page image (pypdfium2,
   300 dpi) → tesseract word boxes (native tesseract on the machine; the Hungarian + English language packs in `tools/tessdata`, the old sidecar
   image's files, pinned by their SHA-256 in `configs/ocr.json` and fetched by `ocr --fetch-langs`, `jav/documents/tessdata.py`; the only local engine, the old sidecar image is no longer one) → the same line/cell builder as for the text layer
   (`jav/documents/pdf.py: build_layout`). A separate graph step (`ocr_pdf`) in the M1 and M2 graphs, a disk cache in `runs/ocr/`,
   raw quality signals in the state, thresholds in the `ocr` block of `policy.json`. The rest of the old sidecar (torch, the matcher)
   has not been ported. When local OCR is weak, `ocr_with_escalation` asks Azure DI (paid): directly over its REST API
   (`jav/documents/azure_di.py`, standard-library HTTP, ported from the old sidecar's provider) with this installation's
   `AZURE_DI_ENDPOINT` and `AZURE_DI_KEY` (the only route; at most `max_pages` pages, a start refused for load
   repeated, a refused start settled at 0, a free check of the endpoint and key with `ocr --check-azure`, and with no
   local engine Azure stands in within the run's budget). The call goes through the
   call log (`azure_recognise`): in a worker run the page count is reserved from the run's Azure budget (recipe switch
   `azure_ocr`); an analysis Azure accepted whose result was then lost, unreadable or not kept is an uncertain call, never
   sent again by itself; a ledger row the store refuses then is logged with its contents instead. A blocked or failed escalation leaves
   the local text and, unless the recipe switch is off, a to-do (`ocr:escalation_blocked:*`: budget, uncertain earlier attempt,
   Azure not set up on this machine or the file not sendable, failed call). The original Azure recognition (word polygons, page size, unit, angle)
   is kept once in the store, under the sha256 of its canonical JSON (`ocr.save_recognition`, artifact kind
   `azure_recognition`), and the digest travels with the recognition signals (`recognition_sha256`); the text, the
   OCR cache key and the call's request hash are unchanged. Detection names the recognition whose text
   went on (`ocr_recognition`; an Azure text cached before its original was kept has none and names nothing), and a scan
   continuing into general facts takes it over in the native reader (`jav/documents/readers/external_recognition.py`, see
   `docs/guides/NATIVE_READERS.md`). Heavy dependencies may only go behind a sidecar.
5. **Isolated PDF reading**: `jav/documents/isolated_pdf.py` + `configs/service.json` `pdf_reader` — the third-party PDF parsers
   (pdfplumber for the text layer, PDFium for the OCR page images, the page sizes and the review page images) run in one
   long-lived helper process per calling process (worker, local service), one request at a time, with a time limit per
   request and a memory limit (on Windows a job object). Our own processing (words → lines and cells) stays in the
   calling process. Over a limit the helper is stopped and replaced; text extraction fails the item with a named error
   (`PdfReaderLimit`, no retry), the OCR page images give a to-do (`ocr:unavailable:PdfRenderLimit`), and a review page
   image is answered with 422. `isolated: false` runs the same functions in-process. The same helper parses a
   tabular statement export (`statement_table.parse_rows`: openpyxl, defusedxml, the CSV reader) within the read time
   limit; a parser error keeps its message and a limit is a named refusal (`StatementTableError`, 422).

## 4. Tuning and changes — the procedure

| Change | Where | What follows |
|---|---|---|
| type or intent description (`what`), boundary (`not_for`), example (`examples`), family (`parent`) | `configs/doc_types.json` / `intents.json` (schema v2), bump `meta.version` + changelog | `detect-golden` / `email-golden` (new hash → live calls), `detect-determinism` / `email-determinism`; `eval-report` (parent-label section); regenerate `docs` |
| JEV instruction, Noul question | `configs/callsites/<callsite>.json` | the same; the local, generated call-site catalogue shows the statistics per version |
| band, threshold, route | `configs/policy.json` (`bands`, `band_for`, routes) | no rerun needed: `eval-report` shows from the raw runs (`runs/*.jsonl`) how many cases would change band |
| model, price, timeout, retry, cache version, alias TTL | `configs/models.json` | bumping `cache_version` invalidates every cache key; a model-version change (detected by the probe) produces a new key by itself |
| graph step | flow module + `CONTRACT` | `flows` lint + FLOW.md |
| code (regex, cleaner, validator) | `jav/<layer>/*.py` + test (TDD) | `pytest`, `recall`, golden |

Pitfalls: a `use_cache=False` run **updates** the cache file (it refreshes the reference), except for the determinism measurement,
which runs under `JevAdapter.no_cache_write()`: no reads and no writes, so the reference answer stays untouched.
The old inbox folders contain attachments only; any change to a Choice criterion means a new cache key. The cache
key contains the concrete model version (introduced with `cache_version` 2): even a fully cached golden run
needs one probe a day (an API key is required; offline, the resolution stored in the file is used, with a warning).

## 5. What Claude needs to know to develop efficiently

- Session protocol: `CLAUDE.md` §2 and the [development guide](../guides/DEVELOPMENT.md) §4; the hooks back it up
  (SessionStart / PreCompact / Stop / review). Session start: `python -m jav.cli preflight` (pytest + UI checks +
  contract lint + engine matrix + configs + git state + data guard + language guard + Ruff ratchet + the local state snapshot, among
  others). Never copy state numbers anywhere by hand: refer to the generated state snapshot.
- Designing a JEV question: `docs/JEV_PLAYBOOK.md` (facts from the docs, gap analysis per call site, checklist).
- A new JEV question: config JSON + `build_questions` (registry reference `registry:<name>`), the `docs.typesafe.ai` cookbook, a test
  modelled on `tests/test_cfg.py`, a golden run before and after.
- A new flow: module + `CONTRACT` + `TERMINALS` + `build_app` (tracker project in `models.json`) + lint + a golden runner
  modelled on `evals_*.py`; a flow never imports an SDK, only the adapter.
- Search the legacy project first (`CLAUDE.md` §3).

---

Previous: [The process from an email to a decision, and the five planes](process.md) · [Overview](../ARCHITECTURE.md) · Next: [Work packages, runs, the local service and the interface](execution.md)
