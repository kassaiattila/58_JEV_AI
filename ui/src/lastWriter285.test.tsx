// 285 (S3, the last writer no longer wins): a batch's own settings, the user list and the work folders are saved with
// the version the page read; when someone changed them meanwhile, nothing is written, the page reloads and says so with
// the existing message, and what the person typed stays. Synthetic data, a mocked service.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, setActor, type WatchedFolder, type WorkpackageView } from "./api";
import { setLanguage } from "./i18n";
import hungarian from "./i18n/hu-native.json";
import { WorkpackageActions } from "./views/WorkpackageActions";
import { OwnerPicker, PackageControls } from "./views/WorkpackageDetail";
import { FoldersPanel } from "./views/settings/FoldersPanel";
import { UsersPanel } from "./views/settings/UsersPanel";

const hu = hungarian as Record<string, string>;
const PACKAGE_CHANGED = hu["Someone changed the package meanwhile; it has been reloaded."];
const SETTINGS_CHANGED = hu["Someone else changed the settings meanwhile. We refreshed them; your choices are kept, save again."];
const VERSION = "0123456789abcdef";
const conflict = () => new ApiError(409, "revision_conflict", "changed meanwhile");

beforeEach(async () => { await setLanguage("hu"); setActor("Minta Anna"); sessionStorage.clear(); window.location.hash = ""; });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function view(): WorkpackageView {
  return {
    workpackage: {
      id: "wp-1", name: "Szintetikus k\u00f6teg", source_kind: "manual", source_ref: null, revision: 2, meta_revision: 4,
      status: "open", created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z", owner: null,
      items: [{ item_id: "a", kind: "document", source_path: "C:/x/a.pdf", sha256: "a", added_revision: 1 }], assignment: null,
    },
    readiness: { workpackage_id: "wp-1", ready: true, blockers: [], warnings: [], counts: { items: 1 }, budget: {}, assignment_revision: 0,
      input_hash: "0123456789abcdef" },
    next: { code: "start", label: "", stage: "process" }, last_run: null, runs: 0,
  };
}

async function rename(name: string) {
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
  await user.click(screen.getByRole("button", { name: hu["Rename"] }));
  const input = screen.getByLabelText(hu["New name"]);
  await user.clear(input);
  await user.type(input, name);
  await user.click(screen.getByRole("button", { name: hu["Save"] }));
}

