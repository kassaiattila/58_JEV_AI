// 317 (T-mentes-kartya-uto-312, the 312 review's visible minors): in a mixed case the backup card's headline also says
// the left-out folders no longer set, and "Back up now" says a failed backup as failed, with its error, never "Backup
// done", and a failed copy to the second location after the local backup. Invented folders and backups; the service
// replaced by spies.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, setActor, type BackupInfo } from "./api";
import { setLanguage, t } from "./i18n";
import { when } from "./labels";
import { BackupPanel, backupState } from "./views/settings/BackupPanel";

beforeEach(async () => { await setLanguage("en"); setActor("Synthetic owner"); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const AT = "2026-12-05T12:00:00";
const NOW = new Date("2026-12-05T12:30:00");
const CONFIG = { schedule: "12:00", keep: 14, copy_to: null, with_docs: true, max_age_hours: 36 };
const left = (folder: string) => ({ file: "extra-docs-1.zip", folder, code: "missing" as const, detail: "missing", last_good: null });

function info(status: Partial<NonNullable<BackupInfo["status"]>> = {}, over: Partial<BackupInfo> = {}): BackupInfo {
  return { config: CONFIG, extra_docs: [], ...over,
    status: { created_at: AT, ok: true, dir: "store\\backups\\20261205-120000", files: [], copy: null, warnings: [], ...status } };
}

describe("the backup card in a mixed case", () => {
  it("says the folders no longer set beside those the next backup will take", () => {
    const warnings = [left("D:\\Invented\\gone-a"), left("D:\\Invented\\gone-b"), left("D:\\Invented\\fixed")];
    const set = { extra_docs: [{ folder: "D:\\Invented\\fixed", ok: true, code: null, detail: null, files: 2 }] };
    expect(backupState(info({ warnings }, set), NOW)).toEqual({ level: "warn", text:
      `The last backup (${when(AT)}) left out 1 further folder(s); the setting is right now, so the next backup will take them.`
      + " 2 more further folder(s) it left out are no longer set to be backed up, so the next backup will not take them either." });
  });

  it("adds nothing when every left-out folder is still set", () => {
    const set = { extra_docs: [{ folder: "D:\\Invented\\fixed", ok: true, code: null, detail: null, files: 2 }] };
    expect(backupState(info({ warnings: [left("D:\\Invented\\fixed")] }, set), NOW).text).toBe(
      `The last backup (${when(AT)}) left out 1 further folder(s); the setting is right now, so the next backup will take them.`);
  });

  it("is in Hungarian too", async () => {
    await setLanguage("hu");
    expect(t("{{n}} more further folder(s) it left out are no longer set to be backed up, so the next backup will not take them either.", { n: 2 }))
      .toBe("További 2 kihagyott mappa most nincs mentésre beállítva, így a következő mentés sem viszi őket.");
    expect(t("The backup failed: {{error}}", { error: "x" })).toBe("A mentés nem sikerült: x");
    // 318 (T-uto-317): the third new string
    expect(t("The copy to the second location failed: {{error}}", { error: "x" })).toBe("A másolat a második helyre nem sikerült: x");
  });
});

describe("the headline's order (the 312 review, 5th round)", () => {
  const lost = { answers_lost: { jev: "20261204-120000" }, answers_unsure: ["20261202-120000"] };

  it("puts a backup too old before the saved answers gone or unreadable", () => {
    const old = "2026-12-03T12:00:00";
    expect(backupState(info({ created_at: old, ...lost }), NOW).text).toBe(
      "The last successful backup was made 48 hours ago; the daily backup is probably not running.");
  });

  it("puts a failed copy to the second location before the saved answers gone or unreadable", () => {
    const failed = { dir: "N:\\Invented\\nas\\20261205-120000", ok: false, verified: false, error: "not reachable" };
    expect(backupState(info({ copy: failed, ...lost }), NOW).text).toBe(
      `The local backup is fine (${when(AT)}), but the copy to the second location failed: not reachable`);
  });
});

describe("a failed backup's headline (318, T-uto-317)", () => {
  const tried = { dir: "N:\\Invented\\nas\\20261205-120000", ok: false, verified: false, error: "not reachable" };
  const skipped = { dir: null, ok: false, verified: false, skipped: true, error: "skipped: the local backup failed its integrity check" };

  it("names a copy tried and failed after the failure", () => {
    expect(backupState(info({ ok: false, error: "a source instance is missing", copy: tried }), NOW)).toEqual({ level: "error",
      text: `The last backup failed (${when(AT)}): a source instance is missing The copy to the second location failed: not reachable` });
  });

  it("says nothing of a copy skipped for the failure, of a copy that succeeded, nor of no copy", () => {
    const good = { dir: "N:\\Invented\\nas\\20261205-120000", ok: true, verified: true };  // review: a good store copied
    for (const copy of [skipped, good, null]) {
      expect(backupState(info({ ok: false, error: "integrity check failed", copy }), NOW).text).toBe(
        `The last backup failed (${when(AT)}): integrity check failed`);
    }
  });
});

// a failed backup's copy as the service sends it: skipped, without a folder (backup.scheduled)
const SKIPPED = { dir: null, ok: false, verified: false, skipped: true, error: "skipped: the local backup failed its integrity check" };

describe("Back up now", () => {
  it("says a failed backup as failed, with its error", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: false, error: "integrity check failed: jav.sqlite",
      dir: "store\\backups\\20261205-123000", copy: SKIPPED });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    const said = await screen.findByText("The backup failed: integrity check failed: jav.sqlite");  // the skipped copy unsaid
    expect(said.className).toBe("notice error");
    expect(screen.queryByText(/Backup done/)).toBeNull();
  });

  it("shows a failed backup as an error without a second location too (review)", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: false, error: "a source instance is missing",
      dir: "store\\backups\\20261205-123000", copy: null });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    expect((await screen.findByText("The backup failed: a source instance is missing")).className).toBe("notice error");
  });

  it("names a copy tried and failed after a failed backup, but not a copy skipped for it (review)", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: false, error: "a source instance is missing",
      dir: "store\\backups\\20261205-123000",
      copy: { dir: "N:\\Invented\\nas\\20261205-123000", ok: false, verified: false, error: "not reachable" } });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    expect(await screen.findByText("The backup failed: a source instance is missing The copy to the second location failed: "
      + "not reachable")).toBeTruthy();
  });

  it("names a failed copy to the second location after the local backup", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: true, dir: "store\\backups\\20261205-123000",
      copy: { dir: "N:\\Invented\\nas\\20261205-123000", ok: false, verified: false, error: "the second location is not reachable" } });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    const said = await screen.findByText("Backup done: store\\backups\\20261205-123000 The copy to the second location failed: "
      + "the second location is not reachable");
    expect(said.className).toBe("notice error");
  });
});
