# Architecture: Calculation snapshots, the decision trace and the rule files

**Plain-language summary.** Every run records the code and the rules it was computed with, and every machine decision
records which rule decided, with what, and in which version. A result can therefore always be traced to the exact
rules behind it. This page describes these snapshots and the decision trace, the rule files by domain, how a rule is
read when it applies, and how a proposed version of a rule file is tried on the decisions already made before it is
made active.

This page is one part of the [architecture](../ARCHITECTURE.md); the overview lists all of them.

## 16.2 Calculation snapshots, the decision trace and the rule files

**Calculation snapshots.** `jav/core/rulebook.py`: every process takes one snapshot at start-up
(`jav.runtime.preload`): the application's version, the commit and whether the working tree had uncommitted changes,
and the content fingerprint of every file under `configs/` with each JSON config's `meta.version`; every JSON config is
loaded through `cfg.load` at that moment, so the rules the process reads afterwards are the ones it names
(`cfg.reload` takes a new one). Tables: `rule_files` (each distinct content once, by its sha256, with where and when it
was first seen), `calc_snapshots` (the snapshot's id is the fingerprint of its version, commit, dirty flag and files) and
`snapshot_links` (a subject's latest snapshot). Linked in the subject's own transaction: a run when it starts
(`work_runs.start_run`, the service's snapshot), each finished item when the worker records it
(`work_runs.record_item_result`), a case when it starts (`cases.start_in`), a package version when a person approves a
logic pack's own version or releases a package (`package_release`). When some items of a run were processed with
another snapshot than the run started with (a release during the run), `work_runs.rule_changes` says how many and which
files changed with their versions, and the run's view carries it as `rule_changes` (only then, so other views are as
before); the package's Approve and release and the run's own line show it, and nothing stops the approval (the owner's
decision of 2026-10-23). `python -m jav.cli snapshot` reads them: this process's, `--id`, `--run`, `--diff A B`,
`--restore <sha256> --out <file>`. Tests: `tests/test_rulebook_218.py`, `tests/test_calc_snapshot_links_218.py`,
`ui/src/ruleChanges218.test.tsx`.

**Decision trace.** `jav/core/trace.py`: a machine decision point is registered by its owner module
(`trace.register(Point)`: its code, what it decides, what it is not for, the rule files under `configs/` it reads, and
its rule: a pure function whose value for the stored inputs is the stored outcome). A decision writes one row of
`decision_trace` in the transaction that records its result (`trace.record_in`): the point, its subject (kind and id),
the run and the case, the inputs the rule read and their fingerprint, the outcome, the rule files and keys it used with
each file's version and content fingerprint, and the process's calculation snapshot. When the row cannot be written,
the decision is not written either. `trace.replay(row)` runs the rule again on a row's inputs (the basis of the planned
preview of a changed rule, P3d). A person's decision has its own journal (`jav.core.decisions`), whose state the pages
send back against stale edits, so the machine's trace is a table of its own. The modules that register points on import
are listed in `registrations.DECISION_POINT_MODULES`, so the registry is complete in every process. Points so far:
`workflow.budget_gate` (a workflow step's estimate per provider against its approved budget, `workflows.budget_gate`;
traced with the step's wait for a budget, or with its start and the run it started); `detect.doc_type` and
`detect.detail_type` (M1: whether the recognised type waits for a person, and the detailed type's to-dos including the
issuer cross-check, `flow_detect.doc_type_rule` and `detail_type_rule`; the recognition's save, its document row, its
to-dos and both traces, is one write transaction, the store's own writes joining it as savepoints in `store.session`);
`email.intent` and `email.next_flow` (M3: whether the recognised intent waits for a person with its signals' to-dos,
and the email's next step, `flow_email.intent_rule` and `next_flow_rule`; the email's save, its row, its run's result
row, its to-dos and the traces, is one write transaction too); `extract.route` (M2, one row per document and run:
whether the extracted record is accepted or waits for a person, and the to-dos its decision raised;
`policy.decision_inputs` keeps what the decision read in the flow state, `policy.route_rule` replays the decision checks
of the check registry in its order, each through the pure rule it applies to the flow state (`Check.rule`: the picks,
the verification, the GPT confidence, the failed record checks), with the cross-document checks' to-dos and the to-dos
raised before the decision as inputs; the rule files are `policy.json` and the type pack, named by a pattern,
`types/*.json`; the extraction's save, its document row, its record, its to-dos and the trace, is one write transaction,
before four to six); `ocr.escalation` (whether a document's weak local OCR text is asked of the paid engine and which
text goes on, `ocr.escalation_rule`: the escalation keeps what it read beside the text's signals, the attempt's outcome,
blocked or read, as an input; traced by the recognition's and the extraction's save, and by their `needs_ocr` step,
now one write transaction too); `finance.duplicate` and `parties.own_tax_as_supplier` (the cross-document checks: the
same invoice as another document of the store, by family, number and supplier, with its kind; an own party's tax
number as the supplier's; `duplicates.duplicate_rule` and `parties.own_tax_rule`, their inputs the document's key
fields with the other documents of its family and number, and the two tax keys with the own party the supplier's key
names; a cross-document check gives its trace as a `checks.Traced`, which the extraction keeps in its state,
`check_traces`, and records in its save; the store scans of the command line, `duplicates --write` and
`own-tax --write`, record it with each to-do they open, in one write); `parties.detail_direction` (whether the
direction the own parties give an extracted invoice settles its detailed type's uncertainty between an outgoing and an
incoming pack, `parties.direction_rule`, the direction found an input; traced with the to-dos it closes or opens,
inside the extraction's save). The rule keys of a band decision come from `policy.band_keys`. `python -m jav.cli trace` reads it (`--points`, `--point`,
`--subject KIND:ID`, `--run`, `--case`, `--last`; each row with `same`: its rule gives the stored outcome again); the
status page counts it by point. Tests: `tests/test_decision_trace_218.py` (a new point must be listed there with its
test).

**The rules' view.** Settings › Defaults (until v1.60.0 the read-only Settings › Rules) shows, per registered decision point, what it decides and
what it is not for, the rule values it decides with, the version of each rule file it reads and since when that
content is in use here, and how many decisions the trace holds (all, those made with the rule files in use now, the
latest). `jav/app/rules_view.py` builds the `rules` dataset (`jav/app/datasets.py`): the plain texts and which keys
to show come from `configs/rule_help.json` (English source, translated by the interface); each value is read from
the rule file the process loaded (`rules_view.resolve`, a key as the trace names it, `recipes[processing]` naming a
list's item by its id), a code given by the interface's own labels (a document type, a field, an intent) or, for an
email's next step, by its code; a file's version from the process's calculation snapshot and its date from the
file's changelog, the time it came into use from `rule_files.first_seen_at`; the counts from one grouped query of
`decision_trace` (a row counts as made with the rules in use now when each file it names has the content in use now).
It only reads; price lists and output templates keep their own pages. In the interface
(`ui/src/views/settings/RulesPanel.tsx`) each decision is a table row of at most four lines, and its title opens the
whole rule below the table. Tests: `tests/test_rules_view_218.py`, `ui/src/views/settings/rules218.test.tsx`.

**The rule files by domain.** `configs/policy.json` (1.26.0) keeps what every flow shares: the bands
(`bands`, `band_for`), the "none of these" label, the OCR thresholds, the type details and a GPT field's confidence,
read by `jav/ai/policy.py`. A domain's own rules are in its own file, read by its own module: the email flow's routes
and signals in `configs/email.json` (`jav/domains/email/email_rules.py`: `email_next_flow`, `email_sent_route`,
`email_signal_reasons`, `email_signal_route`), the duplicate search and the reconciliation's currency bands and sure AI
threshold in the finance domain's `configs/finance.json` (`duplicates`: `jav/domains/finance/duplicates.py`;
`reconcile`: `jav/domains/finance/reconcile_rules.py` `fx_tolerance`, `fx_bank_tolerance`, `ai_sure_probability`). They
judge with the shared bands; the type roles read their lists where they are. So a domain's rule change does not change
another's fingerprint (a data point's `config_hash` names `policy.json` only), and the shared AI layer imports no
domain. The bands are not in `configs/reconcile.json`, whose fingerprint a reconciliation's statement prints: the
interface then showed an approved statement whose fingerprint differs from the current one as changed since its
approval, so moving them there would have marked every approved statement; the reconciliation's workspace counts
`finance.json` among its inputs. The statement's answer says what changed since the
approval (`reconcile_statement.since_approval`): its content without the rule fingerprint and the engine's version
(`content_fingerprint`; a warning), or only those (a note); the approved fingerprint itself is formed as before
(`tests/test_reconcile_rule_change_227.py`). The decision points name
the files they read (`email.intent`, `email.next_flow`: `policy.json` and `email.json`; `finance.duplicate`:
`finance.json` and `fact_checks.json`). Tests: `tests/test_rule_files_split_224.py`.

**The rules read when they apply.** A decision point's rule file is read through the config loader
whenever its rule applies, never copied when a module is loaded: a module's rule table is a read-through view
(`jav/core/cfg.py` `Section`: `policy.BANDS`, `BAND_FOR`, `DETECT_DETAIL`, `DETECT_ISSUER`, `GPT_FIELD_CONFIDENCE`;
`email_rules.INTENT_ROUTE`, `EMAIL_SIGNAL_ROUTES`; `ocr.ESCALATION`), and a single value or a fingerprint is a
function (`policy.config_hash`, `human_max_conf`, `auto_min_conf_high_stakes`, `review_flag_p`,
`detect_low_confidence`, `intent_human_max_conf`; `email_rules.config_hash`, `m2_types`, `jev_unavailable_route`,
`sent_route`, `signal_review`; `ocr.config_hash`, `quality_limits`). So a reload (`cfg.reload`) reaches every decision
without a restart. The loader rereads no changed file by itself: the service runs from the working folder, and a
half-edited rule must not reach it; where a released or edited version comes from is the rule editing's to decide.
Two reads stay as loaded, by design: the none option's key (part of every S-path request) and the OCR engine's own
settings (they change the text and its cache key); the registries, the call sites and the prompts stay as loaded too
(a change is a new AI request). Tests: `tests/test_rule_reader_227.py` (no module copies a decision point's rule file
at import; a reloaded copy of `configs/` reaches the bands, the email routes and the OCR escalation).

**The rule preview.** `jav/evals/rules_preview.py` tries a rule file's proposed version on the decisions
the trace holds, for free (`python -m jav.cli rules-preview <file> --candidate F | --ref REF`). It takes every decision
point whose files match the rule file (`trace.Point.files`), reads its rows read-only (the active store or `--store`),
and runs each row's rule (`trace.replay`) twice, each time in a process of its own: with the rule files in use now, and
with a copy of `configs/` in which the candidate takes the file's place (the child sets the config loader's folders
before any rule module is loaded, because the modules read their rules when they are loaded). It reports per point the
decisions, how many would change, how many were made with other rules or code than today's (the stored outcome differs
from today's rule, `differs_from_stored`), the to-dos that would open or close by kind (`todo_kinds.code_of` of an
outcome's `reasons`) and a few examples (each differing part of the outcome). A rule that raises is reported per row.
Nothing is written and no AI is asked; a decision the trace does not hold is not counted. `--replay` shows a whole
item's effect: the replay of a sample of a backup (`before_after_replay.running_snapshot`, earlier answers only) twice
on the same fresh copy, with the rules now and with the candidate, each in its own process, and the views that differ
(`before_after.diff`). Only JSON rule files read through the config loader are honoured, which is what the decision
points read. Tests: `tests/test_rules_preview_224.py`.

---

Previous: [The process core: cases, steps and human tasks](process-core.md) · [Overview](../ARCHITECTURE.md) · Next: [Capabilities and process packs](process-packs.md)
