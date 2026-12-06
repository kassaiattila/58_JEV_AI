// The shared records: work packages, their items and runs, the review, results and releases.
import type { WorkflowRef } from "./workflows";
import type { Engine } from "./system";
import type { IntakeOffer } from "./cases";
import type { PackageOffer } from "./processes";

export interface Blocker { code: string; message: string }
/** 231 (stage D, D-c6): a sentence a person reads (a problem a check lists): the service's English text, and when it was
 *  written as a template, the template, its values and where it applies (`within`, shown before it), translated by
 *  `saidText` (`labels.ts`). */
export interface Said { text: string; template?: string; params?: Record<string, string>; within?: Said | null;
  /** U-A8: the parameters that are interface labels too (a fact's title, an asset group's label), translated with it */
  labels?: string[] }
/** 083: `field` is the simple field the to-do is about (null: about the document or a line item). */
/** 150: `trial` (on an earlier reason only): raised by a trial run; the review page hides those by default. */
export interface Reason { id: number; reason: string; producer: string; run_id: string; field?: string | null; trial?: boolean }
export interface Item { item_id: string; kind: string; source_path: string; sha256: string; added_revision: number; parent_item_id?: string }
export interface Assignment {
  workpackage_id: string; revision: number; recipe_id: string; recipe_version: number; recipe_hash: string;
  params: Record<string, string>; actor: string; note: string | null; created_at: string;
}
export interface Workpackage {
  id: string; name: string; source_kind: string; source_ref: string | null; revision: number; status: string;
  created_at: string; updated_at: string; items: Item[]; assignment: Assignment | null;
  owner?: string | null; // 061: the package's owner
  meta_revision?: number; // 285: the version of its own settings (name, owner, visibility, scope), sent back on a change
}
export interface WorkpackageRow {
  id: string; name: string; source_kind: string; source_ref: string | null; revision: number; created_at: string;
  items: number; recipe_id: string | null; last_run_id: string | null; open_reasons: number;
}
/** 154: a package as stored, without its to-dos and next step (the workflow pickers need the name and the kind). */
export type WorkpackageBrief = Omit<WorkpackageRow, "open_reasons">;
/** 057: the package's next step (the service computes it in one place; both the list and the header button show it). */
export interface NextStep { code: string; label: string; stage: string; params?: Record<string, number> }  // 231: a tab's id
export interface RunRow {
  run_id: string; workpackage_id: string; workpackage_name: string; recipe_id: string; recipe_version: number; mode: "shadow" | "apply";
  status: string; approval: string | null; approved_by: string | null; actor: string; created_at: string; finished_at: string | null;
  items: number; items_done: number; open_reasons: number;
  scope?: "pending" | null; // 160-C S3: a run over only the package's pending items
}
export interface WorkpackageView {
  workpackage: Workpackage; readiness: Readiness; titles?: Record<string, string>; next: NextStep; last_run: RunRow | null; runs: number;
  /** 153: the run the next step is about (a later run a person stopped does not hide an earlier finished one) */
  current_run?: RunRow | null;
  /** 231 (C3e): a part a package's rule adds to its view comes by a domain's declaration merging (the finance domain's
   *  statement package: `statements`; 261: the email domain's `attachments_missing`, `routing`, `mailbox_request`);
   *  131's reconciliation part went with the reconciliation logic pack (C3a-2) */
  /** 231 (C3b5a): the rule the package runs by, when it shows a part of its own or adds its own way
   *  (`ui/src/logic/packageParts.tsx`) */
  rule?: { name: string; adds: string; parts: string[] } | null;
  /** 146: the workflow the package is a step of */
  workflow?: WorkflowRef | null;
  /** 231 (U2a): the case and the step a case step's package belongs to, and the case's tab that shows the step */
  owner_case?: { id: string; name: string; step: string; step_title: string | null; tab: string | null;
    /** 261 (B1c): the case that case is a sub-case of, with its tab that shows the step */
    parent?: { id: string; name: string; step: string; step_title: string; tab: string | null } | null };
  /** 152: the older live runs a person can supersede, oldest first */
  supersedable?: SupersedableRun[];
  /** 160-C S3: the open live runs (finished, not approved, not repeated by a later one), oldest first */
  open_runs?: RunRow[];
  /** 168: how many items are in each state (approved, live, trial, running, failed, pending) and how many were removed;
   *  320: a batch scan's original split into parts counts as split */
  item_counts?: Partial<Record<"approved" | "live" | "trial" | "running" | "failed" | "pending" | "removed" | "split", number>>;
  /** 181: the package's scope (its party, period and role), when it has one */
  scope?: PackageScope;
  /** 181: a released package's release state and latest version (the stage bar's result) */
  release?: { state: PackageReleaseState; version: number };
  /** 181: an email package offers the routing of its attachments (and names the routing packages that route it) */
  /** 231 (C1c): the processes whose case may read this package (until then the email routing's own offer) */
  intake?: PackageOffer[];
  /** 231 (A6): a process pack's case container names its case (the interface opens the case's page) */
  case?: { id: string; pack: string; version: string } | null;
}
/** 181: what a work package belongs to and collects, and where that comes from: `own` (a person gave it), `logic_pack`
 *  (a statement package's own) or `workflow` (its workflow step's). */
