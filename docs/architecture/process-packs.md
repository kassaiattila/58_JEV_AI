# Architecture: Capabilities and process packs

**Plain-language summary.** A process is built only from general capabilities, described as data in a process pack. A
pack is a versioned file that names the capabilities of its steps, the resources and values its cases use, and the
partners they deal with. This page describes the capability registry and the process packs, how a case is started and
shown, the sending and the waiting for a reply, the partner register, a process's own values and rule values, and why
a case keeps the versions it started with.

This page is one part of the [architecture](../ARCHITECTURE.md); the overview lists all of them.

## 16.3 Capabilities and process packs

**The capability registry.** The owner's rule of 2026-10-24: every process is built only from
general capabilities, described as data in a process pack (planned for the next slices). A capability
(`jav/app/capabilities.py` `Capability`) is one registered building block: its general name and version, the module
that owns it, its kind (`machine`, `human`, `wait`), a one-line summary, the pydantic model of what a process sets for
it (it forbids other fields), the paid services it may call, the rule files it reads and its effect (`pure`, `store`,
`external`; an external effect only through the handover record). One that can run gets its own step kind in the
process core, `cap.<name>.v<version>`, which checks the step's parameters before the capability runs, so a case that
started on one version keeps running on it; a capability only described has no step kind yet. A paid step outside a
work run spends from its own budget scope per case, step and round (`step_budget`, `case:<case>:<step>:<round>`), as
business work through the call log, not as a measurement. Before the process core calls a step kind unknown
(`kinds.unknown`), it makes the application's registrations (`jav.core.completion`), since the capabilities register
there. Today's process-specific parts are a frozen list that may only shrink (`tests/test_process_strictness_231.py`).
The first six are the quote's back half (`jav/domains/quotes/capabilities.py`): `record_assembly`,
`catalogue_match`, `line_pricing`, `line_draft`, `priced_document`, `letter_draft`; their fixed values became parameters
with today's values as the defaults (the request's type and list field, `price_lists.chosen`, the output, the
letter frame). Five of them run as the IT quote's steps since A5; `line_pricing` is described only (no runner), and a
pack cannot use it. `priced_document` is the shared layer's (`jav/app/approved_document.py`:
it prints the approved version of the step it names with the builder its output's domain registers), so the quotes
domain holds five, four of which run. A capability that can run says what its state belongs to
(`Capability.state`): `step` (its proposal, draft, approval, task and budget are the step's, so it may stand twice in a
case; the rule) or `case` (one for the whole case, as the reconciliation's pairing and the email routing; a pack uses
such a capability once). It names the form of its result (`Capability.output`, a `Result` model, with `output_version`); a step reference says which fields of the other step's result it reads and which versions of its form it takes (`step_ref(reads=, versions=)`), which the pack check compares with the other capability's form; the step kind checks a step's result against its form before it is kept, and `read_result` checks the result a step reads before it uses it (`ResultMismatch` stops the step before any effect); `DatasetRef` is the form a large list is handed on in, without its rows. Tests: `tests/test_capabilities_231.py`, `tests/test_step_state_231.py`, `tests/test_result_contract_231.py`.

