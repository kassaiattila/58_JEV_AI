// 312 (the owner's decision of 2026-12-05): the backup card names a kind of saved answer gone and the backup still
// holding it, a backup whose saved answers cannot be read now, an old backup that could not be removed and a local
// settings file that cannot be read; a further folder left out but no longer set is not promised to the next backup,
// and the fix line promises a kept copy only where one exists. The overall budget's save says why what is left is not
// known when its status could not be read. Invented folders, backups and amounts; the service replaced by spies.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, setActor, type BackupInfo, type OverallBudget } from "./api";
import { setLanguage } from "./i18n";
import { when } from "./labels";
import { archiveOf, BackupPanel, backupState, furtherFolders, keptOf, notRemoved } from "./views/settings/BackupPanel";
import { OverallBudgetPanel } from "./views/settings/OverallBudgetPanel";

beforeEach(async () => { await setLanguage("en"); setActor("Synthetic owner"); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const AT = "2026-12-05T12:00:00";
const NOW = new Date("2026-12-05T12:30:00");
const CONFIG = { schedule: "12:00", keep: 14, copy_to: null, with_docs: true, max_age_hours: 36 };
const GONE = "D:\\Invented\\old-docs";

function info(status: Partial<NonNullable<BackupInfo["status"]>> = {}, over: Partial<BackupInfo> = {}): BackupInfo {
  return { config: CONFIG, extra_docs: [], ...over,
    status: { created_at: AT, ok: true, dir: "store\\backups\\20261205-120000", files: [], copy: null, warnings: [], ...status } };
}

describe("the backup card's state", () => {
  it("names the kinds of saved answers gone, here and at the second location", () => {
    const i = info({ answers_lost: { jev: "20261204-120000" },
      copy: { dir: "N:\\nas\\20261205-120000", ok: true, verified: true, answers_lost: { "native/jev": "20261203-120000" } } });
    expect(keptOf(i.status!).lost).toEqual([{ kind: "jev", holder: "20261204-120000", second: false },
      { kind: "native/jev", holder: "20261203-120000", second: true }]);
    expect(backupState(i, NOW)).toEqual({ level: "warn",
      text: `The backup is done (${when(AT)}), but 2 kind(s) of saved answers are gone; below is which backup still holds them.` });
  });

  it("counts one kind gone here and at the second location once (review)", () => {
    const i = info({ answers_lost: { jev: "20261204-120000" },
      copy: { dir: "N:\\nas\\x", ok: true, verified: true, answers_lost: { jev: "20261204-120000" } } });
    expect(keptOf(i.status!).lost).toHaveLength(2);  // both rows stay
    expect(backupState(i, NOW).text).toBe(
      `The backup is done (${when(AT)}), but 1 kind(s) of saved answers are gone; below is which backup still holds them.`);
  });

  it("names each kind's own archive", () => {
    expect(archiveOf("jev")).toBe("answer-cache.zip");
    expect(archiveOf("answers/openai")).toBe("answer-cache.zip");
    expect(archiveOf("native/decisions")).toBe("native-answers.zip");
  });

  it("does not promise a folder no longer set to the next backup", () => {
    const left = [{ file: "extra-docs-1.zip", folder: GONE, code: "missing" as const, detail: "the folder is missing", last_good: null }];
    expect(backupState(info({ warnings: left }, { extra_docs: [] }), NOW).text).toBe(
      `The last backup (${when(AT)}) left out 1 further folder(s); they are not set to be backed up now, so the next backup will not take them.`);
    expect(backupState(info({ warnings: left }, { extra_docs: [{ folder: GONE, ok: true, code: null, detail: null, files: 3 }] }), NOW).text).toBe(
      `The last backup (${when(AT)}) left out 1 further folder(s); the setting is right now, so the next backup will take them.`);
  });

  it("promises the next backup only the left-out folders still set (review)", () => {
    const two = [{ file: "extra-docs-1.zip", folder: GONE, code: "missing" as const, detail: "missing", last_good: null },
      { file: "extra-docs-2.zip", folder: "D:\\Invented\\fixed", code: "missing" as const, detail: "missing", last_good: null }];
    expect(backupState(info({ warnings: two }, { extra_docs: [{ folder: "D:\\Invented\\fixed", ok: true, code: null, detail: null, files: 2 }] }), NOW).text).toBe(
      `The last backup (${when(AT)}) left out 1 further folder(s); the setting is right now, so the next backup will take them.`
      + " 1 more further folder(s) it left out are no longer set to be backed up, so the next backup will not take them either.");  // 317: said too
  });

  it("warns in the headline when a backup's saved answers cannot be read now, here or at the second location (review)", () => {
    const head = (n: number) => `The backup is done (${when(AT)}), but the saved answers of ${n} backup(s) could not be read now; below is which.`;
    expect(backupState(info({ answers_unsure: ["20261202-120000"] }), NOW)).toEqual({ level: "warn", text: head(1) });
    expect(backupState(info({ answers_unsure: ["20261202-120000"],
      copy: { dir: "N:\\nas\\x", ok: true, verified: true, answers_unsure: ["20261201-120000"] } }), NOW)).toEqual({ level: "warn", text: head(2) });
  });

  it("puts gone saved answers before unreadable ones, and unreadable ones before a left-out folder (review)", () => {
    expect(backupState(info({ answers_lost: { jev: "20261204-120000" }, answers_unsure: ["20261202-120000"] }), NOW).text).toBe(
      `The backup is done (${when(AT)}), but 1 kind(s) of saved answers are gone; below is which backup still holds them.`);
    expect(backupState(info({ answers_unsure: ["20261202-120000"] }, { extra_docs: [{ folder: GONE, ok: false, code: "missing", detail: "missing", files: null }] }), NOW).text).toBe(
      `The backup is done (${when(AT)}), but the saved answers of 1 backup(s) could not be read now; below is which.`);
  });

  it("puts the gone saved answers before a left-out folder in the headline (review)", () => {
    const i = info({ answers_lost: { jev: "20261204-120000" } }, { extra_docs: [{ folder: GONE, ok: false, code: "missing", detail: "missing", files: null }] });
    expect(backupState(i, NOW).text).toBe(
      `The backup is done (${when(AT)}), but 1 kind(s) of saved answers are gone; below is which backup still holds them.`);
  });

  it("names the latest good backup as the newest copy of a folder it took whole (review)", () => {
    const took = info({ files: [{ file: "extra-docs-1.zip", bytes: 10, integrity: "ok", folder: GONE }] },
      { extra_docs: [{ folder: GONE, ok: false, code: "missing", detail: "missing", files: null }] });
    expect(furtherFolders(took)[0].lastGood).toBe("20261205-120000");
    const failedArchive = info({ files: [{ file: "jav.sqlite", bytes: 10, integrity: "ok" },
      { file: "extra-docs-1.zip", bytes: 0, integrity: "missing", folder: GONE }] },
      { extra_docs: [{ folder: GONE, ok: false, code: "missing", detail: "missing", files: null }] });
    expect(furtherFolders(failedArchive)[0].lastGood).toBeNull();  // another good archive is not this folder's copy
    const failedBackup = info({ ok: false, error: "IntegrityError: invented", files: [{ file: "extra-docs-1.zip", bytes: 10, integrity: "ok", folder: GONE }] },
      { extra_docs: [{ folder: GONE, ok: false, code: "missing", detail: "missing", files: null }] });
    expect(furtherFolders(failedBackup)[0].lastGood).toBeNull();  // a failed backup keeps no copy
  });

  it("tells a stopped backup's leftover from an old backup, and claims no cause it does not know (review)", () => {
    expect(notRemoved("20261120-120000.removing", false)).toBe("a leftover of a removal or a copy that did not finish; a later backup tries to remove it again");
    expect(notRemoved("20261120-120000.part", true)).toBe("at the second location; a leftover of a removal or a copy that did not finish, a later backup tries to remove it again");
    expect(notRemoved("20261120-120000", false)).toBe("it could not be removed (a file open in it, or it could not be looked at); a later backup tries again");
    expect(notRemoved("20261120-120000", true)).toBe("at the second location; it could not be removed (a file open in it, or it could not be looked at), a later backup tries again");
  });
});

describe("the backup card", () => {
  it("shows the gone and unreadable saved answers, the backups not removed and an unreadable settings file", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info({
      answers_lost: { "native/jev": "20261204-120000" }, answers_unsure: ["20261202-120000"], not_removed: ["20261120-120000.removing"],
      copy: { dir: "N:\\nas\\20261205-120000", ok: true, verified: true, not_removed: ["20261121-120000"] },
    }, { settings_error: "C:\\Invented\\.env: UnicodeDecodeError: invented" }));
    render(<BackupPanel />);
    expect(await screen.findByText(/The local settings file cannot be read, so the next daily backup will not start: C:\\Invented\\.env: UnicodeDecodeError: invented/)).toBeTruthy();
    const answers = screen.getByText("Saved answers").nextElementSibling as HTMLElement;
    expect(answers.textContent).toContain("native/jev — the backup 20261204-120000 still holds them and is kept from pruning; unpack its native-answers.zip into the answers' folder.");
    expect(answers.textContent).toContain("The saved answers of the backup 20261202-120000 could not be read now; it is kept from pruning while it cannot be read.");
    const stuck = screen.getByText("Not removed").nextElementSibling as HTMLElement;
    expect(within(stuck).getByText("20261120-120000.removing")).toBeTruthy();
    expect(stuck.textContent).toContain("20261121-120000 — at the second location; it could not be removed (a file open in it, or it could not be looked at), a later backup tries again");
  });

  it("says which saved answers are gone or unreadable at the second location", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info({
      copy: { dir: "N:\\nas\\20261205-120000", ok: true, verified: true, answers_lost: { jev: "20261203-120000" }, answers_unsure: ["20261201-120000"] },
    }));
    render(<BackupPanel />);
    const answers = (await screen.findByText("Saved answers")).nextElementSibling as HTMLElement;
    expect(answers.textContent).toContain("jev — at the second location, the backup 20261203-120000 still holds them and is kept from pruning; unpack its answer-cache.zip into the answers' folder.");
    expect(answers.textContent).toContain("The saved answers of the backup 20261201-120000 at the second location could not be read now; it is kept from pruning while it cannot be read.");
  });

  it("shows each row a failed backup recorded on its own, with no further folder (review)", async () => {
    const failed = (rest: object): BackupInfo => ({ config: CONFIG, extra_docs: [],
      status: { created_at: AT, ok: false, error: "IntegrityError: invented", ...rest } });
    const spy = vi.spyOn(api, "backupStatus").mockResolvedValue(failed({ answers_unsure: ["20261202-120000"] }));
    const { unmount } = render(<BackupPanel />);
    const unread = (await screen.findByText("Saved answers")).nextElementSibling as HTMLElement;
    expect(unread.textContent).toContain("Cannot be read now");
    expect(unread.textContent).toContain("The saved answers of the backup 20261202-120000 could not be read now");
    unmount();
    spy.mockResolvedValue(failed({ not_removed: ["20261120-120000"] }));
    const second = render(<BackupPanel />);
    expect(within((await screen.findByText("Not removed")).nextElementSibling as HTMLElement).getByText("20261120-120000")).toBeTruthy();
    expect(screen.queryByText("Saved answers")).toBeNull();
    second.unmount();
    spy.mockResolvedValue(failed({ answers_lost: { jev: "20261204-120000" } }));
    render(<BackupPanel />);
    expect(((await screen.findByText("Saved answers")).nextElementSibling as HTMLElement).textContent).toContain("jev — the backup 20261204-120000 still holds them");
    expect(screen.queryByText("Not removed")).toBeNull();
  });

  it("shows no answers or removal row when there is nothing to say", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info({}, { settings_error: null }));
    render(<BackupPanel />);
    await screen.findByText(`Last backup: ${when(AT)}`);
    expect(screen.queryByText(/local settings file cannot be read/)).toBeNull();
    expect(screen.queryByText("Saved answers")).toBeNull();
    expect(screen.queryByText("Not removed")).toBeNull();
  });

  it("promises a kept copy in the fix line only when every left-out folder has one (review)", async () => {
    const other = "D:\\Invented\\other";
    vi.spyOn(api, "backupStatus").mockResolvedValue(info(
      { warnings: [{ file: "extra-docs-2.zip", folder: other, code: "missing", detail: "missing", last_good: "20261201-120000" }] },
      { extra_docs: [{ folder: GONE, ok: false, code: "missing", detail: "missing", files: null }, { folder: other, ok: false, code: "missing", detail: "missing", files: null }] }));
    render(<BackupPanel />);
    expect(await screen.findByText(/Until then the backup leaves the folder out\.$/)).toBeTruthy();
    expect(screen.queryByText(/keeps its newest good copy/)).toBeNull();
    expect(screen.queryByText(/no earlier backup/)).toBeNull();
  });

  it("shows what a failed backup recorded: the saved answers gone and the backups not removed (review)", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue({ config: CONFIG, extra_docs: [],
      status: { created_at: AT, ok: false, error: "IntegrityError: invented", not_removed: ["20261120-120000"],
        copy: { dir: "N:\\nas\\x", ok: true, verified: true, answers_lost: { jev: "20261203-120000" } } } });
    render(<BackupPanel />);
    expect(await screen.findByText(/The last backup failed/)).toBeTruthy();
    expect((screen.getByText("Saved answers").nextElementSibling as HTMLElement).textContent).toContain("jev — at the second location, the backup 20261203-120000 still holds them");
    expect(within(screen.getByText("Not removed").nextElementSibling as HTMLElement).getByText("20261120-120000")).toBeTruthy();
  });

  it("says the kinds of saved answers gone after Back up now", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: true, dir: "store\\backups\\20261205-123000", copy: null,
      answers_lost: { jev: "20261204-120000" } });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    expect(await screen.findByText("Backup done: store\\backups\\20261205-123000 1 kind(s) of saved answers are gone; see below.")).toBeTruthy();
  });

  it("says the backups whose saved answers could not be read after Back up now (review)", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: true, dir: "store\\backups\\20261205-123000",
      answers_unsure: ["20261202-120000"], copy: { dir: "N:\\nas\\x", ok: true, verified: true, answers_unsure: ["20261201-120000"] } });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    expect(await screen.findByText("Backup done: store\\backups\\20261205-123000 The saved answers of 2 backup(s) could not be read now; see below.")).toBeTruthy();
  });

  it("counts one kind gone here and at the second location once after Back up now (review)", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: true, dir: "store\\backups\\20261205-123000",
      answers_lost: { jev: "20261204-120000" },
      copy: { dir: "N:\\nas\\20261205-123000", ok: true, verified: true, answers_lost: { jev: "20261204-120000" } } });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    expect(await screen.findByText("Backup done: store\\backups\\20261205-123000 1 kind(s) of saved answers are gone; see below.")).toBeTruthy();
  });

  it("counts the kinds gone at the second location after Back up now too (review)", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info());
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: AT, ok: true, dir: "store\\backups\\20261205-123000",
      answers_lost: { jev: "20261204-120000" },
      copy: { dir: "N:\\nas\\20261205-123000", ok: true, verified: true, answers_lost: { "native/jev": "20261203-120000" } } });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Back up now" }));
    expect(await screen.findByText("Backup done: store\\backups\\20261205-123000 2 kind(s) of saved answers are gone; see below.")).toBeTruthy();
  });
});

