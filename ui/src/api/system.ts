// Settings and the system page: users, folders, the AI engine, the worker, backups and checks.
import type { DocumentFormat } from "../native";
import { enc, request } from "./client";
import type { EngineChoice } from "./workflows";

/** 064: the status of the store backup (store/backups/backup-status.json) and the settings of the daily backup. */
export interface BackupRun extends BackupKept {
  created_at: string; ok: boolean; error?: string; dir?: string;
  /** 070: the compressed file of the internal working documents (`internal-docs.zip`) with the `entries` count */
  files?: { file: string; bytes: number; integrity: string; entries?: number; folder?: string }[];  // 312: `folder` of a further folder's archive
  /** 317: a backup whose store copy failed its check skips the copy, without a folder (`dir: null`, `skipped:
   *  true`); a backup that failed in another part still copies its good store */
  copy?: ({ dir: string | null; ok: boolean; verified: boolean; skipped?: boolean; error?: string } & BackupKept) | null;
  /** 286: the further folders the backup left out (a warning, not a failure), with the backup still holding the newest
   *  good copy of each; absent from an older service */
  warnings?: BackupWarning[];
}
/** 312: what a backup (or its copy at the second location) keeps from pruning and could not remove: a kind of saved
 *  answer gone, with the newest backup still holding it (292; `native/<kind>`: the native reading's, 305), a backup
 *  that may hold one but cannot be read now (293), and an old backup that could not be removed (286). */
export interface BackupKept { answers_lost?: Record<string, string>; answers_unsure?: string[]; not_removed?: string[] }
/** 286: why a further folder is left out of the backup. */
export type FolderProblem = "missing" | "not_a_folder" | "holds_backups" | "unreadable" | "linked";
export interface BackupWarning { file: string; folder: string; code: FolderProblem; detail: string; last_good?: string | null }
/** 286: a further folder checked as the next daily backup will take it (the local settings as they are now). */
export interface FolderCheck { folder: string; ok: boolean; code: FolderProblem | null; detail: string | null; files: number | null }
/** 071 S-verzió: `commit` / `dirty` are null if the service was started without git. */
export interface PdfProtection {
  state: "protected" | "unprotected" | "unknown" | "stale";
  reason: string;
  configured: { isolated: boolean; memory_mb: number; require_memory_limit: boolean } | null;
  effective_memory_mb: number | null;
  helper_pid: number | null;
  process_pid: number | null;
  observed_at: number | null;
  reported_at?: number | null;
  max_age_s?: number;
}
export interface Health {
  ok: boolean; api_version: string; service_config: string;
  version: string; commit: string | null; dirty: boolean | null; started_at: string;
  /** 091: a fingerprint of the UI build the service hands out now (null without a build; missing on older services). */
  ui_build?: string | null;
  /** Missing on older services: no evidence of PDF memory protection. */
  pdf_protection?: { service: PdfProtection; worker: PdfProtection };
}
/** 075: the last dependency audit (`runs/deps-audit.json`), as `jav/runtime/deps_audit.py` `status()` returns it. */
export interface DepsAuditInfo {
  status: {
    checked_at: string; age_days: number; stale: boolean; finding_count: number; errors: string[];
    python?: { packages?: number }; npm?: { packages?: number };
    /** 158: the running Python against the latest patch of its version line. */
    runtime?: { ok: boolean; running: string; latest?: string; latest_date?: string | null; error?: string };
    runtime_outdated?: boolean;
  } | null;
  max_age_days: number;
}
/** 200: the pinned JEV version against the provider's moving name at its last look (`jav/ai/jev_version.py` `status()`). */
export interface JevVersionInfo {
  pinned: string; watch_alias: string; latest: string | null; checked_at: string | null;
  newer: boolean | null; stale: boolean; age_days: number | null;
}
/** 279: the last free check of the Azure endpoint and key (`jav/documents/ocr.py` `check_azure`): nothing analysed. */
export interface AzureCheck {
  at: string; ok: boolean;
  /** not_configured | not_https | switched_off | refused_key | not_found | http_<code> | unreachable | bad_answer */
  reason: string | null;
  host: string | null;
  custom_models?: { count?: number | null; limit?: number | null } | null;
}
/** 279: this installation's Azure Document Intelligence (`azure_status`), never the key. */
export interface AzureInfo {
  configured: boolean; enabled: boolean; host: string | null; model: string; api_version: string;
  max_pages: number; usd_per_page: string; escalation: boolean; last_check: AzureCheck | null;
}
/** 076: a paid call with an uncertain outcome, awaiting manual settlement (`jav/core/calls.py` `uncertain_list`). */
export interface UncertainCall {
  id: number; run_id: string; step_id: string; attempt: number; provider: string; model_requested: string | null;
  budget_scope: string | null; max_cost_usd: string; created_at: string; status: string;
}

export interface BackupInfo {
  status: BackupRun | null;
  config: { schedule?: string; keep?: number; copy_to?: string | null; with_burr?: boolean; with_docs?: boolean; with_env?: boolean; max_age_hours?: number };
  /** 286: the further folders checked now; absent from an older service */
  extra_docs?: FolderCheck[];
  /** 312 (release review F1): why the local settings file cannot be read now; the next daily backup would not start */
  settings_error?: string | null;
}
/** 160-D: the AI engine — JEV and GPT (the default) or GPT only, without JEV. */
export type Engine = string;  // 265: an engine of configs/engines.json (jev, decisions, gpt)
/** 160-D: the application's AI engine, the default of every new processing setting that does not name one. */
export interface EngineSetting { engine: Engine; actor: string | null; updated_at: string | null;
  choices?: EngineChoice[] }  // 274: every engine with whether it can run here (absent from an older service)
