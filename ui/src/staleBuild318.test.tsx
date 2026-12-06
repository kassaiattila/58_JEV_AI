// 318 (Q-regi-lap-frissites): a tab left open across a new build reloads once when a part file cannot be loaded, never
// in a loop, and never without the tab's storage; the real error is not held back. The browser's reload is a spy.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  PARTS_KEY, PENDING_KEY, RELOAD_KEY, RELOAD_WINDOW_MS, confirmStaleBuildReload, installStaleBuildReload, reloadForStaleBuild,
} from "./staleBuild";

const failed = (payload: unknown = new Error("404 invented")) => {
  const e = new Event("vite:preloadError", { cancelable: true }) as Event & { payload?: unknown };
  e.payload = payload;
  return e;
};

function memory(start: Record<string, string> = {}): Storage {
  const m = new Map(Object.entries(start));
  return {
    get length() { return m.size; },
    clear: () => m.clear(),
    getItem: (k: string) => m.get(k) ?? null,
    key: (i: number) => [...m.keys()][i] ?? null,
    removeItem: (k: string) => { m.delete(k); },
    setItem: (k: string, v: string) => { m.set(k, v); },
  };
}

function broken(on: "getItem" | "setItem"): Storage {
  const s = memory();
  return { ...s, [on]: () => { throw new DOMException("no storage", "SecurityError"); } } as Storage;
}

let warn: ReturnType<typeof vi.spyOn>;
beforeEach(() => { warn = vi.spyOn(console, "warn").mockImplementation(() => undefined); });
afterEach(() => { vi.restoreAllMocks(); window.sessionStorage.clear(); window.localStorage.clear(); });  // the getter's spy first