export interface PackageScope {
  party_id: string | null; party: string | null; period_start: string | null; period_end: string | null; role: string | null;
  role_title: string | null; from: string; set_by?: string; set_at?: string;
}
/** 181: a package role: what a package collects (incoming invoices, outgoing invoices, bank statements). */
export interface PackageRole { name: string; title: string; package_kinds: string[] }
/** 171/172 (plan 170 L1): the package's current result (each item from the run whose result counts now) and its
 *  release. `mark` is what Approve and release names; `blockers` say why it cannot be given now. */
export type PackageReleaseState = "not_released" | "released" | "partly_released" | "changed_since_release";
export interface PackageResultItem {
  item_id: string; kind: string | null; file: string; tier: "trial" | "live" | "approved" | null; run_id: string | null;
  final_status: string | null; released: boolean;
}
export interface PackageBlocker { code: "run_not_ready" | "run_result_not_shown" | "own_approval" | "nothing_to_release"; run_id?: string; status?: string; open_reasons?: number }
/** 178: `template` and `template_version` name the template that made a workbook (null: before 178, the built-in). */
export interface PackageVersionFile { name: string; media: string; rows: number; sha256: string; template?: string | null; template_version?: string | null }
export interface PackageVersion {
  version: number; mark: string; items: [string, string][]; runs: string[]; released_by: string; released_at: string;
  /** DECISIONS 171: recorded afterwards for a package approved before v1.20.0 */
  backfilled_at: string | null; files: PackageVersionFile[];
}
export interface PackageResult {
  workpackage_id: string; items: PackageResultItem[]; mark: string; open_live_runs: string[]; removed_items: number;
  blockers: PackageBlocker[]; state: PackageReleaseState; versions: PackageVersion[];
  /** 172: the result views with data (as a run's `tables`) */
  tables: string[];
}
/** 080: what a run of the package will do (the pre-start overview): documents by their path known in advance (S / G /
 *  type not known yet), emails, emails with a task proposal, whether Azure may be used and earlier JEV answers reused. */
