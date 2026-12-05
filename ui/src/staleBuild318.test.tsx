// 318 (Q-regi-lap-frissites): a tab left open across a new build reloads once when a part file cannot be loaded, never
// in a loop, and never without the tab's storage; the real error is not held back. The browser's reload is a spy.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RELOAD_KEY, RELOAD_WINDOW_MS, installStaleBuildReload, reloadForStaleBuild } from "./staleBuild";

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

  it.each(["getItem", "setItem"] as const)("does not reload without the tab's storage (%s refused)", (on) => {
    const reload = vi.fn();
    expect(reloadForStaleBuild(failed(), { now: 1_000_000, storage: broken(on), reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it("does not reload, nor throw, when the browser refuses the tab's storage itself (review)", () => {
    vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new DOMException("blocked", "SecurityError"); });
    const reload = vi.fn();
    expect(reloadForStaleBuild(failed(), { now: 1_000_000, reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it("is answered on the window's event once installed, and no more once removed", () => {
    const reload = vi.fn();
    const storage = memory();
    const stop = installStaleBuildReload(window, { storage, reload });
    window.dispatchEvent(failed());
    expect(reload).toHaveBeenCalledTimes(1);
    stop();
    storage.removeItem(RELOAD_KEY);  // review: past the loop guard, so only a listener left behind could answer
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
