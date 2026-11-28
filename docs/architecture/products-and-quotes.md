# Architecture: Typed values, products and the insurance quote

**Plain-language summary.** An amount of money carries its currency and a quantity its unit, so a calculation cannot mix them. On top of
these typed values, products, condition documents and rules describe what is offered and under which terms.
This page describes them, the case steps that use them, and the insurance application's documents and the
insurance quote's process built from them.

This page is one part of the [architecture](../ARCHITECTURE.md); the overview lists all of them.

## 16.4 Typed values, products and the insurance quote

**Typed values.** `jav/core/measures.py`: an amount of money
carries its currency (`Money`: sums and comparisons in one currency only, `CurrencyMismatch` otherwise; rounded by a
named `Rounding` unit and mode), a quantity its unit (`Quantity`), a rate whether it is per hundred or per thousand
(`Percentage`, `PerMille`, which never mix), a version its days (`Validity`); each round-trips through JSON exactly
(an amount as text), and a float, NaN or infinity is refused. A result hands such values on instead of bare numbers
(`tests/test_measures_231.py`). `jav/app/facts.py`: a fact catalogue (`configs/facts_<id>.json`,
a rule file a case keeps) names the levels of what is assessed and each fact a rule may read, typed; an assessed unit
(`Unit`: durable id, level, parent, typed facts, each with its `SourceClaim`: value, original form, source, how sure,
which reading or correction made it) and the checked input a person accepted (`CheckedInput`: the units, a concrete
product version, the day cover starts) are typed by it, and a wrong unit, currency, level, code or parent is refused
with what is wrong (`tests/test_facts_231.py`). No process or business is named in the code: the catalogue is data.
`jav/app/assessed_units.py`: a step keeps its assessed units (table `assessed_units`, keyed by case,
step and a durable unit id); every change is a decision journal row (kind `assessed_unit`: add, save, remove) with the
facts and their sources, a change on an older state is refused (`RevisionConflict`), a removed unit stays visible and
takes no correction, and a fact that does not fit writes nothing; the units list page by page (dataset
`assessed_units`), a result names them by a `DatasetRef` (`reference`), and the checked input frozen from them does not
follow a later correction (`tests/test_assessed_units_231.py`).

