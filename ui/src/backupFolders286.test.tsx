// 286 (the owner's request of 2026-12-01): a further backup folder the backup leaves out (a wrongly typed path, say) is
// a warning on the backup card, with its reason in plain words, where its newest good copy is kept and how to fix it;
// the service's check of the local settings shows it before the next backup too. Invented folders; the expected texts
// come from the Hungarian dictionary (the default display language) through `t`.
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type BackupInfo, type FolderCheck } from "./api";
import { setLanguage, t } from "./i18n";
import { when } from "./labels";
import { BackupPanel, backupState, furtherFolders, problemText } from "./views/settings/BackupPanel";

beforeEach(async () => { await setLanguage("hu"); });
afterEach(() => vi.restoreAllMocks());

const CONFIG = { schedule: "12:00", keep: 14, copy_to: null, with_docs: true, max_age_hours: 36 };
const NOW = new Date("2026-12-02T12:30:00");
const AT = "2026-12-02T12:00:00";
const GONE = "D:\\Invented\\plugin\\docs\\internl";
const GOOD = "D:\\Invented\\other";
const WARNING = { file: "extra-docs-1.zip", folder: GONE, code: "missing" as const, detail: "the folder is missing", last_good: "20261201-120004" };
const FIX = "To fix it, correct the {{key}} line in the local settings file (.env): each folder must exist and be readable whole, the folders separated by a semicolon (;). Check it at once, without a restart, with {{cmd}}. Until then the backup leaves the folder out and keeps its newest good copy.";
const check = (folder: string, ok: boolean, files: number | null = null): FolderCheck =>
  ({ folder, ok, code: ok ? null : "missing", detail: ok ? null : "the folder is missing", files });
const info = (warnings: typeof WARNING[], extra_docs?: FolderCheck[]): BackupInfo => ({
  config: CONFIG, extra_docs,
  status: { created_at: AT, ok: true, dir: "store\\backups\\20261202-120000", files: [], copy: null, warnings },
});
const fixLine = () => screen.queryByText((_, el) => el?.tagName === "P" && (el.textContent ?? "").startsWith(t(FIX).split("{{key}}")[0]));

