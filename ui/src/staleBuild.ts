// 318 (Q-regi-lap-frissites): a browser tab left open across a new build of the interface still runs the old code, and
// a page it has not opened yet asks for a part file the new build replaced (404). Until now that showed the view's
// "Unexpected error" page until a person reloaded. The build tool's import helper says so with an event of its own
// (`vite:preloadError`; checked in the built code); the tab now reloads once by itself, so it gets the new interface.
// The event is not cancelled: cancelling it makes the helper hand the page an empty module, which the page turns into a
// different, misleading error (review), so the real error shows for the moment until the reload. A part file still
// missing after the reload (a fault in the new build itself) fails again within a short time and is left to the error
// page, so a tab never reloads in a loop. With the service not running the reload lands on the browser's own
// connection page. Unsaved field corrections survive a reload (066, audit point 20).

export const RELOAD_KEY = "jav.stale-build-reload";
export const RELOAD_WINDOW_MS = 30000;

/** The tab's own storage, or null when the browser refuses it (a blocked site's storage throws on the property). */
function tabStorage(given?: Storage): Storage | null {
  if (given) return given;
  try {
    return window.sessionStorage;
  } catch {
    return null; // the tab cannot tell a loop, so it does not reload by itself
  }
}

/** When this tab last reloaded for a part file it could not load; null when the tab's storage cannot be used. */
function lastReload(storage: Storage): number | null {
  try {
    return Number(storage.getItem(RELOAD_KEY)) || 0;
  } catch {
    return null; // a private window without storage: the tab cannot tell a loop, so it does not reload by itself
  }
}

/** Answers a part file that could not be loaded: reloads the tab once and returns whether it did. Not again within
 *  `RELOAD_WINDOW_MS` of the last such reload, nor without the tab's storage. The cause goes to the developer's log. */
export function reloadForStaleBuild(event: Event, { now = Date.now(), storage, reload = () => window.location.reload() }:
  { now?: number; storage?: Storage; reload?: () => void } = {}): boolean {
  const store = tabStorage(storage);
  const last = store === null ? null : lastReload(store);
  if (store === null || last === null || now - last < RELOAD_WINDOW_MS) return false;
  try {
    store.setItem(RELOAD_KEY, String(now));
  } catch {
    return false; // the mark could not be kept, so a second failure could not be told from the first
  }
  console.warn("a part of the interface could not be loaded; reloading the tab once", (event as Event & { payload?: unknown }).payload);
  reload();
  return true;
}

/** Listens for the build tool's event on `target` (the window); returns the function that stops listening. */
export function installStaleBuildReload(target: Window = window,
  { storage, reload }: { storage?: Storage; reload?: () => void } = {}): () => void {
  const handler = (event: Event) => { reloadForStaleBuild(event, { storage, reload }); };
  target.addEventListener("vite:preloadError", handler);
  return () => target.removeEventListener("vite:preloadError", handler);
}