**Products, condition documents and rules.** `jav/app/product_rules.py`: a product (its cover
modules, the condition documents and rules it is offered under), each condition document (kind, days it applies,
clauses and pages) and each rule (a decision table over a catalogue's facts on one level, giving catalogue outcomes,
with its source: document version, page, clause) is a versioned thing on the shared versions (tables
`condition_documents`, `product_rules`, `products`). A rule's own activation checks it against its catalogue (facts it
reads exist on its level or above, comparisons typed with the right unit and currency, known outcomes); a product
version is the release manifest naming exact versions, made active only by another person than its maker
(`SecondPersonNeeded`) and only when no rule is a draft or missing, each cites a document of the product and a clause it
has, and the modules a module requires are there (`ManifestRefused` with every problem). A superseded or retired
version stays readable by its reference; a case keeps the product version of its start (`kept`, `named`)
(`tests/test_product_rules_231.py`). `jav/app/rule_evaluation.py` evaluates the rules that apply at quoting to
a requested module on every unit of their level; a unit sees its own and its ancestors' facts; a decision table gives
the first or every matching row's outcomes; a row a missing fact leaves undecided makes the rule's outcome unknown and
names the fact (one false whatever it is, is skipped); a unit's outcomes combine by the catalogue's rule (worst
verdict, largest or smallest, union, exactly one: two different are a blocker), and the assessment's verdict is the
worst of its units'. Each rule's outcome on a unit is a trace row (point `rules.outcome`: the rule, its table and the
facts it read, typed), whose replay gives the same outcome (`tests/test_rule_evaluation_231.py`). A tariff
is a versioned thing of the registry too (kind `tariff`, table `tariffs`; the owner's decision of 2026-10-26: its own
store), and `jav/app/rating.py` prices the requested modules in a fixed order: the basis (a money fact) times the
module's rate per thousand, its factors in their order (each from a fact the unit sees or an outcome of the rules on it
or its ancestors, through the factor's table), rounded once per line, the module minimum, the modules summed in the
tariff's currency, the total factors (read from the top unit), rounded again, the policy minimum; every step
itemised. A missing factor, a value no row takes, a cover start out of force or another currency gives no total but a
blocker. The calculation is a trace row (point `rating.premium`, the tariff inline) that replays the same
(`tests/test_rating_231.py`). A capability's parameter naming a product or a tariff keeps the version active at
the case's start like a price list (`product_rules.keeper(kind)`, its `at_start`), so a newer version reaches only the
cases started after it; a pack refuses a `needs_at_start` resource that no step keeps at a version (a plain value has
none, and the check would pass silently) (`tests/test_product_at_start_231.py`). A product set is kept as data
(`jav/app/product_sets.py`; the invented insurer: `configs/golden_products.json`): condition documents with each
clause's text, rules, tariffs and products, checked to hold together (every rule against its catalogue and the cited
page and clause, its quote found in the clause's text, every reference within the set), installed into a store as first
versions, drafts by one person and made active by another (a store holding another content of one of its things refuses
the whole set before writing), with reference cases whose hand-worked verdict, outcomes, lines and total are compared
with the evaluation and the rating (`product-set` command; `tests/test_product_set_231.py`). A tariff module may price
only the units whose facts fit its `only` (burglary does not price a building); a unit without such a fact is a
blocker. The registry on the local service (`jav/service/api_products.py`: the products, documents, rules,
tariffs and catalogues, `product_rules.overview()`; a version made active, a thing retired) and in Settings (Products,
Tariffs: `ui/src/views/settings/ProductsPanel.tsx`, `TariffsPanel.tsx`, their shared parts `RegistryParts.tsx`). A
draft lists what keeps it from being made active (`product_rules.problems_of`); the registry's and the fact catalogue's
problems are sentences a person reads in the interface's language (`jav/core/user_messages.said`: a `str` with its
template, parameters and where it applies, the counterpart of `explained` for an error; the interface's `saidText`), and
a refused activation sends every one (422 `manifest_refused`). The fact catalogue names how its levels and codes read
(`labels`), and a tariff has a title (`tests/test_product_registry_service_231.py`,
`ui/src/views/settings/productRegistry231.test.tsx`). A set's condition documents are written as PDFs, every
clause on the page it says (`product_sets.write_documents`, `product-set --write-pdfs DIR`; the invented PDF writer
writes several pages, `synthetic_pdf.write_unicode_pdf_pages`, and one page byte for byte as before), so a rule
proposal reads the invented documents as it will read a real file; read back, each rule finds its quote on the page it
cites (`tests/test_product_set_pdfs_231.py`). A document's text by page (`jav/documents/page_text.py`: the text
layer, else local text recognition, never the paid one; a page carrying a marking line, "Internal", is left out whole and
never sent to a model) and the code's checks of a proposed rule before any model judges it (`jav/app/rule_checks.py`,
`configs/rule_proposals.json`): it fits its catalogue; it cites the document it was read from, a page that was read and
(for a registered document) a clause on that page; its quote is on the cited page; and each number of its decision table
stands in the document (in the quote, on the page, elsewhere, as a word, derived from a stated percentage or a boundary
one away from a stated count, a factor of 1) or is listed for a person to confirm (not found, or read by text
recognition). A clause's own number at the start of its heading, a page number and either side of a slash are not
read as a rule's value; a thousands group the line broke is joined first. Every finding is a translated sentence;
a blocking one keeps the proposal from being accepted as it is (`tests/test_rule_checks_231.py`). One structured
answer from GPT through the call log and a budget, for a new call site (`jav/ai/gpt_answer.py`: the model from the
shared settings, the call reserved, a repeated question answered from the saved one, every attempt in the ledger, a
stand-in model for a block; nothing asked without a budget; an answer cut off at its output cap ends the call at
once, and a call that failed after an answer came back is settled at that answer's cost with why it was not taken,
through `jav/ai/output_cap.py`, which the extraction shares; the answer's form is strict, so the provider holds the
model to it, every field required), and the rule proposer (`jav/app/rule_proposals.py`,
`configs/gpt_rule_proposal.json`): a document's pages a few at a time (never a page its marking keeps out), after the
fact catalogue and the cover modules, answered with rule records (each value as JSON text of the catalogue's type, the
page, clause and quoted words), each turned into a registry rule (or kept with why it is none) and checked by code. A
stand-in proposer answers with a product set's rules for the pages asked, free (`tests/test_rule_proposals_231.py`).
JEV's judgement of how far the cited page supports a proposal code found nothing blocking in
(`jav/app/rule_support.py`, `configs/callsites/rule_proposal.json`): one request asks which kind of rule the page states
there (or none), whether it states each row of the decision table and whether it names something the rule leaves out,
with the page verbatim and the rule written out by code in English; the answer is a mark (supported, to check,
contradicted) on the default bands, never an acceptance. Without JEV the proposal is not asked and keeps the code's
checks (the engine matrix's `skipped`: GPT judging its own proposal would be no independent check)
(`tests/test_rule_support_231.py`). Proposal runs (`jav/app/rule_proposal_runs.py`, tables `rule_proposal_runs`,
`rule_proposals`; the worker's job `rule_propose`, which the worker's layer names for the application,
`jav/runtime/app_jobs.py`): a file read page by page under the run's budget, every proposal kept
with what was answered, its rule or why none, the code's findings, where each number stands and JEV's mark (and the
pages as read, so a correction is checked again on the same text). A person accepts a proposal (nothing blocking, every
number the document does not print confirmed), corrects it (checked again) or rejects it with a reason; an accepted or
corrected one becomes a draft rule of the registry in the same transaction (`product_rules.add_in`), its origin naming
the run and the proposal; each decision is in the decision journal (kind `rule_proposal`), and one on a stale page is
refused. Commands: `rule-propose` (GPT within `--budget-usd`, JEV with `--verify`, or `--stand-in SET`, free),
`rule-proposals`, `rule-proposal-decide` (`tests/test_rule_proposal_runs_231.py`). Settings › Products ›
Proposals (`ui/src/views/settings/ProposalsView.tsx`): a run started (the stand-in, free, or GPT within a budget its
button shows), its proposals with the code's check, JEV's mark and the decision, a proposal's decision table, findings
and numbers (each with its kind, so a code is shown as written), and a person's accept, correct or reject
(`ui/src/views/settings/ruleProposals231.test.tsx`); the service names the stand-in sets (`product_sets.SETS`). The
golden set `rules:proposals` (`jav/evals/rule_proposal_golden.py`, layer `rules` of `jav/evals/goldens.py`): the invented
documents written as PDFs and proposed from within the round's budget (JEV judging each with the JEV engine), every
proposal matched to the 16 expected rules by its clause and kind, exact, differing (in kind, level, facts, modules, way
of deciding, rows or page), missed or extra, with what code blocked and JEV's false acceptances (a "supported" on a
differing proposal); the stand-in scores 16 of 16 (`tests/test_rule_proposal_golden_231.py`). The same on the
local service (`jav/service/api_products.py`: `/rule-proposals`; a refused decision answers 422 `proposal_refused` with
every problem, a stale page 409).