describe("a batch's own settings", () => {
  it("are renamed against the version read; a change made meanwhile reloads the page with the existing message", async () => {
    const renamed = vi.spyOn(api, "renameWorkpackage").mockRejectedValue(conflict());
    const changed = vi.fn();
    render(<WorkpackageActions view={view()} onChanged={changed} />);
    await rename("\u00daj n\u00e9v");
    expect(renamed).toHaveBeenCalledWith("wp-1", "\u00daj n\u00e9v", 4);
    expect((await screen.findByRole("alert")).textContent).toBe(PACKAGE_CHANGED);
    expect(changed).toHaveBeenCalledTimes(1);
    expect((screen.getByLabelText(hu["New name"]) as HTMLInputElement).value).toBe("\u00daj n\u00e9v");  // what was typed stays
  });

  it("show any other refusal as it is, without reloading", async () => {
    vi.spyOn(api, "renameWorkpackage").mockRejectedValue(new ApiError(422, "invalid", "a synthetic refusal"));
    const changed = vi.fn();
    render(<WorkpackageActions view={view()} onChanged={changed} />);
    await rename("x");
    expect((await screen.findByRole("alert")).textContent).toBe("a synthetic refusal");
    expect(changed).not.toHaveBeenCalled();
  });

  it("are hidden and shown again against the version read", async () => {
    const hidden = vi.spyOn(api, "archiveWorkpackage").mockResolvedValue(view());
    const shown = vi.spyOn(api, "restoreWorkpackage").mockResolvedValue(view());
    const user = userEvent.setup();
    const first = render(<WorkpackageActions view={view()} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Hide from the list"] }));
    expect(hidden).toHaveBeenCalledWith("wp-1", 4);
    first.unmount();
    const archived = view();
    archived.workpackage = { ...archived.workpackage, status: "archived", meta_revision: 5 };
    render(<WorkpackageActions view={archived} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Show in the list again"] }));
    expect(shown).toHaveBeenCalledWith("wp-1", 5);
  });

  it("are given a scope and have it taken away against the version read", async () => {
    vi.spyOn(api, "ownParties").mockResolvedValue({ parties: [] });
    vi.spyOn(api, "packageRoles").mockResolvedValue({ roles: [] });
    const given = vi.spyOn(api, "setPackageScope").mockResolvedValue(view());
    const cleared = vi.spyOn(api, "clearPackageScope").mockResolvedValue(view());
    const scoped = view();
    scoped.scope = { party_id: null, party: null, period_start: "2026-01-01", period_end: "2026-01-31", role: null, role_title: null,
      from: "own" };
    const user = userEvent.setup();
    render(<WorkpackageActions view={scoped} onChanged={vi.fn()} />);
    const open = async () => {
      await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
      await user.click(screen.getByRole("button", { name: hu["Party, period and role\u2026"] }));
    };
    await open();
    await user.click(screen.getByRole("button", { name: hu["Save"] }));
    expect(given).toHaveBeenCalledWith("wp-1", { party_id: null, period_start: "2026-01-01", period_end: "2026-01-31", role: null }, 4);
    await open();
    await user.click(screen.getByRole("button", { name: hu["Remove the package's own scope"] }));
    expect(cleared).toHaveBeenCalledWith("wp-1", 4);
  });

  it("get an owner against the version read; a change made meanwhile reloads the page", async () => {
    vi.spyOn(api, "users").mockResolvedValue({ users: ["Minta Anna"], version: VERSION });
    const owner = vi.spyOn(api, "setOwner").mockRejectedValue(conflict());
    const changed = vi.fn();
    render(<OwnerPicker view={view()} onChanged={changed} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: new RegExp(hu["Assignee"]) }));
    await user.click(await screen.findByRole("option", { name: "Minta Anna" }));
    expect(owner).toHaveBeenCalledWith("wp-1", "Minta Anna", 4);
    expect((await screen.findByRole("alert")).textContent).toBe(PACKAGE_CHANGED);
    expect(changed).toHaveBeenCalledTimes(1);
  });
});

