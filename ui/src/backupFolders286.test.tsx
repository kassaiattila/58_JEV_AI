// 286 (the owner's request of 2026-12-01): a further backup folder the backup leaves out (a wrongly typed path, say) is
// a warning on the backup card, with its reason in plain words, where its newest good copy is kept and how to fix it;
// the service's check of the local settings shows it before the next backup too. Invented folders.
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type BackupInfo, type FolderCheck } from "./api";
import { BackupPanel, backupState, furtherFolders, problemText } from "./views/settings/BackupPanel";

afterEach(() => vi.restoreAllMocks());

const CONFIG = { schedule: "12:00", keep: 14, copy_to: null, with_docs: true, max_age_hours: 36 };
const NOW = new Date("2026-12-02T12:30:00");
const GONE = "D:\\Invented\\plugin\\docs\\internl";
const GOOD = "D:\\Invented\\other";
const WARNING = { file: "extra-docs-1.zip", folder: GONE, code: "missing" as const, detail: "the folder is missing", last_good: "20261201-120004" };
const check = (folder: string, ok: boolean, files: number | null = null): FolderCheck =>
  ({ folder, ok, code: ok ? null : "missing", detail: ok ? null : "the folder is missing", files });
const info = (warnings: typeof WARNING[], extra_docs?: FolderCheck[]): BackupInfo => ({
  config: CONFIG, extra_docs,
  status: { created_at: "2026-12-02T12:00:00", ok: true, dir: "store\\backups\\20261202-120000", files: [], copy: null, warnings },
});

describe("286 further backup folders", () => {
  it("the card's level: left out and still wrong, left out but fixed, about to be left out, all fine", () => {
    const leftOut = backupState(info([WARNING], [check(GONE, false), check(GOOD, true, 3)]), NOW);
    expect(leftOut.level).toBe("warn");
    expect(leftOut.text).toMatch(/^A mentés elkészült \(.+\), de 1 további mappát kihagyott; lent látod, hogyan javítható\.$/);
    const fixed = backupState(info([WARNING], [check(GONE, true, 2)]), NOW);
    expect(fixed.level).toBe("warn");
    expect(fixed.text).toMatch(/a beállítás már jó, a következő mentés elviszi\.$/);
    const next = backupState(info([], [check(GONE, false), check(GOOD, false)]), NOW);
    expect(next.text).toMatch(/de a következő 2 további mappát ki fog hagyni/);
    expect(backupState(info([], [check(GOOD, true, 3)]), NOW)).toEqual({ level: "ok", text: expect.stringMatching(/^Legutóbbi mentés:/) });
    expect(backupState(info([]), NOW).level).toBe("ok"); // an older service: no check, no warnings
  });

  it("a failed backup, a too old one and a failed copy still come before a left-out folder", () => {
    const failed = info([WARNING], [check(GONE, false)]);
    failed.status = { ...failed.status!, ok: false, error: "jav.sqlite: broken" };
    expect(backupState(failed, NOW).level).toBe("error");
    expect(backupState(info([WARNING], [check(GONE, false)]), new Date("2026-12-04T12:00:00")).text).toMatch(/órája/);
    const copy = info([WARNING], [check(GONE, false)]);
    copy.status = { ...copy.status!, copy: { dir: "\\\\nas\\x", ok: false, verified: false, error: "OSError: away" } };
    expect(backupState(copy, NOW).text).toMatch(/másolat a második helyre nem sikerült/);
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
    expect(problemText("missing")).toBe("a mappa nem létezik; nézd meg, nincs-e elírás az útvonalban");
    expect(problemText("not_a_folder")).toBe("ez egy fájl, nem mappa");
    expect(problemText("holds_backups")).toMatch(/^magukat a mentéseket tartalmazza/);
    expect(problemText("linked")).toMatch(/^hivatkozott almappát tartalmaz/);
    expect(problemText("unreadable")).toMatch(/^egy része nem olvasható/);
  });

  it("the card lists each folder and says how to fix a wrong one", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([WARNING], [check(GONE, false), check(GOOD, true, 3)]));
    render(<BackupPanel />);
    const row = (await screen.findByText("További mappák")).nextElementSibling as HTMLElement;
    expect(row.textContent).toContain(`Kimaradt ${GONE} — a mappa nem létezik; nézd meg, nincs-e elírás az útvonalban; a legutóbbi jó másolata megmarad a(z) 20261201-120004 mentésben.`);
    expect(row.textContent).toContain(`Rendben ${GOOD} — 3 fájl`);
    expect(within(row).getAllByText(/^(Kimaradt|Rendben)$/)).toHaveLength(2);
    const fix = screen.getByText(/^Javítás:/);
    expect(fix.textContent).toBe("Javítás: a helyi beállítások fájljában (.env) írd át a JAV_BACKUP_EXTRA_DOCS sort: minden mappa létezzen és egészében olvasható legyen, a mappákat pontosvessző (;) választja el. Újraindítás nélkül, azonnal ellenőrizheted: python -m jav.cli backup --check. Addig a mentés kihagyja a mappát, és megtartja a legutóbbi jó másolatát.");
    expect(screen.getByRole("status").className).toBe("notice"); // the page's warning: a grey box with its chip
    expect(within(screen.getByRole("status")).getByText("Figyelem")).toBeTruthy();
  });

  it("without a wrong folder there is no fix line", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([], [check(GOOD, true, 3)]));
    render(<BackupPanel />);
    expect(((await screen.findByText("További mappák")).nextElementSibling as HTMLElement).textContent).toBe(`Rendben ${GOOD} — 3 fájl`);
    expect(screen.queryByText(/^Javítás:/)).toBeNull();
  });

  it("without any further folder the row says none is set", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([], []));
    render(<BackupPanel />);
    expect(((await screen.findByText("További mappák")).nextElementSibling as HTMLElement).textContent).toBe("nincs beállítva");
    expect(screen.queryByText(/^Javítás:/)).toBeNull();
  });

  it("before any backup a wrong folder is shown already", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue({ config: CONFIG, status: null, extra_docs: [check(GONE, false)] });
    render(<BackupPanel />);
    expect(await screen.findByText("Még nem készült mentés.")).toBeTruthy();
    expect(screen.getByText("További mappák")).toBeTruthy();
    expect(screen.getByText(/^Javítás:/)).toBeTruthy();
    expect(screen.queryByText("Helyi mentés")).toBeNull(); // no backup to describe
  });

  it("Back up now says a left-out folder as a warning, not an error", async () => {
    vi.spyOn(api, "backupStatus").mockResolvedValue(info([], [check(GONE, false)]));
    vi.spyOn(api, "backupNow").mockResolvedValue({ created_at: "2026-12-02T12:31:00", ok: true, dir: "store\\backups\\new", copy: null, warnings: [WARNING] });
    render(<BackupPanel />);
    await screen.findByText("További mappák");
    await userEvent.click(screen.getByRole("button", { name: "Mentés most" }));
    const said = await screen.findByText("Mentés kész: store\\backups\\new 1 további mappa kimaradt.");
    expect(said.className).toBe("notice"); // not the error box
  });
});
