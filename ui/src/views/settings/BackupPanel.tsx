// 064 (decision of 2026-09-29): the status of the store backup on the Settings › System page — the time and result of
// the latest backup, the copy made to the second location (NAS), a warning if the latest successful backup is too old,
// and „Mentés most” (Back up now). The daily backup is started by Windows Task Scheduler (scripts\backup-task.ps1);
// a failure does not stay silent here. 286 (the owner's request of 2026-12-01): a further folder the backup leaves out
// (a wrongly typed path, say) is a warning with its reason and the fix, checked before the next backup too. 312 (the
// owner's decision of 2026-12-05): a kind of saved answer gone (and the backup kept for it), an old backup that could
// not be removed and a local settings file that cannot be read are shown here too.
import { useState } from "react";
import { api, ApiError, type BackupInfo, type BackupKept, type FolderProblem } from "../../api";
import { Icon } from "../../components/Icon";
import { useLoad } from "../../hooks";
import { t, useLocale } from "../../i18n";
import { fileName, when } from "../../labels";

/** The backup status in one sentence and the warning level (logic shared by the display and the test). */
export function backupState(info: BackupInfo, now: Date = new Date()): { level: "ok" | "warn" | "error"; text: string } {
  const s = info.status;
  if (!s) return { level: "warn", text: t("No backup has been made yet.") };
  // 318 (T-uto-317): a copy tried and failed is named after a failed backup too, as "Back up now" names it; a copy
  // skipped because the backup failed is not a second failure
  if (!s.ok) return { level: "error", text: t("The last backup failed ({{when}}): {{error}}", { when: when(s.created_at), error: s.error ?? "" })
    + (s.copy && !s.copy.ok && !s.copy.skipped ? ` ${t("The copy to the second location failed: {{error}}", { error: s.copy.error ?? "" })}` : "") };
  const ageH = (now.getTime() - new Date(s.created_at).getTime()) / 3_600_000;
  const maxAge = info.config.max_age_hours ?? 36;
  if (ageH > maxAge) return { level: "warn", text: t("The last successful backup was made {{hours}} hours ago; the daily backup is probably not running.", { hours: Math.floor(ageH) }) };
  if (s.copy && !s.copy.ok) return { level: "warn", text: t("The local backup is fine ({{when}}), but the copy to the second location failed: {{error}}", { when: when(s.created_at), error: s.copy.error ?? "" }) };
  const kept = keptOf(s);  // 312: what the backup recorded, here and at the second location
  const lost = kept.goneKinds;
  if (lost) return { level: "warn", text: t("The backup is done ({{when}}), but {{n}} kind(s) of saved answers are gone; below is which backup still holds them.", { when: when(s.created_at), n: lost }) };
  // 312 (review): a backup that may hold saved answers but cannot be read now is a warning, as the command says it
  const unread = kept.unsure.length;
  if (unread) return { level: "warn", text: t("The backup is done ({{when}}), but the saved answers of {{n}} backup(s) could not be read now; below is which.", { when: when(s.created_at), n: unread }) };
  const further = furtherFolders(info);
  const failing = further.filter((f) => !f.ok).length;
  const left = s.warnings?.length ?? 0;
  if (left && failing) return { level: "warn", text: t("The backup is done ({{when}}), but it left out {{n}} further folder(s); below is how to fix it.", { when: when(s.created_at), n: left }) };
  // 312 (T-mentes-kartya-szoveg-286): a left-out folder no longer set (or no further folder backed up now) is not
  // taken by the next backup either; an older service without the check is read as before
  const unset = info.extra_docs ? (s.warnings ?? []).filter((w) => !further.some((f) => f.folder === w.folder)).length : 0;
  if (left && unset === left) return { level: "warn", text: t("The last backup ({{when}}) left out {{n}} further folder(s); they are not set to be backed up now, so the next backup will not take them.", { when: when(s.created_at), n: left }) };
  // 317 (T-mentes-kartya-uto-312): in a mixed case the folders no longer set are said too, in a sentence of their own
  if (left) return { level: "warn", text: t("The last backup ({{when}}) left out {{n}} further folder(s); the setting is right now, so the next backup will take them.", { when: when(s.created_at), n: left - unset })
    + (unset ? ` ${t("{{n}} more further folder(s) it left out are no longer set to be backed up, so the next backup will not take them either.", { n: unset })}` : "") };
  if (failing) return { level: "warn", text: t("The last backup is fine ({{when}}), but the next one will leave out {{n}} further folder(s); below is how to fix it.", { when: when(s.created_at), n: failing }) };
  return { level: "ok", text: t("Last backup: {{when}}", { when: when(s.created_at) }) };
}

/** 312: a kind of saved answer gone, with the backup still holding it, here or at the second location. */
export interface LostAnswer { kind: string; holder: string; second: boolean }

