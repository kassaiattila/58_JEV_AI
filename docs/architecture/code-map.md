# Architecture: where each part of the code is

**Plain-language summary.** This page is a map of the code for developers: where the work packages, runs and the
worker live, which Burr graphs exist, how the two paths of data extraction work, how every JEV call goes through
one function, where the OCR, the registries and the store's tables are, and where the measurements and the email
input are. Each entry names the module, so a change can start at the right file. The other parts of the
[architecture](../ARCHITECTURE.md) describe the same system by topic.

- **Work package → run → worker → UI**: work packages, recipes (`configs/recipes.json`), readiness, runs and approval live in `jav/app/work.py` (packages and items), `jav/app/work_recipes.py`, `jav/app/work_readiness.py` and `jav/app/work_runs.py`; the items of a run go into the durable job queue (`jav/core/queue.py`); the worker (`jav/runtime/worker.py`, single-instance lock: `jav/core/lock.py`) runs the graphs below with Burr state persistence (`persistence.py`); every paid call reserves from the run's budget and goes into the call log (`jav/core/calls.py`). The UI (`ui/`, React) and the CLI call the same operations through the local service (`jav/service/api.py`, its endpoints by theme in `jav/service/api_*.py`; shared views: `jav/app/work_views.py`); the service never runs anything itself, it only enqueues and reads.
- **Burr graphs** (`@action.pydantic`, local tracker, `run_id` = app_id):
  - `jav/flows/flow.py` (M2, S and G paths, type-agnostic; the type pack is `configs/types/<type>.json` + `jav/ai/typepack.py`, inheritance via `extends`);
  - `jav/flows/flow_detect.py` (M1);
  - `jav/domains/email/flow_email.py` (M3, calls M1 on the attachments);
  - `jav/flows/flow_native.py` (native reading of non-PDF inputs: interpretation, publication, review; resumable);
  - `jav/domains/finance/flow_statement_table.py` (an account's statement from a bank's tabular export, code only).
- **S path (S arm):** code finds candidates (`candidates.py`), a JEV Choice picks one, with a presence Noul per field (`jev_select.py`). **G path (G arm):** GPT extraction (`extract_llm.py`) + JEV Noul verification (`jev_verify.py`). A run takes one path (`arm` = S or G, chosen by the recipe or the eval); an agreement gate comparing the two paths is not built — the planned second opinion (the G path only on documents the S path left with to-dos) is the first combination. The safety net is `validators.py`.
- **Every JEV call** goes through `ask()` in `jav/ai/jev.py`: request-hash cache keyed by the concrete model version, RetryPolicy, ledger, cost. An SDK error raises `JevUnavailableError`. Flows never call the SDK directly.
- **OCR:** the `ocr_pdf` step (`jav/documents/ocr.py`, `configs/ocr.json`): native tesseract, Azure escalation on a weak result (`ocr_with_escalation`; an escalation that cannot run raises an `ocr:escalation_blocked:*` to-do, except when the recipe switch is off). `ocr_pages` recognises some pages of a PDF locally, never with the paid engine, by their own page numbers (the scanned pages behind a text document; the renderer takes a page list): a page the document does not have is a named error, the pages past the configured page cap and those over the pixel limit are listed and logged, and only a whole result gets the page list's cache entry. Evals use `jav/documents/pdf.py: read_document()`, without escalation.
- **Registries:** `doc_types.py` (15 types + unknown, among them the quote request and the insurance application), `intents.py` (the 11 legacy intents and the quote request); per element `what / not_for / examples / parent`. Routing in code: `policy.py` (`decide`), the email domain's `email_rules.py` (`email_next_flow`). Detailed type inventory: `configs/capability_catalog.json` (29 schemas, 12 active intents).
- **Store:** `store/jav.sqlite`. The main tables by owning module (not every table: each module registers its own with `store.register_schema`; search `CREATE TABLE` under `jav/` for the whole set):
  - `core/store.py`: documents · datapoints · review_queue · review_reasons · ledger · golden_labels · artifacts · meta; `domains/email/email_store.py`: emails · email_results · email_task_decisions;
  - `core/rulebook.py`: rule_files · calc_snapshots · snapshot_links (the calculation snapshot);
  - `core/trace.py`: decision_trace (the machine's decisions: point, subject, inputs, outcome, rule files and keys);
  - `work.py`: workpackages · workpackage_items · workpackage_events · recipe_assignments · runs · run_items · file_fingerprints;
  - `core/queue.py`: jobs · queue_control; `core/calls.py`: invocations · budgets;
  - `app_settings.py`: app_users · watched_folders · watched_packages · watched_seen · app_options (output folder, AI engine); `mailbox.py`: mailbox_schedules · mailbox_pulls;
  - `corrections.py`: run_item_corrections; `reconcile_ai.py`: reconcile_ai_proposals; `pairing_proposal.py`: pairing_proposals; `duplicates.py`: duplicate_decisions; `statement_months.py`: statement_choices; `package_scope.py`: workpackage_scopes (every package's scope, a logic pack's too); `reconcile_store.py`: reconcile_decisions · reconcile_allocations · reconcile_line_marks; `reconcile_package.py`: reconcile_source_acceptances · reconcile_exclusions; `package_release.py`: package_versions · package_version_files (a logic pack's own versions too, the reconciliation's approved statements); `fx.py`: fx_rates · fx_fetches; `source_layer.py`: source_layers; `legacy_import.py`: legacy_results; `parties.py`: own_parties · own_party_identities; `domains/finance/own_parties.py`: own_accounts; `workflow_records.py` (tables formerly in `workflows.py`): workflows · workflow_steps · workflow_events.

  Burr state: `store/burr_state.sqlite` (thinned out by `burr-prune`). Backups: `store/backups/` (daily, `configs/service.json` `backup`). The golden sets stay in the legacy project and are only referenced.
- **Evals:** `evals*.py`, shared report `eval_report.py`; raw runs in `runs/*.jsonl`. Three stand-alone measurement tools in `jav/evals/` (`jev_estimate.py`, `extract_cases.py`, `document_injection_probe.py`; earlier `jav/experiments/`); the September experiments and learning branches were removed (commit `ed3de8c5`; read them with `git show`).
- **Email input** (both paths write `inbox/<mailbox>/<msgid>/message.json`):
  - from the UI or a schedule: `jav/domains/email/mailbox.py` → `scripts/mail_bridge_call.ps1` → `scripts/outlook_bridge.ps1` (ported from the legacy project; the Inbox, its direct subfolders and Sent Items) → a temporary receiver with a one-time token (`jav/domains/email/ingest_server.py`) → a new work package with the email intent recipe (no paid run starts by itself);
  - standalone: `scripts/outlook_bridge.ps1` → `python -m jav.cli email-ingest-server` (`jav/domains/email/ingest_server.py`).

---

[Overview](../ARCHITECTURE.md)
