// 064 (decision of 2026-09-29): the status of the store backup on the Settings › System page — the time and result of
// the latest backup, the copy made to the second location (NAS), a warning if the latest successful backup is too old,
// and „Mentés most” (Back up now). The daily backup is started by Windows Task Scheduler (scripts\backup-task.ps1);
// a failure does not stay silent here. 286 (the owner's request of 2026-12-01): a further folder the backup leaves out
// (a wrongly typed path, say) is a warning with its reason and the fix, checked before the next backup too.
import { useState } from "react";
import { api, ApiError, type BackupInfo, type FolderProblem } from "../../api";
import { Icon } from "../../components/Icon";
import { useLoad } from "../../hooks";
import { t, useLocale } from "../../i18n";
import { when } from "../../labels";

/** The backup status in one sentence and the warning level (logic shared by the display and the test). */
export function backupState(info: BackupInfo, now: Date = new Date()): { level: "ok" | "warn" | "error"; text: string } {
  const s = info.status;
  if (!s) return { level: "warn", text: t("No backup has been made yet.") };
  if (!s.ok) return { level: "error", text: t("The last backup failed ({{when}}): {{error}}", { when: when(s.created_at), error: s.error ?? "" }) };
  const ageH = (now.getTime() - new Date(s.created_at).getTime()) / 3_600_000;
  const maxAge = info.config.max_age_hours ?? 36;
  if (ageH > maxAge) return { level: "warn", text: t("The last successful backup was made {{hours}} hours ago; the daily backup is probably not running.", { hours: Math.floor(ageH) }) };
  if (s.copy && !s.copy.ok) return { level: "warn", text: t("The local backup is fine ({{when}}), but the copy to the second location failed: {{error}}", { when: when(s.created_at), error: s.copy.error ?? "" }) };
  const failing = furtherFolders(info).filter((f) => !f.ok).length;
  const left = s.warnings?.length ?? 0;
  if (left && failing) return { level: "warn", text: t("The backup is done ({{when}}), but it left out {{n}} further folder(s); below is how to fix it.", { when: when(s.created_at), n: left }) };
  if (left) return { level: "warn", text: t("The last backup ({{when}}) left out {{n}} further folder(s); the setting is right now, so the next backup will take them.", { when: when(s.created_at), n: left }) };
  if (failing) return { level: "warn", text: t("The last backup is fine ({{when}}), but the next one will leave out {{n}} further folder(s); below is how to fix it.", { when: when(s.created_at), n: failing }) };
  return { level: "ok", text: t("Last backup: {{when}}", { when: when(s.created_at) }) };
}

/** 286: one further folder as the card shows it. */
export interface FurtherFolder { folder: string; ok: boolean; code: FolderProblem | null; files: number | null; lastGood: string | null }

/** 286: the further folders as the next backup will take them (the service's check of the local settings as they are
 *  now), each with where its newest good copy is kept when the latest backup left it out; an older service without the
 *  check gives the latest backup's warnings. */
export function furtherFolders(info: BackupInfo): FurtherFolder[] {
  const warnings = info.status?.warnings ?? [];
  const lastGood = (folder: string) => warnings.find((w) => w.folder === folder)?.last_good ?? null;
  if (info.extra_docs) return info.extra_docs.map((c) => ({ folder: c.folder, ok: c.ok, code: c.code, files: c.files, lastGood: c.ok ? null : lastGood(c.folder) }));
  return warnings.map((w) => ({ folder: w.folder, ok: false, code: w.code, files: null, lastGood: w.last_good ?? null }));
}

/** 286: where the newest good copy of a left-out folder is kept; the backup's name in code type, on one line. */
function KeptIn({ dir }: { dir: string }) {
  const [before, after] = t("its newest good copy is kept in the backup {{dir}}.").split("{{dir}}");
  return <>; {before}<span className="mono nowrap">{dir}</span>{after}</>;
}

/** 286: why a further folder is left out, in plain words. */
export function problemText(code: FolderProblem | null): string {
  switch (code) {
    case "missing": return t("the folder does not exist; check the path for a typo");
    case "not_a_folder": return t("this is a file, not a folder");
    case "holds_backups": return t("it holds the backups themselves, so each backup would swallow the earlier ones");
    case "linked": return t("it holds a linked sub-folder, which the backup does not follow");
    default: return t("part of it cannot be read (a permission, or a file in use)");
  }
}

/** 070: the internal working documents (handoffs, plans, reports…) in the backup — they are not in git, so the backup
 *  is the only second copy. */