/** 312: a backup's name the card names, here or at the second location. */
export interface KeptName { name: string; second: boolean }

/** 312 (review): what a backup recorded, here and at the second location, read once for the headline, "Back up now"
 *  and the rows: the kinds of saved answer gone with their holder (292, 305: the native reading's under `native/`),
 *  the backups whose saved answers cannot be read now (293) and those not removed (286); `goneKinds` counts a kind
 *  gone in both places once (both rows stay). */
export function keptOf(run: BackupKept & { copy?: BackupKept | null }): { lost: LostAnswer[]; goneKinds: number; unsure: KeptName[]; stuck: KeptName[] } {
  const places: [BackupKept | null | undefined, boolean][] = [[run, false], [run.copy, true]];
  const lost = places.flatMap(([p, second]) => Object.entries(p?.answers_lost ?? {}).map(([kind, holder]) => ({ kind, holder, second })));
  const names = (pick: (p: BackupKept) => string[] | undefined) =>
    places.flatMap(([p, second]) => (p ? pick(p) ?? [] : []).map((name) => ({ name, second })));
  return { lost, goneKinds: new Set(lost.map((l) => l.kind)).size, unsure: names((p) => p.answers_unsure), stuck: names((p) => p.not_removed) };
}

/** 312: the backup archive that holds a kind of saved answer, as the service names it (`backup.archive_of_kind`). */
export function archiveOf(kind: string): string {
  return kind.startsWith("native/") ? "native-answers.zip" : "answer-cache.zip";
}

/** 312: a backup's name in code type, on one line, inside a translated sentence with one {{dir}}. */
function WithDir({ text, dir }: { text: string; dir: string }) {
  const [before, after] = text.split("{{dir}}");
  return <>{before}<span className="mono nowrap">{dir}</span>{after}</>;
}

/** 312 (review): why a backup or a leftover stays, as far as the backup knows (as the command says it); a
 *  `.removing` name may be this run's own removal that did not finish, a `.part` one a copy. */
export function notRemoved(name: string, second: boolean): string {
  const leftover = name.endsWith(".removing") || name.endsWith(".part");
  if (leftover) return second
    ? t("at the second location; a leftover of a removal or a copy that did not finish, a later backup tries to remove it again")
    : t("a leftover of a removal or a copy that did not finish; a later backup tries to remove it again");
  return second
    ? t("at the second location; it could not be removed (a file open in it, or it could not be looked at), a later backup tries again")
    : t("it could not be removed (a file open in it, or it could not be looked at); a later backup tries again");
}

/** 286: one further folder as the card shows it. */
export interface FurtherFolder { folder: string; ok: boolean; code: FolderProblem | null; files: number | null; lastGood: string | null }

/** 286: the further folders as the next backup will take them (the service's check of the local settings as they are
 *  now), each with where its newest good copy is kept when the latest backup left it out; an older service without the
 *  check gives the latest backup's warnings. */
export function furtherFolders(info: BackupInfo): FurtherFolder[] {
  const s = info.status;
  const warnings = s?.warnings ?? [];
  // 312 (review): a folder the latest good backup took whole has its newest good copy there
  const latest = s?.ok && s.dir ? fileName(s.dir) : null;
  const took = (folder: string) => Boolean(latest && s?.files?.some((f) => f.folder === folder && f.integrity === "ok"));
  const lastGood = (folder: string) => warnings.find((w) => w.folder === folder)?.last_good ?? (took(folder) ? latest : null);
  if (info.extra_docs) return info.extra_docs.map((c) => ({ folder: c.folder, ok: c.ok, code: c.code, files: c.files, lastGood: c.ok ? null : lastGood(c.folder) }));
  return warnings.map((w) => ({ folder: w.folder, ok: false, code: w.code, files: null, lastGood: w.last_good ?? null }));
}