export interface RunPlan {
  documents: number; emails: number; attachments: number; paths: { S: number; G: number; unknown: number };
  tasks_emails: number; text_emails?: number; azure: boolean; jev_reuse: boolean;  // 190: text_emails
  text_tables?: number;  // 192: the emails' table attachments read as a part of a quote request (only while any)
  arm?: string; // 082: the chosen path (with S, a document on the G path has a type without a JEV path)
  engine?: string; // 265: the run's AI engine (configs/engines.json)
  jev?: boolean; // 086: an overview saved before 265: false = without JEV (GPT recognises the type, every document on G)
  statement_tables?: number; // 136: statements from a bank's table export, read by code (free)
}
export interface Readiness {
  workpackage_id: string; ready: boolean; blockers: Blocker[]; warnings: Blocker[]; counts: { items: number };
  budget: Record<string, string>; assignment_revision: number; input_hash: string;
  plan?: RunPlan; // 080
  assignment_default?: boolean; // 080: no saved settings yet; the default ones apply and are saved at start
  /** 160-C S3: per mode, the run over only the pending items (when a run of that mode finished some items) */
  supplement?: Partial<Record<"shadow" | "apply", Supplement>>;
}
/** 160-C S3: the run over only the package's pending items: their count, own blockers, budget, plan and input. */
export interface Supplement {
  items: number; ready: boolean; blockers: Blocker[]; warnings: Blocker[]; budget: Record<string, string>; plan: RunPlan;
  input_hash: string;
}
export interface RunItem {
  run_id: string; item_id: string; status: string; final_status: string | null; flow_run_id: string | null;
  error: string | null; updated_at: string;
}
export interface Run {
  run_id: string; workpackage_id: string; mode: "shadow" | "apply"; assignment_revision: number; recipe_id: string;
  recipe_version: number; params: Record<string, string>; input_hash: string; status: string;
  approval: string | null; approved_by: string | null; approved_at: string | null; actor: string; created_at: string;
  finished_at: string | null; input: { workpackage_id: string; workpackage_revision: number; items: Item[] };
  items: RunItem[]; jobs: Record<string, number>;
  recipe?: { title?: string }; // the run's recipe snapshot (its title is shown in the interface)
  plan?: RunPlan | null; // 082: the pre-start overview saved at the start (null for an older run)
}
export interface Budget {
  scope: string; committed_usd: string; providers: Record<string, { limit_usd: string; committed_usd: string }>;
}
export interface RunView {
  run: Run; budget: Budget; open_reasons: Record<string, Reason[]>; earlier_open_reasons: Record<string, Reason[]>;
  titles?: Record<string, string>; // 048 T2: the readable title of an email item
  tables?: string[]; // 058: the result's views that contain data (an empty view is not shown)
  names?: Record<string, ItemName>; // 082: the items' unified names (only when asked for)
  costs?: RunCostView; // 082: planned and actual cost per provider
  review_version?: string; // 085: the version of the result shown; the approval sends it back
  supersede?: SupersedeInfo | null; // 151: a later live run repeated this one; it can be superseded (200: a trial run too)
  superseded?: { by: string; actor: string; at: string; reasons_closed: number } | null; // 151: who superseded it
  engine?: Engine | null; // 160-D: the AI engine the run ran with (absent from an older service)
  removed_items?: string[]; // 160-C (decision 163 D7): items removed from the package, left out of the release
  rule_changes?: RuleChanges; // 218: only when some items were processed with other rules or code than the run started with
}
/** 218: what changed during a run (a release meanwhile): how many items, the rule files with their versions, and whether
 *  the program changed too; shown at the run's approval, nothing stops (the owner's decision of 2026-10-23). */
export interface RuleChanges {
  items: number; snapshots: number; code_changed: boolean;
  files: { path: string; before: string | null; after: string | null }[];
}
/** 151: the later live run that repeated this one, its own open to-dos that would close, and the human work done on it. */
export interface SupersedeInfo { by: string; open_reasons: number; resolved_reasons: number; corrected_items: number }
/** 152: an older live run of a package that a person can supersede, with the offer of its own page. 200: an older trial
 *  run with open to-dos too; `mode` says which (absent from an older service: a live run). */
export interface SupersedableRun extends SupersedeInfo { run_id: string; created_at: string; mode?: "apply" | "shadow" }
/** 082: one provider of a run — what the pre-start overview expected (yes / maybe / no; null for an older run), the
 *  budget, the paid calls (failed among them, still open), the known cost, the reserved maximum of the calls without a
 *  known cost, the answers reused from earlier, the models; `unexpected`: called although the overview did not count
 *  on it. Amounts are decimal text. */
export interface ProviderCost {
  provider: string; expected: "yes" | "maybe" | "no" | null; limit_usd: string | null; committed_usd: string | null;
  calls: number; failed: number; open: number; usd: string; held_usd: string; reused: number; models: string[]; unexpected: boolean;
}
/** 083: the run's actual cost over every provider; the reserved amount of the calls without a known cost apart. */
export interface CostTotal { usd: string; calls: number; failed: number; held_usd: string; reused: number }
export interface RunCostView { run_id: string; plan_saved: boolean; plan: RunPlan | null; providers: ProviderCost[]; total: CostTotal }
/** 082: an item's unified name. `state`: ready / review (uncertain, `check` says why) / pending (not processed yet) /
 *  none (an email has no file name of its own). */