describe("286 further backup folders", () => {
  it("the card's level: left out and still wrong, left out but fixed, about to be left out, all fine", () => {
    expect(backupState(info([WARNING], [check(GONE, false), check(GOOD, true, 3)]), NOW)).toEqual({ level: "warn",
      text: t("The backup is done ({{when}}), but it left out {{n}} further folder(s); below is how to fix it.", { when: when(AT), n: 1 }) });
    expect(backupState(info([WARNING], [check(GONE, true, 2)]), NOW)).toEqual({ level: "warn",
      text: t("The last backup ({{when}}) left out {{n}} further folder(s); the setting is right now, so the next backup will take them.", { when: when(AT), n: 1 }) });
    expect(backupState(info([], [check(GONE, false), check(GOOD, false)]), NOW)).toEqual({ level: "warn",
      text: t("The last backup is fine ({{when}}), but the next one will leave out {{n}} further folder(s); below is how to fix it.", { when: when(AT), n: 2 }) });
    expect(backupState(info([], [check(GOOD, true, 3)]), NOW)).toEqual({ level: "ok", text: t("Last backup: {{when}}", { when: when(AT) }) });
    expect(backupState(info([]), NOW).level).toBe("ok"); // an older service: no check, no warnings
  });

  it("a failed backup, a too old one and a failed copy still come before a left-out folder", () => {
    const failed = info([WARNING], [check(GONE, false)]);
    failed.status = { ...failed.status!, ok: false, error: "jav.sqlite: broken" };
    expect(backupState(failed, NOW).level).toBe("error");
    expect(backupState(info([WARNING], [check(GONE, false)]), new Date("2026-12-04T12:00:00")).text).toBe(
      t("The last successful backup was made {{hours}} hours ago; the daily backup is probably not running.", { hours: 48 }));
    const copy = info([WARNING], [check(GONE, false)]);
    copy.status = { ...copy.status!, copy: { dir: "\\\\nas\\x", ok: false, verified: false, error: "OSError: away" } };
    expect(backupState(copy, NOW).text).toBe(
      t("The local backup is fine ({{when}}), but the copy to the second location failed: {{error}}", { when: when(AT), error: "OSError: away" }));
  });

  it("the folders come from the check, with the newest good copy of a left-out one; without it, from the warnings", () => {
    expect(furtherFolders(info([WARNING], [check(GONE, false), check(GOOD, true, 3)]))).toEqual([
      { folder: GONE, ok: false, code: "missing", files: null, lastGood: "20261201-120004" },
      { folder: GOOD, ok: true, code: null, files: 3, lastGood: null },
    ]);
    expect(furtherFolders(info([WARNING], [check(GONE, true, 2)]))[0].lastGood).toBeNull(); // fixed: nothing to say
    expect(furtherFolders(info([WARNING]))).toEqual([{ folder: GONE, ok: false, code: "missing", files: null, lastGood: "20261201-120004" }]);
    expect(furtherFolders({ config: CONFIG, status: null, extra_docs: [] })).toEqual([]);
  });

  it("each problem is said in plain words", () => {
    expect(problemText("missing")).toBe(t("the folder does not exist; check the path for a typo"));
    expect(problemText("not_a_folder")).toBe(t("this is a file, not a folder"));
    expect(problemText("holds_backups")).toBe(t("it holds the backups themselves, so each backup would swallow the earlier ones"));
    expect(problemText("linked")).toBe(t("it holds a linked sub-folder, which the backup does not follow"));
    expect(problemText("unreadable")).toBe(t("part of it cannot be read (a permission, or a file in use)"));
    expect(problemText("missing")).not.toBe("the folder does not exist; check the path for a typo"); // the Hungarian is shown
  });

  it("the card lists each folder and says how to fix a wrong one", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([WARNING], [check(GONE, false), check(GOOD, true, 3)]));
    render(<BackupPanel />);
    const row = (await screen.findByText(t("Further folders"))).nextElementSibling as HTMLElement;
    const kept = t("its newest good copy is kept in the backup {{dir}}.", { dir: "20261201-120004" });
    expect(row.textContent).toContain(`${t("Left out")} ${GONE} — ${problemText("missing")}; ${kept}`);
    expect(row.textContent).toContain(`${t("OK")} ${GOOD} — ${t("{{n}} files", { n: 3 })}`);
    expect(within(row).getAllByText(new RegExp(`^(${t("Left out")}|${t("OK")})$`))).toHaveLength(2);
    expect(fixLine()?.textContent).toBe(t(FIX, { key: "JAV_BACKUP_EXTRA_DOCS", cmd: "python -m jav.cli backup --check" }));
    expect(screen.getByRole("status").className).toBe("notice"); // the page's warning: a grey box with its chip
    expect(within(screen.getByRole("status")).getByText(t("Attention"))).toBeTruthy();
  });

  it("without a wrong folder there is no fix line", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([], [check(GOOD, true, 3)]));
    render(<BackupPanel />);
    const row = (await screen.findByText(t("Further folders"))).nextElementSibling as HTMLElement;
    expect(row.textContent).toBe(`${t("OK")} ${GOOD} — ${t("{{n}} files", { n: 3 })}`);
    expect(fixLine()).toBeNull();
  });

  it("without any further folder the row says none is set", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([], []));
    render(<BackupPanel />);
    expect(((await screen.findByText(t("Further folders"))).nextElementSibling as HTMLElement).textContent).toBe(t("none set"));
    expect(fixLine()).toBeNull();
  });

  it("before any backup a wrong folder is shown already", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue({ config: CONFIG, status: null, extra_docs: [check(GONE, false)] });
    render(<BackupPanel />);
    expect(await screen.findByText(t("No backup has been made yet."))).toBeTruthy();
    expect(screen.getByText(t("Further folders"))).toBeTruthy();
    expect(fixLine()).not.toBeNull();
    expect(screen.queryByText(t("Local backup"))).toBeNull(); // no backup to describe
  });

  it("Back up now says a left-out folder as a warning, not an error", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([], [check(GONE, false)]));
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: "2026-12-02T12:31:00", ok: true, dir: "store\\backups\\new", copy: null, warnings: [WARNING] });
    render(<BackupPanel />);
    await screen.findByText(t("Further folders"));
    await userEvent.click(screen.getByRole("button", { name: t("Back up now") }));
    const said = await screen.findByText(`${t("Backup done: {{dir}}", { dir: "store\\backups\\new" })} ${t("{{n}} further folder(s) were left out.", { n: 1 })}`);
    expect(said.className).toBe("notice"); // not the error box
  });
});