function budget(over: Partial<OverallBudget> = {}): OverallBudget {
  return { budget: "openai", label: "OpenAI", total_usd: "20", version: 2, spent_here_usd: "5.5", spent_elsewhere_usd: "1.5",
    corrections_usd: "0.25", held_usd: "0.25", reserved_for_runs_usd: "0", left_usd: "12.5", history: [], corrections: [], ...over };
}

describe("the overall budget's save", () => {
  it("says the total saved and why what is left cannot be read now", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    vi.spyOn(api, "setOverallBudget").mockResolvedValue({ budget: budget({ total_usd: "12", left_usd: null, version: 3,
      status_error: "OperationalError: database is locked" }) });
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Change or correct" }));
    const form = await screen.findByRole("form", { name: "Set the OpenAI overall budget" });
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "12" } });
    fireEvent.change(within(form).getByLabelText("Why it changes"), { target: { value: "raised by the owner" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Save" }).at(-1)!);
    const said = await screen.findByText("Saved: the overall budget is 12.00 USD; what is left cannot be read now (OperationalError: database is locked).");
    expect(said.className).toContain("notice warn");
  });

  it("keeps a plain save's line quiet (review)", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    vi.spyOn(api, "setOverallBudget").mockResolvedValue({ budget: budget({ total_usd: "12", left_usd: "4.5", version: 3 }) });
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Change or correct" }));
    const form = await screen.findByRole("form", { name: "Set the OpenAI overall budget" });
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "12" } });
    fireEvent.change(within(form).getByLabelText("Why it changes"), { target: { value: "raised by the owner" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Save" }).at(-1)!);
    const said = await screen.findByText("Saved: the overall budget is 12.00 USD, 4.50 USD is left.");
    expect(said.className).toBe("muted small");
  });

  it("says a correction recorded and why what is left cannot be read now", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    const fix = vi.spyOn(api, "correctOverallBudget").mockResolvedValue(
      { budget: { budget: "openai", label: "OpenAI", left_usd: null, status_error: "OperationalError: database is locked" } as OverallBudget });
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Change or correct" }));
    const form = await screen.findByRole("form", { name: "Correct what is spent on OpenAI" });
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "0.5" } });
    fireEvent.change(within(form).getByLabelText("Why"), { target: { value: "a deleted copy" } });
    fireEvent.click(within(form).getByRole("button", { name: "Record the correction" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Record the correction" }).at(-1)!);
    await waitFor(() => expect(fix).toHaveBeenCalled());
    expect(await screen.findByText("Correction recorded; what is left cannot be read now (OperationalError: database is locked).")).toBeTruthy();
  });
});