**The case steps.** A step whose parameters name a rule file (a fact catalogue) keeps it as
the case started (`Capability.reads`, gathered by `process_runtime._kept_rule_files`), so a catalogue changed later
reaches only the cases started after it; a step reference marked optional (`step_ref(optional=True)`), left out, names
no step rather than the pack's only one of its kind; the assessed units are read in the caller's transaction
(`assessed_units.units_in`, `state_in`, `checked_input_in`); an approval task may go to anyone
(`human_tasks.own_approval_waits(assignee=None)`) (`tests/test_kept_catalogue_231.py`). The field check
(`jav/app/field_check.py`, `field_check@1`, tables `field_check_units`, `field_check_claims`): the facts the steps it
waits for offer (`claims`, each naming its unit by the offering step's key, level and parent's key) make the units, fill
the facts still missing or agree with them; a differing value is a conflict left to the person, never chosen; each claim
is placed once and traced (point `claims.offered`). The person corrects the units and freezes them with the day cover
starts: the checked input, for the product version the case kept, becomes the step's own approved version with the
result versions it built on (the owner's decision of 2026-10-26); a stale page is refused, and a reopened check waits for
a new freeze (`tests/test_field_check_231.py`). The rules and the premium as steps (`jav/app/evaluation_steps.py`,
table `evaluation_records`): `rule_evaluation@1` evaluates the rules of the product version the frozen input names, for
the cover modules its top unit asks for (`requested_modules`; an input that does not say them has every module's rules
evaluated, is no better than unknown and names the missing fact), each rule's outcome on each unit traced
(`rules.outcome`); `rating@1` computes the premium from the tariff the case kept at its start (refused when it is not the
product's), itemised and traced (`rating.premium`), and a blocker of the rules or the tariff stops it with the record
kept, never a default. A tariff's blocker is a sentence with its template (`user_messages.said`; its text, which
the trace keeps, as before); the record keeps it in a person's words too (`blockers_said`: the unit by its name, the
fact, factor and module by their titles, a code by its label, which the interface translates: `Said.labels`), and the
stopped step gives them as its reasons (`kinds.Fail.reasons`, kept in the failure's history row), shown by the
calculation's card and the case's Overview instead of the note. Each record belongs to the result version it was made from (`rule_evaluation.to_json`,
`from_json`: the evaluation read back as the same typed values), so a later turn makes nothing new and a new freeze
makes a new evaluation and premium; every reference case of the invented set runs as a case to the verdict, missing
facts, total and blockers it expects (`tests/test_evaluation_steps_231.py`). A person's decision on another step's
result (`jav/app/case_decisions.py`, `decision@1`), one capability for each decision a case makes (risk, then premium: the
owner's decision of 2026-10-26): the pack names the step decided on and its choices (their titles, the values of the
result a choice needs, the outcome a choice closes the case with, which needs a reason); the decision is the step's own
approved version with the result version it was made on, so a stale page is refused, a changed result puts it out of
date and a person may return it (`case_views.return_step`). Above a limit of `configs/case_decisions.json` (kept as the
case started; the one limit there is invented), the decision is refused to the maker of the earlier decision the pack
names (`AnotherDeciderNeeded`), its task goes to anyone, and whether a second person was needed is traced
(`decision.second_person`); an amount in another currency is refused, never converted. An own version's record names
its approver's id too (`approved_by_id`) (`tests/test_case_decisions_231.py`). An outside check
(`jav/app/lookups.py`, `lookup@1`): one register asked through its connector with facts another step offers (the
question's fields by fact; a missing required fact means nothing is asked), its answer's fields offered as facts of the
same unit (`claims`, each naming the register as its reading), which the field check places like a document's: a
differing value is a conflict left to the person. Two lookups of a case are independent branches: a register that
does not answer stops only its own step (busy: asked again in a minute), which a person retries. The fact catalogue
1.3.0 adds what they ask with and answer (company name, tax number, register status, on a sanctions list); no rule
reads them yet (`tests/test_lookups_231.py`). Waiting for the facts the rules miss
(`jav/app/missing_info.py`, `missing_info@1`): when the evaluation names missing facts, a person's task (`missing_info`)
opens with them and a deadline of the days the pack sets (the step's own deadline, the owner's decision of 2026-10-26 on
the D plan; a reply's follow-up keeps none); the person enters them in the field check and freezes it again, and once
the evaluation misses nothing the task is withdrawn and the step is done (nothing missing at all: done at once, no
task). The deadline passing, or a person saying with a reason that the facts will not come (the step's action), closes
the case with the pack's outcome (`tests/test_missing_info_231.py`). After the walkthrough: a missing fact is named on the unit that holds it at its own level (`rule_evaluation._holder`), so a site's fact a rule on its asset groups reads is asked for once, on the site. Given the case's kept tariff (`tariff`,
the premium step's), the step asks for the facts the premium reads that the input does not give too, each on the unit
that holds it at its level (`rating.missing_facts`), so a case no longer stops at the premium for a fact nobody was
asked for (both insurance offer packs). On the case page, a running step carries what its wait means as its capability says (`waits_on`: a person's start, the machine's work, a person), so the Overview names a live run's wait as the machine's and the page asks again while it works and for a while after a person's action; a step a closed case never reached shows as not run; a closed case offers its pack's follow-ups (`process_runtime.follow_ups`, `follow_up`: `POST /cases/{id}/follow-ups`). The data check lets a person keep the value shown in a disagreement (`field_check.keep`, the step's action `keep_value`, journaled as `field_check_claim`) and offers the day cover starts from a unit's fact or the last freeze (`cover_start_hint`). The whole path from these capabilities
alone, in a test-only pack: an invented reading with two facts left out, the two outside checks, the field check, the
evaluation finding them missing and the task that waits for them, the facts entered and frozen again, the risk
decision, the premium from the kept tariff and the premium decision by another person above the limit; the case is done
and every decision on the way replays the same (`tests/test_assessment_path_231.py`). No step names insurance: the
product, its rules, its tariff, the registers and the limit are data.

**The insurance application's documents.** A detection type of its own (the owner's decision
of 2026-10-26: a new main type) with three type packs (see the pack table). A document's values become facts of
the assessed units by a rule file kept as a case started (`jav/app/fact_readings.py`,
`configs/fact_readings_property.json`): per type pack, the units its values describe (the policyholder, a site by its
number, an asset group by its row), each fact from a header field, a row's column or a list's column (the covers asked
for), through a code table where the document prints a word (compared without case, extra spaces or punctuation at its
ends), an amount with the currency the document states; what cannot be read is listed with why, never guessed (a word
no table knows, an amount without its currency, a count that is not whole, a unit the document does not name). The
invented documents (`jav/evals/property_documents.py`, `configs/golden_property_documents.json`): eight sets, 23
documents (a quote request form, a property schedule per site, a claims history statement), each kept as what a correct
reading gives; its printed page is made from those values in its layout (a schedule on two pages), so the code's own
source check finds every value on it. Each set records the facts its documents give (the units, what is not read, what
two documents give differently); the five sets of the product set's reference cases give that case's very facts and
covers (`tests/test_property_documents_231.py`, `tests/test_fact_readings_231.py`). The fact catalogue 1.4.0 adds the
site's address. `facts.plain`: a typed value as JSON (moved from the rule evaluation, which keeps the name). 
their golden set `insurance_application:documents` (`jav/evals/goldens.py`, measured by
`jav/evals/property_documents.py`): each document written as a PDF, recognised (its main and its detailed type) and read
with its own pack, judged field by field and row by row, and each set's facts read from what was read against the facts
it records; without a budget only earlier answers count, so its first round is the paid measurement of D-h. Stand-ins
test the scorer (`tests/test_property_documents_231.py`).

**The insurance quote's process.** The facts a case's processed documents hold
(`jav/app/fact_claims.py`, `fact_claims@1`): what counts now for each document of a document processing step's package
(its latest result, a person's corrections over it, and where each value was printed after them) read by the fact
readings the case kept (`readings`), in the rule file's order of types (a parent first), each fact naming the document,
its file, page and words; a document no reading takes is listed, a value not read is listed with why
(`tests/test_fact_claims_231.py`). A person's actions with values (`capabilities.Action.form`, `form_action`): the
case step's action endpoint takes `values`, the form checks them (422), and each such action carries the state of the
page it was made on, so an older one is refused (409); the page marks them (`form`), so its generic buttons leave them to
the step's own element, and an action may be offered on a done step too (`on_done`: a reopening). The field check's:
freeze, reopen (with a reason) and a unit added, saved or removed; the decision's: decide (`tests/test_case_actions_231.py`). The process pack `configs/processes/insurance_offer.json` (shared capabilities only):
documents (`process_documents@1`) → facts from them (`fact_claims@1`) → the company register and the sanctions list
(`lookup@1`, two branches) → the data check (`field_check@1`) → the rules (`rule_evaluation@1`) → the missing facts
(`missing_info@1`) → the risk decision (`decision@1`) → the premium (`rating@1`) → the premium decision (`decision@1`,
another person above the invented limit); its five work views are filled by the shared elements. A case runs from the
invented reference set's PDFs to the accepted premium, its processing run written as a correct reading gives it
(`tests/test_insurance_offer_path_231.py`). The Data check view: the shared `field_review` element (built from
the planned list; its data the field check's: the units with their sources, the claims, the catalogue, the frozen
version and the page's next step `facts_check`), and two special elements, `document_facts` (`fact_claims@1`: each
document with how many facts it gave and what it could not read) and `lookup` (`lookup@1`: the register, what it was
asked with by fact, the facts it offers; the catalogue of the field check it offers them to); the interface's
`ui/src/elements/FactElements.tsx`. A reading's reason is one of a few sentences (the interface translates it), the
words no table knows in its value (`ui/src/elements/factElements231.test.tsx`). A person's action on the field
review takes its answer, the case's page after the action, at once (`ElementProps.onView`, the loader's `replace`), so
the next action (a freeze right after a unit's save) is made on the saved state even before a reload ends; a page
someone else made stale (409 `revision_conflict`) is reloaded and says so (`ui/src/elements/factActions261.test.tsx`). The Calculation and versions
view: three special elements, `evaluation` (`rule_evaluation@1`: the latest evaluation in full, its units named by their
own level's facts, the rules' titles and citations, every version), `calculation` (`rating@1`: the latest premium's
lines, the modules' totals and minimums, the total, the tariff's and the factors' titles, the product's module names,
every version) and `missing_info` (`missing_info@1`: what is missing with its unit, the task's deadline or how it ended,
and the page's next step `missing_facts`); `evaluation_steps.records`, `unit_names`; the interface's
`ui/src/elements/AssessmentElements.tsx` (`ui/src/elements/assessmentElements231.test.tsx`). The Decision and
release view: the special element `decision` (`decision@1`: what it decides on and its result versions, the choices with
whether the result allows each, the second person, the approval's state, the decision that holds, and the page's next
step `decision_make`), recorded through the step's form action with the page's result versions
(`ui/src/elements/DecisionElement.tsx`, `ui/src/elements/decisionElement231.test.tsx`). The offer's Word
document. `jav/app/rated_offer.py` registers the output `rated_offer` (`configs/outputs.json` 1.4.0; its built-in
template's Hungarian texts in `configs/offer_documents.json`, document vocabulary) and how an accepted premium decision
becomes its data: the decision's approved version names the premium record it accepted, that record the evaluation it
was computed after, the evaluation the checked input and the product version; from these the policyholder, its tax
number, the product, the day cover starts, the verdict, each module's premium and their subtotal, each factor of the
tariff on the total (by the tariff's title), the total (marked rounded when it is not the last factor's amount, or the
policy's minimum) and the condition documents' titles, so a client sees how the total follows from the modules
(`RatedOfferError` when the decision names no premium the case kept). The
shared `priced_document@1` builds a `VersionDocument` with `build(content, case_id=...)` (`reads_case`: the builder reads
the case's other records) and, for a builder whose domain does not store its document at the approval (no `file`; the
quote's does), stores the file with the version it printed, once, with the case's chosen template (`templates.render`,
`package_release.store_own_files`): its result names the file and its sha256 (`StoredFile`), a rerun stores nothing new,
and `step_file` and `GET /api/cases/{case_id}/steps/{step_id}/file` give that file ever after (404: none). The shared
`document_view` element is built from the planned list for such a step (the file, its fingerprint, the version it
printed and from which step; `ui/src/elements/DocumentElement.tsx`). `insurance_offer.json` 1.4.0 adds the step
`document` after the premium decision and the element on the Decision and release view (`tests/test_rated_offer_231.py`,
`tests/test_insurance_offer_path_231.py`, `ui/src/elements/documentElement231.test.tsx`). The covering letter,
a general capability (`jav/app/letters.py`, `letter@1`; the quote's reply letter stays the quote's, as it asks a model
for a paragraph). It goes with a priced document's step that stored its file (`from_step`, expecting its version, output
and file; the quote's result names none and does not fit). Its draft is written by code from a frame
(`configs/letter_frames.json`, kept at the case's start): the greeting with the addressee's name or without one, the
paragraphs and the closing, each marker a value of the printed document's output as its builder makes it, written as
the document writes it; the address is the value the step names (`to`, the contact's email: the fact catalogue 1.6.0 and
the readings 1.1.0 carry the request form's contact). A person changes the address, the subject and the text and
accepts it through the step's form action with the page's document version (refused: an older page, a marker left in
it, an address that is none, an empty or too long text); the letter is the step's own approved version, stored as an
email file (`X-Unsent: 1`) with the document's stored file attached, and a new document makes it out of date. The
message builder `letter` hands that file to the send step (`send@1`). `approved_document.step_file` and its route give
any done step's file its result names by version and sha256 (the letter's email file too). The special element
`letter` (`ui/src/elements/LetterElement.tsx`); `insurance_offer.json` 1.5.0 adds the letter and the send (a person
starts it) to the Decision and release view, and the case closes once the file is handed over
(`tests/test_letters_231.py`, `ui/src/elements/letterElement231.test.tsx`). The shared `blockers` element is built
from the planned list (`case_views._blockers`, any pack's): what holds an open case, step by step in the pack's order,
from the process core's step states alone - a step that did not finish (its note says why) or must run again, one
waiting for a person's start, one waiting for a person's decision (a human capability's), one waiting for something
else (a task's deadline, a run, a handover) - each with the first tab whose element shows that step, where it is
resolved; a step not reached yet, or working by itself, holds nothing, and a closed case nothing at all
(`ui/src/elements/BlockersElement.tsx`). `insurance_offer.json` 1.6.0 opens its Overview with it, and the five work
views are complete: Overview (what holds the case, the documents' processing, the cost), Data check, Calculation and
versions, Decision and release (the two decisions, the offer document, the covering letter, the send) and History.
The second small composition (the owner's decision of 2026-10-26: a second composition uses the same new
capabilities without code): `configs/processes/insurance_renewal.json`, the renewal of an existing client's insurance,
composed only of the quote's capabilities in another structure - no company register, no wait for missing facts, a
stricter risk rule (only a risk the rules allow is renewed; one they refer, refuse or cannot decide goes to the full
quote and the case closes as referred), a lower limit above which another person decides the premium
(`case_decisions.json` 1.1.0) and the renewal's own letter frame (`letter_frames.json` 1.1.0). No module names it; its
test runs the reference set to the sent letter and the referred set to the full quote
(`tests/test_insurance_renewal_231.py`).
The real corporate property product's quote (the owner's decisions of 2026-10-27; since the owner's decision of
2026-11-02 the `allianz` option of `insurance_offer.json`'s `product` choice, until then its own pack
`configs/processes/allianz_property_offer.json`) is the invented insurer's quote with the same capabilities and screens
and the real product's data: its documents read into `facts_allianz_property.json` by
`fact_readings_allianz_property.json`, the product `az_corporate_property` (from its condition documents, made active by
a person) and its example tariff (`product_set_allianz_tariff.json`, invented rates). The rule evaluation names the
case's total sum insured (`sums`), and the premium decision compares it (`amount_step`, `amount_field`) with the
authority's plan value (`case_decisions.json` `az_authority_sum_insured_plan`): above it, another person than the risk's
decides the premium. Its example material is the tariff and three invented customers' documents
(`golden_allianz_property_documents.json` printed into `examples_allianz_property_documents.json`); the quote request
form states the chosen deductible, the contract term and the waiting days (`insurance_request` 1.1.0), and the schedule
its protection class as printed (`property_schedule` 1.2.0). Tests: `tests/test_allianz_tariff_231.py`,
`tests/test_allianz_documents_231.py`, `tests/test_allianz_offer_path_231.py`.

---

Previous: [Capabilities and process packs](process-packs.md) · [Overview](../ARCHITECTURE.md) · Next: [Editors, settings pages and every kind of work as a process pack](work-as-packs.md)
