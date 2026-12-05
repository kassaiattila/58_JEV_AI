// 318 (Q-regi-lap-frissites): a tab left open across a new build reloads once when a part file cannot be loaded, never
// in a loop, and never without the tab's storage; the real error is not held back. The browser's reload is a spy.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PARTS_KEY, RELOAD_KEY, RELOAD_WINDOW_MS, installStaleBuildReload, reloadForStaleBuild } from "./staleBuild";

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
    // a part loaded only on a person's action, opened long after the reload: still missing in the new build
    expect(reloadForStaleBuild(part(), { now: 1_000_000 + 10 * RELOAD_WINDOW_MS, storage, reload })).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
    // another part (the next new build's file) still reloads once
    expect(reloadForStaleBuild(failed(new Error("Failed to fetch dynamically imported module: /assets/Placement-b2.js")),
      { now: 1_000_000 + 20 * RELOAD_WINDOW_MS, storage, reload })).toBe(true);
    expect(reload).toHaveBeenCalledTimes(2);
    expect(JSON.parse(storage.getItem(PARTS_KEY) ?? "[]")).toHaveLength(2);
  });

  it("keeps only the latest parts, and reads a damaged list as empty", () => {
    const reload = vi.fn();
    const storage = memory({ [PARTS_KEY]: "not json" });
    expect(reloadForStaleBuild(failed(new Error("x")), { now: 1_000_000, storage, reload })).toBe(false);  // unreadable
    storage.setItem(PARTS_KEY, JSON.stringify(Array.from({ length: 25 }, (_, i) => `part-${i}`)));
    expect(reloadForStaleBuild(failed(new Error("new part")), { now: 2_000_000, storage, reload })).toBe(true);
    const kept = JSON.parse(storage.getItem(PARTS_KEY) ?? "[]") as string[];
    expect(kept).toHaveLength(20);
    expect(kept.at(-1)).toBe("new part");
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