describe("a part file that cannot be loaded", () => {
  it("reloads the tab once, logs the cause and does not hold the real error back", () => {
    const reload = vi.fn();
    const storage = memory();
    const e = failed();
    expect(reloadForStaleBuild(e, { now: 1_000_000, storage, reload })).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(storage.getItem(RELOAD_KEY)).toBe("1000000");
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("reloading the tab once"), e.payload);
    // review: a cancelled event makes the import helper hand the page an empty module and a misleading error
    expect(e.defaultPrevented).toBe(false);
  });

  it("leaves a second failure soon after to the error page, so the tab never reloads in a loop", () => {
    const reload = vi.fn();
    const storage = memory({ [RELOAD_KEY]: "1000000" });
    expect(reloadForStaleBuild(failed(), { now: 1_000_000 + RELOAD_WINDOW_MS - 1, storage, reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it("reloads again once the window has passed (the next new build)", () => {
    const reload = vi.fn();
    const storage = memory({ [RELOAD_KEY]: "1000000" });
    expect(reloadForStaleBuild(failed(), { now: 1_000_000 + RELOAD_WINDOW_MS, storage, reload })).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it.each([["getItem", "cannot be read"], ["setItem", "could not be kept"]] as const)(
    "does not reload without the tab's storage (%s refused), and says why in the developer's log", (on, said) => {
      const reload = vi.fn();
      expect(reloadForStaleBuild(failed(), { now: 1_000_000, storage: broken(on), reload })).toBe(false);
      expect(reload).not.toHaveBeenCalled();
      expect(warn).toHaveBeenCalledWith(expect.stringContaining(said), expect.any(DOMException));  // 319 (T-uto-318)
    });

  it("does not reload twice for the same part, however much later it fails again (319, T-uto-318)", () => {
    const reload = vi.fn();
    const storage = memory();
    const part = () => failed(new Error("Failed to fetch dynamically imported module: /assets/Placement-a1.js"));
    expect(reloadForStaleBuild(part(), { now: 1_000_000, storage, reload })).toBe(true);
    confirmStaleBuildReload(storage);  // the interface starts again after the reload
    // a part loaded only on a person's action, opened long after the reload: still missing in the new build
    expect(reloadForStaleBuild(part(), { now: 1_000_000 + 10 * RELOAD_WINDOW_MS, storage, reload })).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
    // another part (the next new build's file) still reloads once
    expect(reloadForStaleBuild(failed(new Error("Failed to fetch dynamically imported module: /assets/Placement-b2.js")),
      { now: 1_000_000 + 20 * RELOAD_WINDOW_MS, storage, reload })).toBe(true);
    confirmStaleBuildReload(storage);
    expect(reload).toHaveBeenCalledTimes(2);
    expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "[]")).toHaveLength(2);
  });

  it("lets a part reload the tab once more when the reload did not happen (the person stayed on the page; review)", () => {
    const reload = vi.fn();
    const storage = memory();
    const part = () => failed(new Error("Placement-a1.js"));
    expect(reloadForStaleBuild(part(), { now: 1_000_000, storage, reload })).toBe(true);
    expect(storage.getItem(PENDING_KEY)).toBe("Placement-a1.js");
    expect(storage.getItem(PARTS_KEY)).toBeNull();  // not yet: the page is still the old one
    expect(reloadForStaleBuild(part(), { now: 1_000_000 + RELOAD_WINDOW_MS - 1, storage, reload })).toBe(false);
    expect(reloadForStaleBuild(part(), { now: 1_000_000 + RELOAD_WINDOW_MS, storage, reload })).toBe(true);
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it("notes nothing at start without a reload, and says why when it cannot note the part (review)", () => {
    const storage = memory({ [PARTS_KEY]: JSON.stringify(["old"]) });
    confirmStaleBuildReload(storage);
    expect(storage.getItem(PARTS_KEY)).toBe(JSON.stringify(["old"]));
    const full = { ...memory({ [PENDING_KEY]: "p" }), setItem: () => { throw new DOMException("full", "QuotaExceededError"); } };
    expect(() => confirmStaleBuildReload(full as Storage)).not.toThrow();
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("could not be noted"), expect.any(DOMException));
  });

  it("keeps only the latest parts", () => {
    const reload = vi.fn();
    const storage = memory({ [PARTS_KEY]: JSON.stringify(Array.from({ length: 25 }, (_, i) => `part-${i}`)) });
    expect(reloadForStaleBuild(failed(new Error("new part")), { now: 2_000_000, storage, reload })).toBe(true);
    confirmStaleBuildReload(storage);
    const kept = JSON.parse(storage.getItem(PARTS_KEY) ?? "[]") as string[];
    expect(kept).toHaveLength(20);
    expect(kept.at(-1)).toBe("new part");
  });

  it.each([["not JSON", "not json"], ["not a list", "{}"], ["a text", '"Placement-a1.js"']])(
    "reads a damaged list (%s) as empty, so the tab reloads once and writes a whole one (review)", (_, raw) => {
      const reload = vi.fn();
      const storage = memory({ [PARTS_KEY]: raw });
      expect(reloadForStaleBuild(failed(new Error("Placement-a1.js")), { now: 1_000_000, storage, reload })).toBe(true);
      confirmStaleBuildReload(storage);
      expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "")).toEqual(["Placement-a1.js"]);
    });

  it.each([["not JSON", "not json", "is damaged"], ["JSON but no list", JSON.stringify({ part: "x" }), "is not a list"]])(
    "reads a stored list that is %s as empty, and says so (321, T-uto-319)", (_, raw, said) => {
      const storage = memory({ [PARTS_KEY]: raw, [PENDING_KEY]: "new" });
      confirmStaleBuildReload(storage);
      expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "")).toEqual(["new"]);
      expect(warn).toHaveBeenCalledWith(expect.stringContaining(said), expect.anything());
    });

  it("forgets the pending part once noted, and notes nothing without the tab's storage (321, T-uto-319)", () => {
    const storage = memory({ [PENDING_KEY]: "p" });
    confirmStaleBuildReload(storage);
    expect(storage.getItem(PENDING_KEY)).toBeNull();
    expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "")).toEqual(["p"]);
    vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new DOMException("blocked", "SecurityError"); });
    expect(() => confirmStaleBuildReload()).not.toThrow();
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("cannot be used"), expect.any(DOMException));
  });

  it("keeps only the named parts of a stored list (review)", () => {
    const reload = vi.fn();
    const storage = memory({ [PARTS_KEY]: JSON.stringify([1, "old", null, "", { part: "x" }]) });
    expect(reloadForStaleBuild(failed(new Error("new")), { now: 1_000_000, storage, reload })).toBe(true);
    confirmStaleBuildReload(storage);
    expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "")).toEqual(["old", "new"]);
  });

  it.each([["no payload", null], ["an error without a message", new Error("")]])(
    "holds a failure that names no part back by the short window alone (%s; review)", (_, payload) => {
      const reload = vi.fn();
      const storage = memory();
      expect(reloadForStaleBuild(failed(payload), { now: 1_000_000, storage, reload })).toBe(true);
      confirmStaleBuildReload(storage);
      expect(storage.getItem(PARTS_KEY)).toBeNull();  // an empty name is never kept
      expect(reloadForStaleBuild(failed(payload), { now: 1_000_000 + RELOAD_WINDOW_MS - 1, storage, reload })).toBe(false);
      expect(reloadForStaleBuild(failed(payload), { now: 1_000_000 + RELOAD_WINDOW_MS, storage, reload })).toBe(true);
      expect(reload).toHaveBeenCalledTimes(2);
    });

  it("does not reload, nor throw, when the browser refuses the tab's storage itself (review)", () => {
    vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new DOMException("blocked", "SecurityError"); });
    const reload = vi.fn();
    expect(reloadForStaleBuild(failed(), { now: 1_000_000, reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("cannot be used"), expect.any(DOMException));  // 319
  });

  it("is answered on the window's event once installed, and no more once removed", () => {
    const reload = vi.fn();
    const storage = memory();
    const stop = installStaleBuildReload(window, { storage, reload });
    window.dispatchEvent(failed());
    expect(reload).toHaveBeenCalledTimes(1);
    expect(storage.getItem(RELOAD_KEY)).not.toBeNull();  // 319 (T-uto-318): the storage it was given, not the tab's
    stop();
    installStaleBuildReload(window, { storage, reload })();  // the new page installs it again and notes the part
    expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "[]")).toEqual(["404 invented"]);
    storage.clear();  // review: past both loop guards, so only a listener left behind could answer
    window.dispatchEvent(failed());
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("keeps its mark in the tab's own storage by default, as the interface's start installs it (review)", () => {
    const reload = vi.fn();
    const stop = installStaleBuildReload(window, { reload });
    window.dispatchEvent(failed());
    stop();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem(RELOAD_KEY)).not.toBeNull();
    expect(window.localStorage.getItem(RELOAD_KEY)).toBeNull();  // not shared with the browser's other tabs
  });
});