/** 057: watched work folder (modelled on the legacy V4 „Figyelt mappák” (Watched folders)). */
/** 289: the owner's overall budget of one paid budget (OpenAI, which OpenAI Decisions also spends; JEV; Azure): what
 *  is set (null: none, nothing checked), spent in the call log, on other store copies and by correction, held for
 *  calls of unknown cost, reserved for the queued and running runs (298: their budgets not spent yet), and what is
 *  left; amounts as the service writes them (text). */
export interface OverallBudget {
  budget: string; label: string; total_usd: string | null; version: number | null;
  spent_here_usd: string; spent_elsewhere_usd: string; corrections_usd: string; held_usd: string;
  reserved_for_runs_usd: string; left_usd: string | null;
  /** 312: a change saved, but the status read after it failed: what is left is not known now, and why */
  status_error?: string;
  history: { version: number; state: "draft" | "active" | "superseded" | "retired"; usd: string; note: string; by: string; at: string }[];
  corrections: { usd: string; note: string; by: string; at: string }[];
}

export interface WatchedFolder {
  id?: string | null; name: string; path: string; enabled: boolean; recursive: boolean; batch_mode: "folder" | "daily";
  recipe_id: string | null; params: Record<string, string>; interval_min: number;
  next_at?: string | null; last_at?: string | null; last_status?: "ok" | "error" | null;
  last_result?: { new?: number; settling?: number; workpackage?: string | null; error?: string } | null;
}


export const systemApi = {
  documentFormats: () => request<{ formats: DocumentFormat[]; native_limits: Record<string, unknown> }>("GET", "/document-formats"),
  /** 231 (E1): `workers` running of the `slots` the service configuration allows */
  worker: () => request<{ running: boolean; workers?: number; slots?: number; stop_requested: boolean; jobs: Record<string, number>;
    pdf_protection?: PdfProtection }>("GET", "/worker"),
  // 285: a list's `version` is sent back with its save; a list changed meanwhile is a 409, never overwritten
  users: () => request<{ users: string[]; version?: string }>("GET", "/settings/users"),
  saveUsers: (users: string[], expected_version?: string) =>
    request<{ users: string[]; version?: string }>("PUT", "/settings/users", { users, expected_version }),
  folders: () => request<{ folders: WatchedFolder[]; roots: string[]; version?: string }>("GET", "/settings/folders"),
  saveFolders: (folders: WatchedFolder[], expected_version?: string) =>
    request<{ folders: WatchedFolder[]; roots: string[]; version?: string }>("PUT", "/settings/folders", {
      folders: folders.map(({ id, name, path, enabled, recursive, batch_mode, recipe_id, params, interval_min }) =>
        ({ id: id ?? null, name, path, enabled, recursive, batch_mode, recipe_id, params, interval_min })),
      expected_version,
    }),
  scanFolder: (id: string) => request<{ status: string; new?: number; settling?: number; workpackage?: string | null; error?: string }>(
    "POST", `/settings/folders/${enc(id)}/scan`, {}),
  /** 078: where the content-named copies of a run are written (never inside a watched folder). */
  outputFolder: () => request<{ path: string | null }>("GET", "/settings/output-folder"),
  saveOutputFolder: (path: string | null) => request<{ path: string | null }>("PUT", "/settings/output-folder", { path }),
  /** 160-D: the application's AI engine. */
  engine: () => request<EngineSetting>("GET", "/settings/engine"),
  saveEngine: (engine: Engine) => request<EngineSetting>("PUT", "/settings/engine", { engine }),
  /** 289: the owner's overall budget per paid budget; setting it (the active version the page read: a change made
   *  meanwhile is a 409, never overwritten) and correcting what is spent. */
  overallBudget: () => request<{ budgets: OverallBudget[] }>("GET", "/settings/overall-budget"),
  setOverallBudget: (budget: string, body: { usd: string; note: string; expected_version: number }) =>
    request<{ budget: OverallBudget }>("PUT", `/settings/overall-budget/${enc(budget)}`, body),
  correctOverallBudget: (budget: string, body: { usd: string; note: string }) =>
    request<{ budget: OverallBudget }>("POST", `/settings/overall-budget/${enc(budget)}/corrections`, body),
  /** 078: the run's documents under content-based names, with the manifest, into a new subfolder of the output folder. */
  workerStop: () => request<Record<string, unknown>>("POST", "/worker/stop", {}),
  /** 071: the running service's version and the commit recorded at start-up. */
  health: () => request<Health>("GET", "/health"),
  backupStatus: () => request<BackupInfo>("GET", "/system/backup"),
  depsAudit: () => request<DepsAuditInfo>("GET", "/system/deps-audit"),
  jevVersion: () => request<JevVersionInfo>("GET", "/system/jev-version"), // 200
  azure: () => request<AzureInfo>("GET", "/system/azure"), // 279
  azureCheck: () => request<AzureCheck>("POST", "/system/azure/check", {}), // 279: free, nothing analysed
  uncertainCalls: () => request<{ calls: UncertainCall[] }>("GET", "/system/uncertain-calls"),
  resolveUncertainCall: (id: number, body: { cost_usd: string | null; note: string }) =>
    request<{ ok: boolean }>("POST", `/system/uncertain-calls/${id}/resolve`, body),
  backupNow: () => request<BackupRun & { dir: string; copy: BackupRun["copy"] }>("POST", "/system/backup", {}),  // 286: with `warnings`
  settings: () => request<{ confidence_bands: { confident: number; check: number; gpt?: { confident: number; check: number } } }>("GET", "/settings"),
  normalize: (doc_type: string, field: string, text: string) =>
    request<{ ok: boolean; value: string | null; reasons: string[]; kind: string }>("POST", "/normalize", { doc_type, field, text }),
};