/** 286: where the newest good copy of a left-out folder is kept; the backup's name in code type, on one line. */
function KeptIn({ dir }: { dir: string }) {
  return <>; <WithDir dir={dir} text={t("its newest good copy is kept in the backup {{dir}}.")} /></>;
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
      const kept = keptOf(m);  // 312: counted as the headline counts it
      const gone = kept.goneKinds;
      const unread = kept.unsure.length;
      // 317 (T-mentes-kartya-uto-312): a failed backup is said as failed, with its error, never "Backup done"; a copy to
      // the second location that failed is named after the local backup
      // 317 review: a copy skipped because the backup failed is not a second failure; a copy tried and failed is
      // named, after a failed backup too (the service copies a good store even when another part failed)
      const copyFailed = m.copy != null && !m.copy.ok;
      const copyTried = copyFailed && !m.copy?.skipped;
      const copyLine = copyTried ? ` ${t("The copy to the second location failed: {{error}}", { error: m.copy?.error ?? "" })}` : "";
      const head = (!m.ok ? t("The backup failed: {{error}}", { error: m.error ?? "" }) : t("Backup done: {{dir}}", { dir: m.dir })) + copyLine;
      setMsg({ error: !m.ok || copyFailed,
        text: head + (left ? ` ${t("{{n}} further folder(s) were left out.", { n: left })}` : "")
          + (gone ? ` ${t("{{n}} kind(s) of saved answers are gone; see below.", { n: gone })}` : "")
          + (unread ? ` ${t("The saved answers of {{n}} backup(s) could not be read now; see below.", { n: unread })}` : "") });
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
  // 312 (T-mentes-kartya-szoveg-286; review): "keeps its newest good copy" only when every left-out folder has a
  // known one; otherwise no claim either way (each folder's row names the copy it has)
  const keptCopy = further.filter((f) => !f.ok).every((f) => f.lastGood);
  const [fixBefore, fixAfter] = (keptCopy
    ? t("To fix it, correct the {{key}} line in the local settings file (.env): each folder must exist and be readable whole, the folders separated by a semicolon (;). Check it at once, without a restart, with {{cmd}}. Until then the backup leaves the folder out and keeps its newest good copy.")
    : t("To fix it, correct the {{key}} line in the local settings file (.env): each folder must exist and be readable whole, the folders separated by a semicolon (;). Check it at once, without a restart, with {{cmd}}. Until then the backup leaves the folder out.")).split("{{key}}");
  const { lost, unsure, stuck } = s ? keptOf(s) : { lost: [], unsure: [], stuck: [] };  // 312: a failed backup's too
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
      {b.data?.settings_error ? (
        <p className="notice error">
          <span className="status s-failed">{t("Error")}</span>{" "}
          {t("The local settings file cannot be read, so the next daily backup will not start: {{error}}", { error: b.data.settings_error })}
        </p>
      ) : null}
      {state ? (
        <p role="status" className={state.level === "ok" ? "" : state.level === "error" ? "notice error" : "notice"}>
          <span className={`status ${state.level === "ok" ? "s-done" : state.level === "error" ? "s-failed" : "s-warn"}`}>
            {state.level === "ok" ? t("OK") : state.level === "error" ? t("Error") : t("Attention")}
          </span>{" "}{state.text}
        </p>
      ) : null}
      {s?.ok || further.length || lost.length || unsure.length || stuck.length ? (
        <dl className="kv">
          {s?.ok ? (
            <>
              <dt>{t("Local backup")}</dt><dd className="mono small">{s.dir} ({(size / 1e6).toFixed(1)} MB)</dd>
              <dt>{t("Copy")}</dt>
              <dd className="mono small">{s.copy ? `${s.copy.dir} — ${s.copy.ok ? t("verified") : t("did not succeed")}` : t("not configured")}</dd>
              <dt>{t("Internal documents")}</dt><dd className="small">{b.data ? docsLine(b.data) : ""}</dd>
            </>
          ) : null}
          {lost.length || unsure.length ? (
            <>
              <dt>{t("Saved answers")}</dt>
              <dd className="small">
                {lost.map((l) => (
                  <div key={`${l.second}-${l.kind}`} className="further-folder">
                    <span className="status s-warn">{t("Gone")}</span>{" "}
                    <span className="mono">{l.kind}</span>{" — "}
                    <WithDir dir={l.holder} text={l.second
                      ? t("at the second location, the backup {{dir}} still holds them and is kept from pruning; unpack its {{archive}} into the answers' folder.", { archive: archiveOf(l.kind) })
                      : t("the backup {{dir}} still holds them and is kept from pruning; unpack its {{archive}} into the answers' folder.", { archive: archiveOf(l.kind) })} />
                  </div>
                ))}
                {unsure.map((u) => (
                  <div key={`${u.second}-${u.name}`} className="further-folder">
                    <span className="status s-warn">{t("Cannot be read now")}</span>{" "}
                    <WithDir dir={u.name} text={u.second
                      ? t("The saved answers of the backup {{dir}} at the second location could not be read now; it is kept from pruning while it cannot be read.")
                      : t("The saved answers of the backup {{dir}} could not be read now; it is kept from pruning while it cannot be read.")} />
                  </div>
                ))}
              </dd>
            </>
          ) : null}
          {stuck.length ? (
            <>
              <dt>{t("Not removed")}</dt>
              <dd className="small">
                {stuck.map((n) => (
                  <div key={`${n.second}-${n.name}`}>
                    <span className="mono nowrap">{n.name}</span>{" "}
                    <span className="muted">— {notRemoved(n.name, n.second)}</span>
                  </div>
                ))}
              </dd>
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
