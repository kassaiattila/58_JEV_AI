# Architecture: The process from an email to a decision, and the five planes

**Plain-language summary.** This page follows an email from the mailbox to the stored decision about it, step by step,
with the module that does each step. It describes the golden loop every flow is measured by (a golden set, a cached
run, a report, a general rule, a rerun and a determinism check), the command that measures every golden set at once,
and how a new document type is taught and activated. It then names the five planes every flow shares: the flow graphs
(Burr), the decisions (JEV and GPT), the data (SQLite), the measurement and the administration.

This page is one part of the [architecture](../ARCHITECTURE.md); the overview lists all of them.

## 1. The process from an email to a decision

```
 Settings → Mailboxes: download now, or a schedule (section 11)
        │
        ▼
 worker: jav/domains/email/mailbox_bridge.py fetch (starts the temporary receiver below)
        │
        ▼
 scripts/mail_bridge_call.ps1
        │
        ▼
 scripts/outlook_bridge.ps1 (ported from 10_AIFLOW_V4; the Inbox, its direct subfolders and Sent Items; reads desktop Outlook, read-only; -RepoRoot inbox/.bridge)
        │
        ├─► attachment files: inbox/.bridge/data/inbox/email/<acct>/<eid>/
        │
        │ POST /ingest/email
        ▼
 jav/domains/email/ingest_server.py: temporary receiver on a free port, one-time key (the bridge protocol)
        │
        ▼
 inbox/<mailbox>/<msgid>/message.json (points to the attachment files)
        │
        ▼
 work package with the default processing (a person starts the paid run; the worker runs it)
        │
        ▼
 M3 email_intent graph (jav/domains/email/flow_email.py)
 load_message → classify_attachments → intent → route → tasks → save
                         │                        │              │
                         │                        │              └─► store.emails + email_results + review_queue
                         │                        ▼
                         │            email_rules.email_next_flow (code) ──► m2:<type> · m1:detect · human:* · archive*
                         ▼
 M1 graph for each PDF (jav/flows/flow_detect.py)
 load_pdf [→ ocr_pdf] → detect → save ──► store.documents
                        JEV: doc_type + issuer_hu + language (+ the detailed type)

 folder corpus (PDFs) ──► detect-corpus ──► M1 graph per document ──► store.documents (type × year report)

 store.documents (a type with a type pack; the detailed type) ──► M2 invoice graph (jav/flows/flow.py; the type pack
 configs/types/<type>.json supplies the fields, questions, prompt and validators), two paths in one graph:
     load_pdf [→ ocr_pdf], then
     S: find_candidates (code) → jev_select (JEV Choice, 3 batched requests) → normalize_picks
     G: extract_llm (gpt, Pydantic AI) → jev_verify (code evidence + JEV Noul fan-out) → normalize_llm
        without JEV: extract_llm → code_verify (code evidence only, the word layer too; a value printed nowhere → source:not_found)
        (extract_llm also keeps the token probabilities of the answer's values: llm_token_p)
        (extract_llm's instructions: the pack's prompt, its prompt_note, then the shared block of configs/gpt_extract.json)
        → normalize_llm; when JEV is unavailable, jev_verify keeps the code evidence and the required-field check
     both → validate (code) → decide_route (policy) → ground (code) → save → done | needs_review
```