describe("the settings lists", () => {
  it("the user list is saved against its version; a change made meanwhile reloads it and keeps the typed name", async () => {
    const users = vi.spyOn(api, "users").mockResolvedValue({ users: ["Minta Anna"], version: VERSION });
    const save = vi.spyOn(api, "saveUsers").mockRejectedValue(conflict());
    const user = userEvent.setup();
    render(<UsersPanel item="new" />);
    await user.type(await screen.findByLabelText(hu["New name"]), "Teszt Elek");
    await waitFor(() => expect((screen.getByRole("button", { name: hu["Add entry"] }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole("button", { name: hu["Add entry"] }));
    expect(save).toHaveBeenLastCalledWith(["Minta Anna", "Teszt Elek"], VERSION);
    expect((await screen.findByRole("alert")).textContent).toBe(SETTINGS_CHANGED);
    await waitFor(() => expect(users).toHaveBeenCalledTimes(2));  // reloaded
    expect((screen.getByLabelText(hu["New name"]) as HTMLInputElement).value).toBe("Teszt Elek");
  });

  it("the work folders are saved against their version; a change made meanwhile reloads them and keeps the page's changes", async () => {
    const A: WatchedFolder = { id: "wf-0000000001", name: "Incoming", path: "D:\\Synthetic\\in", enabled: true, recursive: false,
      batch_mode: "folder", recipe_id: null, params: {}, interval_min: 15 };
    const folders = vi.spyOn(api, "folders").mockResolvedValue({ folders: [A], roots: [], version: VERSION });
    const save = vi.spyOn(api, "saveFolders").mockRejectedValue(conflict());
    render(<FoldersPanel item="wf-0000000001" />);
    const sheet = await screen.findByRole("region", { name: "Incoming" });
    fireEvent.click(within(sheet).getByRole("checkbox", { name: hu["Include subfolders"] }));
    fireEvent.click(within(sheet).getByRole("button", { name: hu["Save"] }));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith([{ ...A, recursive: true }], VERSION));
    expect((await within(sheet).findByRole("alert")).textContent).toBe(SETTINGS_CHANGED);
    await waitFor(() => expect(folders).toHaveBeenCalledTimes(2));  // reloaded
    expect((within(sheet).getByRole("checkbox", { name: hu["Include subfolders"] }) as HTMLInputElement).checked).toBe(true);
  });
});

const FOLDER: WatchedFolder = { id: "wf-0000000001", name: "Incoming", path: "D:/Synthetic/in", enabled: true, recursive: false,
  batch_mode: "folder", recipe_id: null, params: {}, interval_min: 15 };

describe("saving again after a conflict, and right after an own save", () => {
  it("a work folder saved again keeps what someone else changed on it meanwhile, with the person's own change", async () => {
    const theirs = { ...FOLDER, interval_min: 60 };
    const folders = vi.spyOn(api, "folders").mockResolvedValueOnce({ folders: [FOLDER], roots: [], version: VERSION })
      .mockResolvedValue({ folders: [theirs], roots: [], version: "fedcba9876543210" });
    const save = vi.spyOn(api, "saveFolders").mockRejectedValueOnce(conflict())
      .mockResolvedValue({ folders: [{ ...theirs, recursive: true }], roots: [], version: "1111111111111111" });
    render(<FoldersPanel item="wf-0000000001" />);
    const sheet = await screen.findByRole("region", { name: "Incoming" });
    fireEvent.click(within(sheet).getByRole("checkbox", { name: hu["Include subfolders"] }));
    fireEvent.click(within(sheet).getByRole("checkbox", { name: hu["Active (state)"] }));  // two changes of the person's
    fireEvent.click(within(sheet).getByRole("button", { name: hu["Save"] }));
    await within(sheet).findByRole("alert");
    await waitFor(() => expect(folders).toHaveBeenCalledTimes(2));
    fireEvent.click(within(sheet).getByRole("button", { name: hu["Save"] }));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith([{ ...theirs, recursive: true, enabled: false }], "fedcba9876543210"));
  });

  it("a work folder saved right after an own save is sent with the version that save returned", async () => {
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [FOLDER], roots: [], version: VERSION });
    const save = vi.spyOn(api, "saveFolders").mockResolvedValue({ folders: [{ ...FOLDER, recursive: true }], roots: [],
      version: "2222222222222222" });
    render(<FoldersPanel item="wf-0000000001" />);
    const sheet = await screen.findByRole("region", { name: "Incoming" });
    const box = () => within(sheet).getByRole("checkbox", { name: hu["Include subfolders"] }) as HTMLInputElement;
    fireEvent.click(box());
    fireEvent.click(within(sheet).getByRole("button", { name: hu["Save"] }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(box().checked).toBe(true));  // the saved folder, not the stale one read first
    fireEvent.click(box());
    fireEvent.click(within(sheet).getByRole("button", { name: hu["Save"] }));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith([FOLDER], "2222222222222222"));
  });

  it("the scope form after a conflict follows what someone else changed and keeps what the person changed", async () => {
    vi.spyOn(api, "ownParties").mockResolvedValue({ parties: [{ id: "pa-1", name: "Synthetic Ltd" }] });
    vi.spyOn(api, "packageRoles").mockResolvedValue({ roles: [] });
    const given = vi.spyOn(api, "setPackageScope").mockRejectedValueOnce(conflict()).mockResolvedValue(view());
    const own = { party_id: null, party: null, period_start: "2026-01-01", period_end: "2026-01-31", role: null, role_title: null,
      from: "own" };
    const mine = view();
    mine.scope = own;
    const user = userEvent.setup();
    const shown = render(<WorkpackageActions view={mine} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Party, period and role\u2026"] }));
    fireEvent.change(screen.getByLabelText(hu["to"]), { target: { value: "2026-02-28" } });
    await user.click(screen.getByRole("button", { name: hu["Save"] }));
    expect((await screen.findByRole("alert")).textContent).toBe(PACKAGE_CHANGED);
    const theirs = view();
    theirs.workpackage = { ...theirs.workpackage, meta_revision: 6 };
    theirs.scope = { ...own, party_id: "pa-1", party: "Synthetic Ltd" };
    shown.rerender(<WorkpackageActions view={theirs} onChanged={vi.fn()} />);  // the page reloaded
    await user.click(screen.getByRole("button", { name: hu["Save"] }));
    expect(given).toHaveBeenLastCalledWith("wp-1", { party_id: "pa-1", period_start: "2026-01-01", period_end: "2026-02-28", role: null }, 6);
  });

  it("a batch hidden right after a rename is sent with the version the rename returned", async () => {
    const answered = view();
    answered.workpackage = { ...answered.workpackage, meta_revision: 5 };
    vi.spyOn(api, "renameWorkpackage").mockResolvedValue(answered);
    const hidden = vi.spyOn(api, "archiveWorkpackage").mockResolvedValue(answered);
    render(<WorkpackageActions view={view()} onChanged={vi.fn()} />);  // the page has not reloaded yet
    await rename("Renamed");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Hide from the list"] }));
    expect(hidden).toHaveBeenCalledWith("wp-1", 5);
  });

  it("a reload bringing someone else's newer version wins over the one the own change returned", async () => {
    const answered = view();
    answered.workpackage = { ...answered.workpackage, meta_revision: 5 };
    vi.spyOn(api, "renameWorkpackage").mockResolvedValue(answered);
    const hidden = vi.spyOn(api, "archiveWorkpackage").mockResolvedValue(answered);
    const shown = render(<WorkpackageActions view={view()} onChanged={vi.fn()} />);
    await rename("Renamed");
    const later = view();
    later.workpackage = { ...later.workpackage, meta_revision: 7 };  // reloaded after someone else's change
    shown.rerender(<WorkpackageActions view={later} onChanged={vi.fn()} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Hide from the list"] }));
    expect(hidden).toHaveBeenCalledWith("wp-1", 7);
  });

  it("the owner picker too takes a reload's newer version over the one its own change returned", async () => {
    vi.spyOn(api, "users").mockResolvedValue({ users: ["Minta Anna", "Teszt Elek"], version: VERSION });
    const answered = view();
    answered.workpackage = { ...answered.workpackage, meta_revision: 5 };
    const owner = vi.spyOn(api, "setOwner").mockResolvedValue(answered);
    const shown = render(<OwnerPicker view={view()} onChanged={vi.fn()} />);
    const user = userEvent.setup();
    const pick = async (name: string) => {
      await user.click(await screen.findByRole("button", { name: new RegExp(hu["Assignee"]) }));
      await user.click(await screen.findByRole("option", { name }));
    };
    await pick("Minta Anna");
    const later = view();
    later.workpackage = { ...later.workpackage, meta_revision: 7 };
    shown.rerender(<OwnerPicker view={later} onChanged={vi.fn()} />);
    await pick("Teszt Elek");
    expect(owner).toHaveBeenLastCalledWith("wp-1", "Teszt Elek", 7);
  });

  it("an owner picked right after a rename in the menu beside it is sent with the version the rename returned", async () => {
    vi.spyOn(api, "users").mockResolvedValue({ users: ["Minta Anna"], version: VERSION });
    const answered = view();
    answered.workpackage = { ...answered.workpackage, meta_revision: 5 };
    vi.spyOn(api, "renameWorkpackage").mockResolvedValue(answered);
    const owner = vi.spyOn(api, "setOwner").mockResolvedValue(answered);
    render(<PackageControls view={view()} onChanged={vi.fn()} />);  // the page has not reloaded yet
    await rename("Renamed");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: new RegExp(hu["Assignee"]) }));
    await user.click(await screen.findByRole("option", { name: "Minta Anna" }));
    expect(owner).toHaveBeenCalledWith("wp-1", "Minta Anna", 5);
  });

  it("any other refusal is shown as it is, without reloading, by the owner picker and both lists", async () => {
    const refusal = () => new ApiError(422, "invalid", "a synthetic refusal");
    const users = vi.spyOn(api, "users").mockResolvedValue({ users: ["Minta Anna"], version: VERSION });
    vi.spyOn(api, "setOwner").mockRejectedValue(refusal());
    const changed = vi.fn();
    const picker = render(<OwnerPicker view={view()} onChanged={changed} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: new RegExp(hu["Assignee"]) }));
    await user.click(await screen.findByRole("option", { name: "Minta Anna" }));
    expect((await screen.findByRole("alert")).textContent).toBe("a synthetic refusal");
    expect(changed).not.toHaveBeenCalled();
    picker.unmount();
    users.mockClear();
    vi.spyOn(api, "saveUsers").mockRejectedValue(refusal());
    const list = render(<UsersPanel item="new" />);
    await user.type(await screen.findByLabelText(hu["New name"]), "Teszt Elek");
    await waitFor(() => expect((screen.getByRole("button", { name: hu["Add entry"] }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole("button", { name: hu["Add entry"] }));
    expect((await screen.findByRole("alert")).textContent).toBe("a synthetic refusal");
    expect(users).toHaveBeenCalledTimes(1);  // not reloaded
    list.unmount();
    const folders = vi.spyOn(api, "folders").mockResolvedValue({ folders: [FOLDER], roots: [], version: VERSION });
    vi.spyOn(api, "saveFolders").mockRejectedValue(new ApiError(403, "forbidden_path", "outside"));
    render(<FoldersPanel item="wf-0000000001" />);
    const sheet = await screen.findByRole("region", { name: "Incoming" });
    fireEvent.click(within(sheet).getByRole("checkbox", { name: hu["Include subfolders"] }));
    fireEvent.click(within(sheet).getByRole("button", { name: hu["Save"] }));
    expect((await within(sheet).findByRole("alert")).textContent).toBe(hu["A path is outside the allowed locations (listed below)."]);
    expect(folders).toHaveBeenCalledTimes(1);  // not reloaded
  });

  it("a refusal of another kind with the same status is shown as it is, without reloading", async () => {
    // a batch that got a run meanwhile cannot be deleted: a 409 too, but not a version conflict
    const refused = vi.spyOn(api, "deleteWorkpackage").mockRejectedValue(new ApiError(409, "not_ready", "a synthetic not-ready refusal"));
    const changed = vi.fn();
    render(<WorkpackageActions view={view()} onChanged={changed} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Delete permanently\u2026"] }));
    await user.click(screen.getByRole("button", { name: hu["Delete permanently"] }));
    expect(refused).toHaveBeenCalledWith("wp-1", 2, 4);
    expect((await screen.findByRole("alert")).textContent).toBe("a synthetic not-ready refusal");
    expect(changed).not.toHaveBeenCalled();
  });

  it("a work folder's page counts a change taken back as no change", async () => {
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [FOLDER], roots: [], version: VERSION });
    render(<FoldersPanel item="wf-0000000001" />);
    await screen.findByRole("region", { name: "Incoming" });
    const check = () => screen.getByRole("button", { name: hu["Check now"] }) as HTMLButtonElement;
    const box = () => screen.getByRole("checkbox", { name: hu["Include subfolders"] });
    expect(check().disabled).toBe(false);
    fireEvent.click(box());
    expect(check().disabled).toBe(true);  // unsaved: save first
    fireEvent.click(box());
    expect(check().disabled).toBe(false);  // taken back: nothing to save
  });

  it("an owner picked right after another is sent with the version the first change returned", async () => {
    vi.spyOn(api, "users").mockResolvedValue({ users: ["Minta Anna", "Teszt Elek"], version: VERSION });
    const answered = view();
    answered.workpackage = { ...answered.workpackage, meta_revision: 5 };
    const owner = vi.spyOn(api, "setOwner").mockResolvedValue(answered);
    render(<OwnerPicker view={view()} onChanged={vi.fn()} />);
    const user = userEvent.setup();
    const pick = async (name: string) => {
      await user.click(await screen.findByRole("button", { name: new RegExp(hu["Assignee"]) }));
      await user.click(await screen.findByRole("option", { name }));
    };
    await pick("Minta Anna");
    await pick("Teszt Elek");
    expect(owner).toHaveBeenNthCalledWith(1, "wp-1", "Minta Anna", 4);
    expect(owner).toHaveBeenNthCalledWith(2, "wp-1", "Teszt Elek", 5);
  });
});
