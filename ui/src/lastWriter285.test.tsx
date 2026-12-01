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
import { OwnerPicker } from "./views/WorkpackageDetail";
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

  it("are hidden and given a scope against the version read", async () => {
    const hidden = vi.spyOn(api, "archiveWorkpackage").mockResolvedValue(view());
    render(<WorkpackageActions view={view()} onChanged={vi.fn()} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: hu["Manage batch"] }));
    await user.click(screen.getByRole("button", { name: hu["Hide from the list"] }));
    expect(hidden).toHaveBeenCalledWith("wp-1", 4);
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