**Process packs.** A process pack (`configs/processes/<id>.json`, read and checked by
`jav/app/process_packs.py`) is one kind of business process described as data: its scope parts (231 adds `record`, the
package item a case starts from), its intake (an email intent that offers to start a case, or a person), its resources
(plain values for now), its steps (each a capability `name@version` with its parameters; a paid step starts with a
person), its tabs built from `configs/screen_elements.json`, its outputs and golden sets. The check refuses an unknown
capability, parameters that do not fit, a paid step without a person's start, an unknown element, scope part or
output, a dangling reference and any string naming a Python module. It also refuses a step whose
capability cannot run (it is only described, as the line pricing), a step parameter declared as naming another step
(`capabilities.step_ref`: the send step's, the printed document's, the line composition's and the letter's `from_step`) that names no step or one the step
does not wait for, directly or through another, an element the catalogue lists as planned, and an element that would
show nothing: no data registered for its type and its step's capability, or for its type alone (`case_views.gives`).
After a reassessment: a step reference names the kind of step it reads
(`step_ref(of=)`: the line composition a match, the letter a composition); the check refuses a reference to a step of
another kind, and one left out where the pack has several such steps (it would have read the first while its
approval's basis named the one it waits for) or where the step does not wait for the only one
(`tests/test_step_source_231.py`). A reference may name the form it expects (`step_ref(expects=)`,
the printed document's: a version number); the check refuses a field the giver does not give, gives as another type (a
text where a number is expected, a bare number where money is) or may leave empty where the reader needs a value (a
subclass fits), and `read_result` checks the result against that form before any effect (`expected_result`;
`tests/test_step_types_231.py`). `process_runtime.start_case` reads the pack first, so a refused pack starts no case; a case page that still meets an
element it has no component for names it (`tests/test_pack_gate_231.py`, `ui/src/elements/elementCatalogue231.test.tsx`
compares the interface's components with the catalogue). `definition(pack)` is the process core's
definition of the pack's version (`pack_<id>`), each step's kind its capability's step kind, the pack's own settings
as `_`-prefixed parameters the capability does not see. The first pack is the IT quote (`it_quote.json`); its cases
start in A5. Tests: `tests/test_process_packs_231.py`.

**Starting a case by hand, and a process's example material.** The processes list
(`GET /processes`) says for each pack whether a person may start a case by hand (an intake `manual`), what it is for
(the pack's `summary`, shown on the case list's New case page), what a case of it cannot start without now
(`process_settings.missing_at_start`: each resource of `needs_at_start` with no active version, without trying a start)
and whether it has example material. A pack's `examples` names that material as data: the sets of versioned things it
installs, each of a kind a module registers (`jav/app/examples.py` `register`; `jav/app/product_sets.py` registers
`product_set`, the invented product set), and a file of invented documents in packets (`configs/examples_<name>.json`:
each document's printed pages, made from a golden set by `python -m jav.cli examples --write`; a test keeps them equal to
what the measurement prints). Installing makes the examples' machine (`machine:examples`) each thing's maker and the
person its approver, so a product's four eyes hold; a thing the machine made reads as an example in the registry
(`example`). Removing takes the set out in one transaction, and is refused while any case keeps one of its things (the
core's `cases.holding_in`) or a rule proposal run names one, and for a thing a person made. A packet's documents are
written beside the store (`<store folder>/examples/<pack>/<packet>/`) and a case starts on those files. The product and
tariff parameters offer the registry's active things as choices, so a process's own value is picked, not typed.
 Two more kinds of sets: the invented price list of the quotes' golden set (`jav/domains/quotes/price_list_examples.py`,
`price_list`) and the invented own parties with their accounts (`jav/domains/finance/party_examples.py`, `own_party`; a
party goes only while no case and no record names it). A packet's document is either printed pages, written as a PDF,
or a text written as it is (the invented party's camt.053 statements), and a pack may add a sentence on how its material
is tried (`examples.note`: the reconciliation pairs what the documents and the bank statements processes read). An invented
mailbox (`configs/example_mailboxes.json`, `jav/domains/email/mailbox_examples.py`) is read by the runner its module
registers with the mailbox bridge (`mailbox_bridge.register_invented`) instead of the Outlook script: it sends each
message to the temporary email receiver as the Outlook bridge does, so the package is made as for a real download.
`scripts/dev.ps1 start` also starts the invented registers (`invented-services`, 127.0.0.1:8941) the insurance case's
lookups ask.

**A condition document read from its PDF.** `jav/app/condition_import.py` reads an insurer's
condition document into the product registry's form by code alone (nothing goes to a model): its pages as a rule
proposal reads them (`jav/documents/page_text.py`: the text layer, else local text recognition; a page set in two
columns is read column by column, its left column's lines then its right one's, decided from where the text's pieces
stand: none across the middle but a few, the right ones starting at one place), the clause headings at the start of a
line (`3.1. Title`, `3.1.`; a table of contents' dot-leader lines are none), of which the longest run whose numbers rise
in the order printed counts (a stray number, a numbered item or a table of contents falls out), and the day it is in
force, the first date after "hatályos" on its first page. `python -m jav.cli condition-import <pdf> --id --kind --title
[--install]`: the machine (`machine:condition import`) adds it as a draft; a person makes it active.
A real product's source (`jav/app/product_sources.py`, `configs/product_source_<name>.json`: its documents by file
name and fingerprint, its frame and its tariff): `python -m jav.cli product-source <name> --folder <dir>
--install` reads the files and the machine (`machine:product assembly`) adds the documents and the product's frame as
drafts; once a person decided on the rules proposed from those documents, `--assemble` drafts the product's next
version naming the latest version of each document, every rule a person accepted or corrected (a rejected one never)
and the tariff (no new decision: nothing new). A person makes the documents, the rules and the product active, the
product by another person than its maker.

**A process pack's cases.** `jav/app/process_runtime.py` `start_case(pack_id, scope, name,
actor)` makes the case's container (a general work package of kind `case`, so every table keyed by a package keeps
working) and, in one write transaction, its scope and the process core's case of the pack's version under the same id.
The core moves the case on through the capabilities' step kinds. A step the pack marks `start: person` waits for a
`step_start` human task; the decided task starts it, and the step then runs for that person (the machine acting for
them, `identity.acting_for`, as an automatic workflow step does). The quote's capabilities run on the container
(`jav/domains/quotes/capabilities.py` `run`): the request read with the pack's record type, the proposal job queued and
waited for with a retry timer, the draft started from the proposal and waited for until a person approves it (since
The composition step's own approval task, `own_approval:<case>:<step>`), the priced document from the approved version the pack names (`from_step`), the letter
job queued and waited for. The IT quote's cases give the results the quote package's path recorded before cases
(`tests/test_quote_case_231.py`, `tests/fixtures/quote_path_231.json`).

**A case's page as data.** `jav/app/case_views.py` `view(case_id)` is a case's page: the case,
its steps (state, phase, whether it waits for a person's start) and its pack's tabs, each element with its data. An
element's data is registered once for the pair (element type, capability), or for the type alone (`ElementData`), so
the element a step shows comes from the step's capability: the quote's capabilities register the quote view the quote
package's page had for their elements, and any pack whose step uses them gets it. `start_step` decides a step's start
task; the worker moves the case on. The service: `POST /api/cases` (pack, record, name), `GET /api/cases/{id}`, `POST
/api/cases/{id}/steps/{step}/start` (`jav/service/api_cases.py`); the quote's endpoints accept a case's container.
Tests: `tests/test_case_service_231.py`.

**A case's page in the interface.** `#/cases/<id>/<tab>` (`ui/src/views/CasePage.tsx`) shows a
case with the work package page's header and numbered tabs; the tabs are the pack's, each element rendered by its type
from `ui/src/elements/registry.tsx`, which may also give the tab's status line and the page's summary. The quote's
elements (`ui/src/domains/quotes/QuoteElements.tsx`) render the quote's parts from the quote view their data
carries, with the quote's status lines; asking for the proposal or the letter starts the case's step. The
email's "Start a quote from this email" starts an IT quote case ("Start a case from this email", the general intake), and the quotes made from a request list its cases too.
The interface's translation check reads the packs' title, tab labels and step titles. Tests: `ui/src/views/case231.test.tsx`.

**Older pack versions and the accepted letter.** A case keeps the version of its pack it
started on, its screens and outputs too: `process_runtime.pack_for(case_id)` reads the pack's file as it was from the
calculation snapshot the case was linked to when it started, so a case of 1.0.0 shows its own tabs after 1.1.0. The
`letter_draft` step is done once a person accepted the letter, not when the paragraph is written. Tests:
`tests/test_case_versions_231.py`, `tests/test_quote_case_231.py`.

**Sending.** The general `send@1` capability (`jav/app/sending.py`) sends what a step made by
the mode its pack names (the owner's decision of 2026-10-24: each process chooses): `output_folder` (a file under
`<output folder>/<pack>/<case name>_<case id>/`, never overwriting another file), `outlook_draft` and `outlook_send`
(their sender comes with the Outlook bridge, A8; until then such a step fails as not available). A message builder
(`MessageBuilder`, registered by its capability's domain: the quote's accepted letter with its Word document,
`quote_letter`) makes the message from the result of the step the pack names (`from_step`). The message is recorded
with the case first (the process core's handover record, the file's bytes with it) and handed over once under its id
(`<case>:<step>:<attempt>`). A refused handover fails the step, and a person's retry sends it again as a new attempt; a
handover whose outcome is unknown opens a `handover_settle` task the step waits for, and the person's answer
(`settle`) settles it as arrived or not. The real send reaches only the recipients on the allowlist of
`configs/send.json`, which is empty; only an owner's decision adds one. Tests: `tests/test_send_231.py`.

**Waiting for a reply and a person's actions.** The general `wait_reply@1` capability
(`jav/app/replies.py`) waits for the other side's answer: the `reply` event (`replied` or `not_needed`), sent today by
a person and later by the email intake. The step arms its `remind` timer for the days its pack sets (the
owner's decision of 2026-10-24: 5 for the IT quote); when it fires, a `follow_up` task opens once, without a deadline,
and the step waits for it: the person records the reply, or that they reminded the other side (`keep_waiting`), after
which the step waits on with no further reminder. A capability may offer a person's actions on its step
(`capabilities.Action`: a name, an English label, whether the step waits for it now, and what it does): the send step's
"it arrived" / "it did not arrive", the reply step's "a reply arrived", "no reply is needed" and "I reminded them".
A case's page lists each running step's available actions, and `POST /api/cases/{case_id}/steps/{step_id}/actions/{name}`
(`case_views.act`) takes one. The "Waiting for me" list opens a case's page for a task of a process pack's case (a
step's start, an uncertain handover, a follow-up), named by its step. Tests: `tests/test_replies_231.py`.

**The IT quote's send and follow-up, and the case lists.** The IT quote's pack 1.1.0 adds the
send step (`send@1`, a person starts it, the accepted letter with the approved version's Word document into the output
folder, the mode a resource of the pack) and the follow-up (`wait_reply@1`, 5 days), and three tabs: Sent
(`handover_view`: the mode, the output folder, each attempt), Follow-up (`reply_wait`: since when, when the follow-up
opens, the reply) and History (`timeline`: the case's events without the core's own bookkeeping; `cost`: what each
step spent, from its own rounds' budget scopes or the ones its capability names, `Capability.spent`, as the quote's
proposal and letter jobs keep theirs). A case of 1.0.0 keeps its three tabs. The case's next step comes from the
first step that is not done, through the elements that show it. A failed step offers its retry (`retry`) among its
actions. Two datasets (`jav/app/case_lists.py`): `cases` (every open case, the closed ones on request: its process,
the step it is at and what that step waits for) and `handovers` (the open cases whose step's last handover failed or
has an unknown outcome). The interface: "Cases" in the header (`#/cases`, `ui/src/views/CaseList.tsx`, the
handovers to check above the cases while there are some), and the general elements (`ui/src/elements/CaseElements.tsx`,
their status lines in `caseStatus.ts`). Tests: `tests/test_case_send_231.py`, `tests/test_quote_case_231.py`,
`ui/src/views/case231e.test.tsx`.

**The send's Outlook ways.** The email domain registers the senders of the `outlook_draft` and
`outlook_send` modes (`jav/domains/email/outlook_drafts.py`): the recorded email file is unpacked into a temporary
folder (its attachments by name only) and handed to `scripts/outlook_draft.ps1`, which puts it into the desktop
Outlook already running as a draft in the Drafts folder, or with `-Send` sends it (the sender asks for that only on the
real send's mode and checks the allowlist again). Outlook not running: nothing is written, exit code 3, the handover is
refused. A script that stopped midway or did not answer in 90 s leaves the outcome unknown, and a person checks the
Drafts folder. The mailbox download (`outlook_bridge.ps1`, `mail_bridge_call.ps1`) stays read-only, which a test checks
in their text. Tests: `tests/test_outlook_draft_231.py`.

**Golden sets and the package list without the quote package.** A golden set may be a process
pack's: layer `process_pack`, owned by a pack that names it among its golden sets (`jav/evals/goldens.py`
`logic_pack_goldens`, after the logic packs'); the quote's three (`quote:lines`, `quote:matches`, `quote:letters`) are
the IT quote pack's, under their keys of before. A container kind gives the package list's cache mark too
(`LogicPack.list_mark`, `logic_packs.containers`): a case's row reads the process core's cases, steps and tasks
(`cases.marks`) and the marks of its page's element data (`case_views.ElementData.mark`, `case_views.marks`; the
quote's are its price lists', proposal's, draft's and letter's). Tests: `tests/test_golden_owners_204.py`,
`tests/test_case_send_231.py`.

**The quote package retired.** The quote package's logic pack, its page and its creation are
gone: a quote is a case of the IT quote's process pack. The quote's own addresses (`jav/domains/quotes/api_quote_package.py`,
which a case's page uses) are the quotes domain's (`SERVICE`), and accept a case's container only; the draft's, the
proposal's and the letter's operations work on it as before. The wizard's group Quotes and its kind of work `quote`
stay (`quote_package.STEP`; its form starts a case, and its package is a case's container) until the wizard lists the
process packs themselves. The quote's
status lines read the quote view (`ui/src/domains/quotes/quoteStatus.ts`). The recorded path runs on a case's
container now, with the same record (`tests/test_quote_path_231.py`). The frozen list of process-specific parts lost
the logic pack `quote` and its interface entry (`tests/test_process_strictness_231.py`).

**A pack's parameters reach the code.** The draft step's catalogue and the letter step's frame
were declared in the IT quote's pack but not passed on (the defaults happened to be the same): `quote_draft.start`
takes `catalogue` (a draft from the request is priced from the list it names) and `quote_letter.request` takes
`frame`, kept with the letter (`quote_letters.frame`, an additive column) and used for its body, subject and file
name; an unknown frame is refused. Tests: `tests/test_quote_draft_192.py`, `tests/test_quote_letter_196.py`.

**The partner register.** The shared register of the outside parties the processes deal with
(`jav/app/partners.py`; tables `partners`, `partner_versions`): each partner with the roles it plays
(`configs/partners.json`: customer, supplier, insured, broker), every change a version through the shared versioning
(`jav/core/versions.py`: a save inserts a draft and makes it active, the one before is superseded; retired rather than
deleted, restored with the version it was retired with). The same tax number (its party key) or, without one, the same
name (its significant words, the own parties' rule) as another active partner is a `PartnerConflict` naming it; a save
from a page that shows an older version is one too. The register starts empty (the owner's decision of 2026-10-24);
a domain proposes partners through a registered suggestion source (`SuggestionSource`): the finance domain gives an
incoming invoice's supplier and an outgoing invoice's buyer, never an own party (`party_views.partner_suggestions`),
and the register leaves out the parties already recorded. The service: `GET/POST /api/partners`, `GET
/api/partners/suggestions`, `GET/PUT /api/partners/{id}`, `POST /api/partners/{id}/retire|restore`
(`jav/service/api_partners.py`; a conflict is 409 with the other partner's id). Tests: `tests/test_partners_231.py`.

**A case's partners and the register's page.** A process pack names the partners its cases are
about (`ProcessPack.partners`, `PartnerLink`: a role, the step whose result holds the record's fields, and which fields
give the partner's name, tax number, email, phone or address; the pack check refuses an unknown role, a missing step
or a link without a name). The IT quote's pack 1.2.0: the request's customer in the customer role, from the request
step, whose result now carries the record's own fields. The shared element `partner_link` (`case_views._partner_link`)
shows each link: the linked partner, or the values the record gives with the active partner they seem to be
(`partners.match`); a person links one (`case_views.link_partner`, `POST /api/cases/{case_id}/partners`), which the
case's scope names in the general part `partners` (`scopes.PARTNERS`, {role: partner id}). The interface: Settings ›
Partners (`ui/src/views/settings/PartnersPanel.tsx`: the list with search and a role filter, a partner's values saved
as a new version, its versions, retire and restore, a conflict leading to the other partner, the domains' proposals
on request) and the case page's partner card (`ui/src/elements/CaseElements.tsx` `PartnerLink`: link the partner it
seems to be, or record the values as a partner and link it). The client reads a conflict's `other_id`
(`ApiError.detail.other`). Tests: `tests/test_case_partners_231.py`, `ui/src/views/settings/partners231.test.tsx`.

**A process's own values.** A process pack names its resources in its file (which price list,
the letter frame, the output, the send mode, and `template:<output>`, the output template its cases use); a process
may set its own value over any of them, kept in the store (`jav/app/process_settings.py`, table
`process_setting_versions`, keyed `<pack>/<kind>/<key>`, every change a version through the shared versioning). A
person saves a value as a draft (`propose`), checked as the pack would be with it: the pack check runs with the value
over the resources, so the capabilities' own checks refuse a price list with no active version, an unknown letter frame
or an unknown output (their parameter validators, `jav/domains/quotes/capabilities.py`); a template must be an active
own template of that output or the built-in one. A draft changes nothing until it is made active (`activate`, checked
again); retiring the process's value brings the file's back. Who may make a value active is a rule
(`configs/process_settings.json`: `editor` by default, the owner's decision of 2026-10-24; `owner`, the listed owners;
`second_person`, anyone but the one who saved the draft), refused with `SettingRefused` (403). A case takes the values
active when it starts (`process_runtime.start_case` builds its definition from `effective_resources`, and keeps them in
its data, `resource_of`), so a change reaches the cases started after it; an output with no template chosen on the
package takes the one the process set (`outputs.templates._chosen`). The service: `GET /api/processes`, `GET
/api/processes/{pack_id}/settings`, `POST /api/processes/{pack_id}/settings/{key}`, `POST
.../{key}/versions/{version}/activate`, `POST .../{key}/retire` (`jav/service/api_processes.py`; an unknown pack is 404).
A later change adds a rule's values under the same table (kind `rule`). Tests: `tests/test_process_settings_231.py`.

**A process's own rule values.** A capability names the keys of its rule files a process may
set for its own cases (`Capability.rule_keys`, `capabilities.RuleKey`: the config name among its `rule_files`, the
dotted key, a whole number between bounds or one of some options, and one English line); the registry refuses a key the
file does not hold or whose file value does not fit. A key that would change what is asked from a paid service, or a
budget, is never one: those stay changes of the file. The IT quote's: how many requested items one proposal matches
(fewer only), how many lines a quote holds, the unit a forint and another currency's amounts are rounded to, and how
long the model's letter paragraph may be. A person saves a value (`process_settings.propose(..., kind="rule")`, the
same versions, activation rule and service addresses as a resource's, under `/api/processes/{pack_id}/rules/{key}`,
the key `<config name>.<dotted key>`). A case keeps the values active when it started (its data: `rules`, and
`rule_settings`, each value's stored setting and version). While code works on a case, its values lie over the rule
files: `cfg.overlay` is a context of the call, and `cfg.load` returns the file with them in place (a key the file no
longer holds is left out with a warning), while `config_hash` and `version` stay the file's. The context is set by the
capability's step kind (its run, events and timers, from the case's data), by the worker for a job whose payload names
a case's package (`worker.handle`), and by the service for a request whose address names a case or a package
(`api.CaseRoute`, the parts `case_id` and `wp_id`; `capabilities.case_rules`). A decision traced meanwhile records the
values beside the file it read (`process_values`: key, value, setting, version), and `trace.replay` runs the rule with
them again (or with other values, `over`). The quotes' two decision points read such keys: an approved quote's totals
(`quote.amounts`, recorded at approval, its rule `quote_pricing.amounts` computing them again with the currency's
rounding unit) and the check of the model's letter paragraph (`quote.letter_check`, its length and the patterns found,
never the text, against `letter.max_chars`). `process_settings.preview(pack_id, key, value)` (`POST
/api/processes/{pack_id}/rules/{key}/preview`) tries a value on the process's traced decisions that read the key
(`trace.reading`): each rule run again with the values it was made with and with the value in place, the decisions,
the changed ones with examples and the failed ones counted; nothing is written and no AI is asked. A key no traced
decision reads yet (a quote's lines, a proposal's items) previews as no decision. Tests:
`tests/test_process_rules_231.py`.

**A case keeps the versions of its start (the owner's decision of 2026-10-26).** A case runs to
its end with the price list, template and rule files it started with; a newer one reaches only the cases started after
it. At its start (`process_runtime.start_case`, and a case taken over or wrapped likewise) each resource naming a
versioned thing is resolved to its version then (`process_settings.kept_resources`): a parameter whose capability keeps
it (`Capability.at_start`, `capabilities.AtStart`: the quote's `catalogue`, `newest_active` or a named list becoming
`<list>@<version>`) and an output's template (`template:<output>`, an own template's active version; the built-in one
is the code's). A version reference is the shared versions' (`versions.split`, `ref`, `VersionTable.at`, `kept`), so
`price_lists.chosen` and `templates._chosen` read the version named, whatever its state now; the quote's steps and its
service addresses price from the step's own list (`quote_steps.catalogue`: a person asking again, a draft started from
the request, the proposal's staleness and the price list the quote page shows). The case names in its data the rule
files its steps' capabilities read (`capabilities.KEPT_RULES`); where one changed since, its work reads the copy its
start's calculation snapshot holds (`capabilities.case_overlay` with the case: `cfg.Overlay.base`, `cfg.Kept`, built
once per pair of snapshots), with a key added to the file since taken from the file (`cfg.filled`), so newer code reads
what it expects; `config_hash` and `version` name that copy, and a traced decision records it (`kept: true`, its
version and fingerprint) and replays with it. A kept copy of another main version is not read differently: reading it
raises `cfg.RulesUnfit` with the file and both versions, which stops the step that reads it (`kinds.Fail`), and the
command `cases-kept` lists, before a release, the open cases it would stop (`process_runtime.unfit_cases`; on a copy of
the live store, `--store`). The case's history names on its start what it keeps (`process_runtime.kept_of`, the
timeline element). A case started before cases kept their versions keeps nothing and reads the files and the active versions, as before.
After a reassessment: a step parameter naming a versioned thing itself (a price list's id or
`newest_active`, not a resource) is kept at its version too (`process_settings.at_start`, which the start, the taking
over and the wrapping of a case use); a pack names the resources a case cannot start without (`needs_at_start`), and
with none of them to keep (no active version) the case does not start (`MissingAtStart`, before anything is made),
rather than read another version later (`tests/test_case_tariff_at_start_231.py`). A key added to a kept
file since takes the value of the first later version that had it (`rulebook.later_in`; a service or worker stores its
configs when it starts, `jav.runtime.preload`), so a later change of that value does not reach an old case; a decision
traced meanwhile stores the content it read (`effective_sha256`, `rulebook.store_content_in` under
`<path>#effective`), which its replay reads again (`tests/test_case_rules_over_time_231.py`). A new key that changes the
business meaning is a new main version (`docs/guides/CONFIGS.md`).
Limits: only the rule files the capabilities declare are kept (a non-JSON file, a module's copy taken when it loaded,
and the process pack itself, which a case keeps by its version, are not). Tests: `tests/test_case_keeps_versions_231.py`,
`ui/src/elements/caseKept231.test.tsx`.

---

Previous: [Calculation snapshots, the decision trace and the rule files](rules.md) · [Overview](../ARCHITECTURE.md) · Next: [Typed values, products and the insurance quote](products-and-quotes.md)