export interface ItemName { unified: string | null; state: "ready" | "review" | "pending" | "none"; check: string | null; run_id: string | null; reasons?: string[] }
export interface Call {
  id: number; run_id: string; step_id: string; provider: string; model_actual: string | null; status: string;
  cost_usd: string | null; max_cost_usd: string; input_tokens: number | null; error: string | null; created_at: string;
}
export interface Correction {
  run_id: string; item_id: string; revision: number; fields: Record<string, CorrectionValue>;
  sources: Record<string, number[]>; actor: string | null; note: string | null; created_at: string | null;
  /** 083: the fields a person confirmed, with the value confirmed (it stays while the value does not change). */
  confirmed?: Record<string, unknown>;
}
/** Corrected value: a simple field, or a line list (rows with line-item fields / simple values) — 048. */
export type Cell = string | number | null;
export type CorrectionValue = Cell | (Record<string, Cell> | Cell)[];
export interface ListColumn { name: string; kind: string; options?: string[] }
/** One of the package's checks on the corrected (saved) data; `rows`: the failing row(s), numbered from 1, per list. */
export interface Check { name: string; ok: boolean; code: string; detail?: string | null; rows?: Record<string, number[]>; advisory?: boolean }
export type Box = [number, number, number, number];
export interface Region { page: number; bbox: Box; boxes: Box[]; word_ids: number[]; quote: string }
export interface Alternative extends Partial<Region> { value: string | null; raw?: string; p: number | null; machine?: boolean }
export type ProvStatus = "located" | "approximate" | "ambiguous" | "context_rejected" | "not_found" | "no_value" | "no_layer" | "error" | "list";
export interface Provenance extends Partial<Region> {
  status: ProvStatus; method: "pick" | "pick_line" | "search" | "manual" | "rows" | null; alternatives: Alternative[];
  confidence?: number | null; corrected?: boolean; present_p?: number | null; label?: boolean;
  multiple?: number | null; // 053: the number of places the value appears in (the box is on the most likely one)
  rows?: Provenance[]; // 053: line list — for each row, the row's location on the image
  // 091: a GPT field's confidence without JEV — the token probability of the value (null: not measurable), lowered by
  // a failed field check; it has its own band (`Bands.gpt`)
  confidence_basis?: { source: "gpt"; measure: string; token: number | null; failed_check: boolean } | null;
}
/** 282 (V5): `source` "ocr" marks a text PDF's page whose words came from text recognition (a scanned page) */
export interface SourcePage { page: number; width_pt: number; height_pt: number; source?: "ocr" | null }
export interface SourceWord { id: number; page: number; line_no: number | null; text: string; x0: number; y0: number; x1: number; y1: number }
export interface Extraction {
  doc_type: string; arm: string; datapoints: Record<string, unknown>; field_conf: Record<string, number>;
  validation: { name: string; ok: boolean; code: string; detail?: string }[]; final_status: string;
  review_reasons: string[];
}
export interface ItemResult {
  run_id: string; item_id: string; kind?: "document" | "email" | "statement_table"; page_count?: number | null; extraction: Extraction | null; correction: Correction;
  /** 261: an email item's email and its attachments come by the email domain's declaration merging */
  /** 192: what other domains add to this kind's item (`jav/app/item_kinds.py` item parts), by name */
  parts?: Record<string, unknown>;
  /** 231 (C1a): the processes whose case this email may start */
  intake?: IntakeOffer[];
  effective: Record<string, unknown>; open_reasons: Reason[]; earlier_open_reasons: Reason[];
  provenance: Record<string, Provenance>;
  lists?: Record<string, { columns: ListColumn[] }>; checks?: Check[];
  /** 081: the field kinds (money, number, date …), so amounts and quantities are edited the Hungarian way. */
  kinds?: Record<string, string>;
  source: { layer_id: string; text_source: string | null; pages: SourcePage[] } | null;
  /** Whether the document is shown from the copy kept when it was added (its source instance), and the state of the
   *  original file since then. */
  source_file?: { copy: boolean; original: "same" | "changed" | "missing" };
  /** 231 (C3e): what a domain adds to an item's result comes by its declaration merging (the finance domain's duplicate
   *  suspicions and statement relations, `ui/src/domains/finance/api.ts`) */
  /** 160-D: the AI engine of the run that produced the result shown; null for a statement read by code and for an
   *  email intent taken from another run. */
  engine?: Engine | null;
}
/** 192: a logic pack's own approved version (`jav/app/package_release.py` `own_approval`; the reconciliation and the quote) */
export interface OwnVersion {
  version: number; fingerprint: string; approved_by: string; approved_at: string;
  reopened_by: string | null; reopened_at: string | null; reopen_note: string | null;
  /** D0-b: the case's step it is of; D0-d: the result versions of the steps that step built on when approved */
  step_id?: string | null; basis?: Record<string, number> | null;
}
export interface OwnApproval { active: OwnVersion | null; versions: OwnVersion[] }
/** D0-d: the approval of a case's approving step (`jav/app/package_release.py` `approval_state`): missing, approved, out
 *  of date (reopened by itself as a step it builds on has a new result), or returned by a person with a reason. */
