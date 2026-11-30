# Architecture — the end-to-end process and the five planes

**Date:** 2026-09-27, reviewed 2026-09-30 · **Status:** describes the structure that actually works. The guarantees of [section 6](architecture/execution.md#6-execution-layer-work-package--run--worker) apply to the path that runs through the worker; the command-line measurement paths are outside them.

**Plain-language summary.** The system is a general framework for processing documents and emails with AI. Each flow
reads a document or an email, lets code, JEV and OpenAI each make the decisions they are suited to, and stores the
result, together with its to-dos, in a local database. Three reference flows show how it works: document type
recognition, invoice data extraction and email intent. Documents and emails go into work packages, whose runs a
background worker processes, reserving the cost before every paid call; a local service and a browser interface give
access to all of this. This overview names the package layout and the parts; the parts, listed at its end,
describe the process end to end, the five planes the flows share and the layers built on top of
them.

**What this is:** a general, multilingual document- and email-processing **AI-flow framework**
(Burr + Pydantic + sidecar + JEV) in which the flows are instances and the framework layer (adapter, registry schema,
call-site schema, policy schema, eval, store, contract, input adapters) is shared. The process below shows the three
reference flows (M1 document type recognition, M2 Hungarian invoice with two paths, M3 email intent); a new flow sits on the same
planes. The reference flows are the yardstick for the efficiency and reliability of the framework and of the
JEV–Pydantic AI–Burr combination. Teachable document processing is a complementary goal: a versioned processing recipe
for a known type, general data-point proposals with source checking for an unknown one. The shared source- and
structure-checking capabilities serve both. OpenAI and JEV can both be used, for documents and emails alike; the division of labour between them is
decided per task by measurement ([section 3](architecture/decisions.md#3-where-each-decision-is-made--the-decision-hierarchy-in-practice)).

**Package layout.** The code is in one folder per layer, lowest first:
`jav/core/` (the store, the settings, the registries, the decisions log, the call log, the job queue and
the process core `jav/core/process/`, [section 16](architecture/process-core.md#16-the-process-core)),
`jav/documents/` (reading, OCR and the native readers), `jav/ai/` (JEV, OpenAI Decisions and GPT behind the engine
registry `jav/ai/engine.py` with the provider registry `jav/core/providers.py`, the candidates, the decision rules and
the type packs), `jav/flows/` (the Burr graphs and their registry), `jav/app/` (work packages, runs, results, outputs and
workflows), `jav/runtime/` (the worker), `jav/domains/<domain>/` (a domain's own modules), `jav/service/` (the local
service) and `jav/cli/` (the command line); beside them `jav/evals/` (measurement, with the three stand-alone tools of
[section 13](architecture/inputs-and-safeguards.md#13-measurement-tools-outside-the-command-line)), `jav/devtools/` (the preflight, the guards, the generated documents) and `jav/legacy/` (the port of the
legacy project). A layer may import its own and the layers below it, never the ones above; a domain never imports
another domain; only the command line (and a domain's golden sets) imports the measurement. A domain's addresses of the
local service (`api_*`), its commands (`*_cli`) and its golden sets follow the rules of the service, the command line
and the measurement. `tests/test_dependency_direction.py` reads every module's imports, inside functions too: it fails
on a module outside the layers' folders and on a new import against the direction, and lists the ones that exist
today, each with the step that takes it away (the list can only shrink: 15 → 7, the reading's own
rules and input kinds in the documents layer, the conflict error and the secrets of `.env` in the core, the worker's
state read by the service and the command line, the quote's golden set passed to its measurements; plan structure
7 → 0, the value checks `fact_checks` and the source instances `source_instances` in the documents layer,
the JEV check of the native facts in the AI layer, `jav/ai/native_verification.py`). A lower layer does not
name a higher layer's module as text either (an import by name, a registry entry naming the module that owes it):
what it needs from above is handed over when the higher layer is loaded. The application hands the shared registries
its registrations' call (`jav/core/completion.py`; the log events and decisions, the checks and the flows complete
themselves through it, and reading one in a process without the application is `RegistrationsMissing`), the item kinds
tell the native result whether an item is read as a document (`native_results.set_document_check`) and the package
result hands the role-swap check its counted results (`party_history.set_results`). A domain registers its own flows
(the email's intent, the bank table's statement) and claims the item and source kinds it owns (`item_kinds.claim`,
`claim_source`). A module that
moved keeps a saved flow state readable: the state persister reads its classes at their new place
(`jav/flows/persistence.py` `MOVED_MODULES`; a class that left its module, `MOVED_CLASSES`; a renamed class
under its new name, `RENAMED_CLASSES`, so the states saved with the record's old name `InvoiceHU` load
as `DocumentRecord`). The data model is the AI layer's general one (`jav/ai/models.py`); the Hungarian invoice's own field lists and G-path output model are beside it (`jav/ai/invoice_models.py`), and the page
layout that reading makes is the documents layer's (`jav/documents/layout.py`). The
instructions and output schemas sent to the models are config data in `configs/prompts/`, not code. A domain's
tables are its own (the email tables left the shared store, `jav/domains/email/email_store.py`): a shared module or
another domain reaches them through the domain's registrations, and the same test fails on a module outside a domain
that names one of its tables in its SQL (the measurement and the developer tools excepted). The legacy project's
database is not a runtime dependency.

**Native document path.** Work packages also accept DOCX, XLSX, TXT and CSV. The worker dispatches these to
`jav/flows/flow_native.py`; the readers preserve structured source elements, and `jav/documents/native_results.py` stores immutable
readings and interpretation publications. Model calls use the existing provider adapters, receipts and budget ledger.
The API exposes complete source elements and source-linked facts to the native review views. Corrections retain the
original proposals, approval is bound to the displayed review version, and the shared result datasets include native
facts and reading status. PDF and email items keep their existing flows. A PDF whose recognised type has no fitting
type pack (a scan with the reader's local OCR; a text PDF's scanned pages, which detection names, too, taken over from
detection's Azure recognition of them when there is one) continues
from detection into the native flow when the recipe's
`unknown_documents` setting is
`facts` (the default); its result is then chosen by its native publication (`native_results.native_item`), not
by its suffix. The storage boundaries, failure states and
source-location contract are described in [Native document processing](guides/NATIVE_PROCESSING.md).

The architecture pages are written by hand. The generated parts are the graphs' `docs/flows/<flow>/FLOW.md` (in the repository), and
the JEV call-site catalogue and the state snapshot (local, generated from the store: `python -m jav.cli docs`,
`admin --write`). Rules: `CLAUDE.md` and the [development guide](guides/DEVELOPMENT.md); JEV capabilities:
`docs/JEV_PLAYBOOK.md`; security: `docs/SECURITY.md`; config files: `docs/guides/CONFIGS.md`.

## The parts

Each numbered part keeps the section numbers 1–16 of the single page it was split from, so a reference such as
"section 10" still names one place; section 16, the process core, was divided into 16 and the new 16.2–16.6.

| Part | Sections | What it covers |
|---|---|---|
| [The process from an email to a decision, and the five planes](architecture/process.md) | 1–2 | an email from the mailbox to a decision; the golden loop and teaching a new type; the flow, decision, data, measurement and administration planes |
| [Where each decision is made, and the procedure for a change](architecture/decisions.md) | 3–5 | who decides what (code, JEV, GPT); what follows each kind of change; what a developer needs at hand |
| [Work packages, runs, the local service and the interface](architecture/execution.md) | 6–8 | work packages, runs and the worker; the local service; the user interface |
| [Source-grounded review and the unified document types](architecture/review-and-types.md) | 9–10 | source-grounded review; the unified document types and their packs |
| [Mailboxes, safeguards, measurement tools, file names and source instances](architecture/inputs-and-safeguards.md) | 11–15 | mailbox reading; data checks and limits; measurement tools; content-based file names; source instances |
| [The process core: cases, steps and human tasks](architecture/process-core.md) | 16 | cases, steps and human tasks; the workflows as cases; the list of what waits for a person |
| [Calculation snapshots, the decision trace and the rule files](architecture/rules.md) | 16.2 | calculation snapshots, the decision trace, the rule files and their preview |
| [Capabilities and process packs](architecture/process-packs.md) | 16.3 | the capability registry, process packs, a case's page, sending, the partner register, kept versions |
| [Typed values, products and the insurance quote](architecture/products-and-quotes.md) | 16.4 | typed values; products, condition documents and rules; the insurance application and quote |
| [Editors, settings pages and every kind of work as a process pack](architecture/work-as-packs.md) | 16.5 | the shared save behaviour; settings pages; the earlier kinds of work as process packs; one work list |
| [Chains, settings, defaults and operation](architecture/settings-and-operation.md) | 16.6 | chains of cases, start choices, settings and defaults, several workers, the interface's lists |
| [Where each part of the code is](architecture/code-map.md) | — | a map of the code for developers: modules, graphs, the store's tables |
