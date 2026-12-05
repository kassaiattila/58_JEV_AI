// 318 (Q-regi-lap-frissites): a tab left open across a new build reloads once when a part file cannot be loaded, never
// in a loop, and never without the tab's storage. The browser's reload is replaced by a spy.
import { afterEach, describe, expect, it, vi } from "vitest";
import { RELOAD_KEY, RELOAD_WINDOW_MS, installStaleBuildReload, reloadForStaleBuild } from "./staleBuild";

const failed = () => new Event("vite:preloadError", { cancelable: true });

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

afterEach(() => { window.sessionStorage.clear(); vi.restoreAllMocks(); });

describe("a part file that cannot be loaded", () => {
  it("reloads the tab once and keeps the error from showing meanwhile", () => {
    const reload = vi.fn();
    const storage = memory();
    const e = failed();
    expect(reloadForStaleBuild(e, { now: 1_000_000, storage, reload })).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(e.defaultPrevented).toBe(true);
    expect(storage.getItem(RELOAD_KEY)).toBe("1000000");
  });

  it("leaves a second failure soon after to the error page, so the tab never reloads in a loop", () => {
    const reload = vi.fn();
    const storage = memory({ [RELOAD_KEY]: "1000000" });
    const e = failed();
    expect(reloadForStaleBuild(e, { now: 1_000_000 + RELOAD_WINDOW_MS - 1, storage, reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(e.defaultPrevented).toBe(false);  // the import helper throws, and the view's error page shows
  });

  it("reloads again once the window has passed (the next new build)", () => {
    const reload = vi.fn();
    const storage = memory({ [RELOAD_KEY]: "1000000" });
    expect(reloadForStaleBuild(failed(), { now: 1_000_000 + RELOAD_WINDOW_MS, storage, reload })).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it.each(["getItem", "setItem"] as const)("does not reload without the tab's storage (%s refused)", (on) => {
    const reload = vi.fn();
    const e = failed();
    expect(reloadForStaleBuild(e, { now: 1_000_000, storage: broken(on), reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(e.defaultPrevented).toBe(false);
  });

  it("is answered on the window's event once installed, and no more once removed", () => {
    const reload = vi.fn();
    const stop = installStaleBuildReload(window, { storage: memory(), reload });
    const e = failed();
    window.dispatchEvent(e);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(e.defaultPrevented).toBe(true);
    stop();
    window.dispatchEvent(failed());
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