Each PDF attachment is also an item of the email's work package and gets the full document processing
(M1 + M2, [section 10](review-and-types.md#10-unified-document-types)). The email input can still be driven by hand: an old bridge started without `-RepoRoot` posts to
`python -m jav.cli email-ingest-server` and keeps its attachments under the legacy project's `data/inbox/email/<acct>/<eid>/`;
the receiver resolves both attachment roots (`jav/domains/email/ingest_server.py` `host_path`), and `email-inbox inbox/` then runs M3.

The **golden loop** is the same for every flow: golden set (referenced from the legacy project; the PII stays there) → run
with the cache ($0 thanks to the request hash) → report (`runs/*.jsonl` + Markdown) → discrepancy analysis from the raw
run → general rule (config change with a version bump) → rerun → determinism measurement without the cache. From live
data: a manual labelling list (`*_manual_sample.md`) → our own golden set (`golden_labels`). Situations the legacy sets do
not cover (credit notes, receipts without an invoice number; the outgoing invoice) have invented cases in
`configs/golden_synthetic.json` (`golden --synthetic`), run and reported apart, so the legacy results stay comparable.
A local case list outside git (`golden --cases <file>`, `evals.load_case_file`) measures a path on real documents
against reference values, such as the other path's results; its run file is `<type>_local_<arm>` and its score is an
agreement, not an accuracy.
Every golden set is in one registry (`jav/evals/goldens.py`) and one command measures them
(`python -m jav.cli measure [<golden set> ...]`, `--list` names them): the data points of each type pack with golden
cases on each of its paths (legacy and synthetic cases apart), the type recognition, the email intent, and the logic
packs' golden sets (the reconciliation's pairs and incoming money kinds; the quote's lines, matches and
reply letters are the IT quote process pack's).
A golden label the owner disputed (`configs/golden_disputes.json`: the set, the case, the label it keeps, why, when
decided) is not changed; in a set measured one judgement per case (types, intents, quote intents) the round shows the
case apart and counts it neither right nor wrong (the state snapshot says so beside the score), says a dispute that
no longer holds (its case no longer in the set, or labelled otherwise now: that case counts again), and refuses a
list that does not fit before anything is measured, `detect-golden` too (`tests/test_golden_disputes_313.py`).
A logic pack's golden sets are described in its domain's measurement module (`jav/domains/finance/goldens.py`,
`jav/domains/quotes/goldens.py`), which the domain module names (`GOLDENS`) and the registry imports by name
(`goldens.logic_pack_goldens`), in the packs' registration order; formerly the pack named them in its registration
(`LogicPack.goldens`), so its own module imported the measurement layer. A business module of a domain imports no
measurement code (`tests/test_golden_owners_204.py`).
Each set is measured by its own command's function with the same arguments, so the raw run files stay as they were;
without a budget only earlier answers count, and a paid round names one set. A round writes its sets' reports into
`runs/<stamp>_measure.log` and a receipt with the commit and one line per set into `runs/<stamp>_measure.jsonl`.
The coming quote request logic pack's golden set is invented (`configs/golden_quotes.json`, read and laid out
as mailbox folders by `jav/domains/quotes/invented_golden.py`); it joined the shared command with the quote package, and since
The IT quote process pack owns it.
The packs converted from legacy types count with their flat expected records (the ticket's 11 cases, the general
terms' 10), and `facts:<family>` measures the general facts (the native path's source-bound facts, no type pack) on a
type pack's legacy golden documents with the pack withheld (`configs/golden_facts.json`, `jav/evals/evals_facts.py`): the
pack's scored fields are looked for among the facts by value, a repeated file is one document, and the documents are
split into a development and an evaluation half fixed before any measurement; the documents take the native graph's
reading and interpretation, are not published and open no to-do.
Teaching a type starts from such a family: `python -m jav.cli type-propose <family>`
(`jav/evals/type_teaching.py`) reads the development half's measured facts (read only, no AI call) and proposes the names
that recur in at least three of its documents as fields, with their counts and a kind (a date when every value is
exactly one date); code joins only one name's spellings and a bilingual label's first part, never synonyms, and no
value is printed or kept (`--shapes`: the written forms of the development half's labels, letters and digits masked).
A person writes the draft (`configs/type_drafts/<key>.json`); `type-candidate <key>` makes its candidate pack the way
the legacy converter made the converted packs (pack, prompt, schema, a verification site that inherits `verify`),
never picked by detection, and lists the shared registries' entries still missing; `measure taught:<key>:evaluation` measures
the candidate on the family's evaluation half, on the G path (`taught:<key>:development`: on its own development half,
an in-sample check before the evaluation; a draft is corrected from that half only).
Detection picks a pack only by a person's command: `type-activate <key> [--replace <pack>]` and
`type-withdraw <key> [--restore]` turn the pack's own detection switch (`auto_detect`) as a new version with a
changelog line, and the files stay for the earlier results. A taught pack is turned on only with the latest shared
measurement of its evaluation half on a clean working tree, every case answered, on the files it has now (the legacy
activation gate); the result is shown and no threshold decides. `--replace` turns the family's pack it takes over off
in the same step, and `--restore` turns that one back on. A pack without detection anchors is turned on only as its
family's one pack, because next to another the anchor score would pick it without a question. The capability
catalog reads whether a type is active from the same switch.

## 2. The five planes

| Plane | What | Where | Control |
|---|---|---|---|
| **Flow** (Burr) | five graphs: the three reference flows, native reading (non-PDF inputs) and the bank table flow; `@action.pydantic` typed state, `run_id` = app_id, local tracker | `jav/flows/flow.py`, `flow_detect.py`, `flow_email.py`, `flow_native.py`, `flow_statement_table.py`; a `CONTRACT` at the end of each | `python -m jav.cli flows` lint + FLOW.md; tracker UI `burr` |
| **Decision** (JEV + GPT) | the families of JEV call sites: detect and detect_detail, email_intent, select (Hungarian, foreign, outgoing invoice, utility, general terms and conditions), verify (per type) — one file each under `configs/callsites/`; two generative steps: the G path's extractor (extract_llm) and the email task proposals (`configs/email_tasks.json`); the adapter (`jav/ai/jev.py`) puts the concrete model version into the cache key, calls with a RetryPolicy and passes SDK errors on as `JevUnavailableError` | question sets `configs/callsites/*.json`, registries `configs/doc_types.json`, `intents.json`; code: `jav/ai/detect.py`, `intent.py`, `jev_select.py`, `jev_verify.py`, `extract_llm.py` | `configs` (version, hash), the call-site catalogue (local, generated by `python -m jav.cli docs`), bands and routes in `configs/policy.json` (`bands` / `band_for`, `jav/ai/policy.py`) |
| **Data** (SQLite) | documents · datapoints · emails · review_queue · ledger · golden_labels; also the tables for work packages, runs, the job queue, to-do reasons, the call log, email results, mailboxes and watched folders (every module registers its own tables with `store.register_schema`; the whole set: the `CREATE TABLE` statements under `jav/`); the process state lives in a separate store (`store/burr_state.sqlite`) | `store/jav.sqlite`, `jav/core/store.py` (additive migration; a module adds the columns an older store lacks with `add_columns`, never by hand; `read_only`, a read-only look that runs neither the schema nor the migrations and creates no store, used by the state snapshot and, the generated call-site pages; a connection a migration opens while the store is set up does not set it up again) | `store` statistics (row counts of the core tables; a module adds its own lines in their place, `register_summary`, the email domain its emails and their intents); the ledger records every AI call with its `config_hash` and, on failure, an `error` |
| **Measurement** (eval) | flow-independent list of judgements from the raw runs: accuracy and band per question, calibration (ECE), top-prob vs. conf, policy re-evaluation without calls, determinism; the measurements without JEV (`*_gpt`, `*_G_nojev`) are flows of their own with the GPT call sites, a GPT field's confidence calibrated against its score, and the silent errors (wrong, no to-do in the recorded run) per flow | `jav/evals/eval_report.py` (input `runs/*.jsonl`), the flow-specific runners `jav/evals*.py`; the golden sets' registry `jav/evals/goldens.py`, with the domains' measurement modules (`jav/domains/finance/goldens.py`, `jav/domains/quotes/goldens.py`) | `eval-report` → `runs/<time>_eval_report.md`; `measure` for every golden set; golden / determinism commands per flow |
| **Administration** | config versions and hashes, models and prices, lint, golden results, review queue; session rules and hooks | `jav/core/cfg.py`, `configs/models.json`, `jav/devtools/admin.py`, `CLAUDE.md`, `.claude/settings.json`, `scripts/hooks/` | `admin` on one screen; hooks at session start, before compacting and at stop (a non-blocking reminder), plus a review agent; see the [development guide](../guides/DEVELOPMENT.md) |

---

[Overview](../ARCHITECTURE.md) · Next: [Where each decision is made, and the procedure for a change](decisions.md)