export interface ApprovalState extends OwnApproval {
  state: "missing" | "approved" | "outdated" | "returned"; step: string | null;
  returned: { reason: string; rejected_by: string; rejected_at: string } | null;
  /** why it went out of date: "an earlier step it builds on changed: <steps>" */
  outdated: string | null;
}
/** 140: a statement of a statement package's survey or of the store, as a reference (jav/domains/finance/statement_package.py). */
export interface StatementRef {
  id: string; file: string | null; period_start: string | null; period_end: string | null; rank: string; in_store: boolean;
}
/** 160-C S2: what adding documents to a package did; `processed_elsewhere`: names a live run of another package processed. */
export interface AddSummary {
  added: number; already: number; restored: number; processed_elsewhere: string[];
  left_out?: number; // 168: what the person unticked in the preview
}
/** 168: where the documents to add come from: given files, or a folder (with `recursive`, its subfolders too). */
export type ItemSources = { paths: string[] } | { folder: string; recursive: boolean };
/** 168: one file of the preview before adding, by content: new, already in the package, removed (restored only when
 *  ticked) or repeated in the selection; `elsewhere` = processed in a live run of another package. */
export interface PreviewFile {
  path: string; name: string; folder: string; item_id: string; state: "new" | "already" | "removed" | "repeated"; elsewhere: boolean;
}
export interface ItemPreview {
  files: PreviewFile[]; counts: Record<"new" | "already" | "removed" | "repeated" | "elsewhere", number>; folder: string | null;
  others: { count: number; names: string[] };
}
export type FilterOp = "contains" | "eq" | "neq" | "in" | "gte" | "lte" | "empty" | "notempty";

/** 320: the code's boundary suggestion of a batch scan's PDF (`jav/ai/page_boundaries.py`). */
export interface SplitSuggestion {
  parts: number[][];
  several: boolean;
  /** every boundary sure and every page read */
  sure: boolean;
  unread: number[];
  boundaries: { page: number; score: number; reasons: string[]; starts: boolean; sure: boolean }[];
}

/** 320: the suggestion kept for a PDF's content (`jav/app/split_suggestions.py`). */
export interface KeptSplitSuggestion {
  state: "queued" | "done" | "single_page" | "too_many_pages" | "failed";
  page_count: number | null;
  rules_version: string;
  suggestion: SplitSuggestion | null;
  error: string | null;
  updated_at: string;
}

/** 320: a batch scan split in force (`jav/app/item_split.py`); the left-out pages by page number. */
export interface ItemSplit {
  version: number;
  page_count: number;
  parts: { item_id: string; pages: number[] }[];
  left_out: Record<string, string>;
  source: "person" | "suggestion";
  rules_version: string | null;
  revision: number;
  created_at: string;
  created_by: string | null;
}

/** 320: what splitting a batch's PDF item needs (`GET /workpackages/{wp}/items/{item}/split`). */
export interface ItemSplitView {
  workpackage_id: string;
  revision: number;
  item_id: string;
  name: string;
  page_count: number;
  suggestion: KeptSplitSuggestion | null;
  split: ItemSplit | null;
  part_of: { original: string; pages: number[] } | null;
}