export function docsLine(info: BackupInfo): string {
  const docs = info.status?.files?.find((f) => f.file === "internal-docs.zip");
  if (docs) return t("{{n}} files ({{mb}} MB)", { n: docs.entries ?? 0, mb: (docs.bytes / 1e6).toFixed(1) });
  return info.config.with_docs ? t("not in the latest backup") : t("off");
}

export function BackupPanel() {
  useLocale();
  const b = useLoad("backup", api.backupStatus, 60000);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ error: boolean; text: string } | null>(null);

  async function now() {
    setBusy(true);
    setMsg(null);
    try {
      const m = await api.backupNow();
      const left = m.warnings?.length ?? 0;  // 286: done, with a further folder left out
      setMsg({ error: !m.ok || (m.copy != null && !m.copy.ok),
        text: t("Backup done: {{dir}}", { dir: m.dir }) + (left ? ` ${t("{{n}} further folder(s) were left out.", { n: left })}` : "") });
    } catch (e) {
      setMsg({ error: true, text: (e as ApiError).message });
    } finally {
      setBusy(false);
      b.reload();
    }
  }

  const state = b.data ? backupState(b.data) : null;
  const s = b.data?.status;
  const size = s?.files?.reduce((sum, f) => sum + f.bytes, 0) ?? 0;
  const conf = b.data?.config;
  const further = b.data ? furtherFolders(b.data) : [];
  const [fixBefore, fixAfter] = t("To fix it, correct the {{key}} line in the local settings file (.env): each folder must exist and be readable whole, the folders separated by a semicolon (;). Check it at once, without a restart, with {{cmd}}. Until then the backup leaves the folder out and keeps its newest good copy.").split("{{key}}");
  const [cmdBefore, cmdAfter] = (fixAfter ?? "").split("{{cmd}}");
  return (
    <section className="card wide" aria-label={t("Database backup")}>
      <div className="card-head">
        <h3>{t("Database backup")}</h3>
        <button type="button" className="secondary small-btn" disabled={busy} onClick={() => void now()}>
          <Icon name="download" />{busy ? t("Backing up…") : t("Back up now")}
        </button>
      </div>
      {b.error ? <p className="notice error">{b.error.message}</p> : null}
      {state ? (
        <p role="status" className={state.level === "ok" ? "" : state.level === "error" ? "notice error" : "notice"}>
          <span className={`status ${state.level === "ok" ? "s-done" : state.level === "error" ? "s-failed" : "s-warn"}`}>
            {state.level === "ok" ? t("OK") : state.level === "error" ? t("Error") : t("Attention")}
          </span>{" "}{state.text}
        </p>
      ) : null}
      {s?.ok || further.length ? (
        <dl className="kv">
          {s?.ok ? (
            <>
              <dt>{t("Local backup")}</dt><dd className="mono small">{s.dir} ({(size / 1e6).toFixed(1)} MB)</dd>
              <dt>{t("Copy")}</dt>
              <dd className="mono small">{s.copy ? `${s.copy.dir} — ${s.copy.ok ? t("verified") : t("did not succeed")}` : t("not configured")}</dd>
              <dt>{t("Internal documents")}</dt><dd className="small">{b.data ? docsLine(b.data) : ""}</dd>
            </>
          ) : null}
          <dt>{t("Further folders")}</dt>
          <dd className="small">
            {further.length ? further.map((f) => (
              <div key={f.folder} className="further-folder">
                <span className={`status ${f.ok ? "s-done" : "s-warn"}`}>{f.ok ? t("OK") : t("Left out")}</span>{" "}
                <span className="mono">{f.folder}</span>{" "}
                <span className={f.ok ? "muted" : ""}>
                  — {f.ok ? t("{{n}} files", { n: f.files ?? 0 }) : problemText(f.code)}
                  {f.lastGood ? <KeptIn dir={f.lastGood} /> : null}
                </span>
              </div>
            )) : t("none set")}
          </dd>
        </dl>
      ) : null}
      {further.some((f) => !f.ok) ? (
        <p className="muted small">{fixBefore}<span className="mono">JAV_BACKUP_EXTRA_DOCS</span>{cmdBefore}<span className="mono">python -m jav.cli backup --check</span>{cmdAfter}</p>
      ) : null}
      {conf ? (
        <p className="muted small">
          {t("Daily backup at {{time}} (Windows Task Scheduler); the latest {{keep}} backups are kept locally and at the second location.", { time: conf.schedule ?? "", keep: conf.keep ?? "" })}
        </p>
      ) : null}
      {msg ? <p role="status" className={msg.error ? "notice error" : "notice"}>{msg.text}</p> : null}
    </section>
  );
}
