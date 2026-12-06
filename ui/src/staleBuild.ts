// 318 (Q-regi-lap-frissites): a browser tab left open across a new build of the interface still runs the old code, and
// a page it has not opened yet asks for a part file the new build replaced (404). Until now that showed the view's
// "Unexpected error" page until a person reloaded. The build tool's import helper says so with an event of its own
// (`vite:preloadError`; checked in the built code); the tab now reloads once by itself, so it gets the new interface.
// The event is not cancelled: cancelling it makes the helper hand the page an empty module, which the page turns into a
// different, misleading error (review), so the real error shows for the moment until the reload. A part still missing
// after the reload (a fault in the new build itself) is left to the error page, so a tab never reloads in a loop: a
// second failure within a short time, and (319, T-uto-318) a second failure of the same part however much later, as a
// part loaded only on a person's action may be opened long after the reload. The part joins that list only when the
// interface starts again (review): a person may cancel the reload at the browser's "leave the page?" question when there
// is unsaved work, and then the part may reload the tab once more after the short window. With the service not running
// the reload lands on the browser's own connection page. Unsaved field corrections survive a reload (066, audit point 20).

export const RELOAD_KEY = "jav.stale-build-reload";
export const PARTS_KEY = "jav.stale-build-parts";
export const PENDING_KEY = "jav.stale-build-pending";
export const RELOAD_WINDOW_MS = 30000;
const PARTS_KEPT = 20;

/** The tab's own storage, or null when the browser refuses it (a blocked site's storage throws on the property). */
function tabStorage(given?: Storage): Storage | null {
  if (given) return given;
  try {
    return window.sessionStorage;
  } catch (e) {
    console.warn("the tab's own storage cannot be used, so a part that cannot be loaded does not reload the tab", e);
    return null;
  }
}

/** The named parts of a stored list; a list that is damaged (not JSON, not a list) is read as empty, as the reload
 *  writes a whole one, and a name that is not text or is empty is left out. */
function storedParts(raw: string | null): string[] {
  let parts: unknown;
  try {
    parts = JSON.parse(raw ?? "[]");
  } catch (e) {
    console.warn("the tab's list of parts it reloaded for is damaged; it is read as empty", e);
    return [];
  }
  if (!Array.isArray(parts)) {
    console.warn("the tab's list of parts it reloaded for is not a list; it is read as empty", parts);
    return [];
  }
  return parts.filter((p): p is string => typeof p === "string" && p !== "");
}

/** When this tab last reloaded for a part it could not load, and the parts it reloaded for; null when the tab's storage
 *  cannot be read. */
function marks(storage: Storage): { last: number; parts: string[] } | null {
  let last: string | null;
  let parts: string | null;
  try {
    last = storage.getItem(RELOAD_KEY);
    parts = storage.getItem(PARTS_KEY);
  } catch (e) {
    console.warn("the tab's own storage cannot be read, so a part that cannot be loaded does not reload the tab", e);
    return null;
  }
  return { last: Number(last) || 0, parts: storedParts(parts) };
}

/** The part that could not be loaded, as the import helper names it (its error's message: the file's address); empty
 *  when the failure names none, and such a failure is held back by the short window alone. */
function partOf(event: Event): string {
  const payload = (event as Event & { payload?: unknown }).payload;
  return payload instanceof Error ? payload.message : String(payload ?? "");
}

/** Answers a part that could not be loaded: reloads the tab once and returns whether it did. Not again within
 *  `RELOAD_WINDOW_MS` of the last such reload, not for a part it already reloaded for, nor without the tab's storage.
 *  The cause goes to the developer's log. */
export function reloadForStaleBuild(event: Event, { now = Date.now(), storage, reload = () => window.location.reload() }:
  { now?: number; storage?: Storage; reload?: () => void } = {}): boolean {
  const store = tabStorage(storage);
  const seen = store === null ? null : marks(store);
  const part = partOf(event);
  if (store === null || seen === null || now - seen.last < RELOAD_WINDOW_MS || seen.parts.includes(part)) {
    return false;
  }
  try {
    store.setItem(RELOAD_KEY, String(now));
    store.setItem(PENDING_KEY, part);
  } catch (e) {
    console.warn("the reload's mark could not be kept, so the tab does not reload by itself", e);
    return false;
  }
  console.warn("a part of the interface could not be loaded; reloading the tab once", (event as Event & { payload?: unknown }).payload);
  reload();
  return true;
}

/** When the interface starts: the part the tab reloaded for (pending until the reload really happened) joins the parts
 *  it never reloads for again; the latest `PARTS_KEPT` are kept, and a failure that named no part joins nothing. */
export function confirmStaleBuildReload(storage?: Storage): void {
  const store = tabStorage(storage);
  if (store === null) return;
  try {
    const pending = store.getItem(PENDING_KEY);
    if (pending === null) return;
    store.removeItem(PENDING_KEY);
    if (pending === "") return;
    const parts = storedParts(store.getItem(PARTS_KEY)).filter((p) => p !== pending);
    store.setItem(PARTS_KEY, JSON.stringify([...parts, pending].slice(-PARTS_KEPT)));
  } catch (e) {
    console.warn("the part the tab reloaded for could not be noted, so it may reload the tab once more", e);
  }
}

/** Notes the part of a reload that happened (`confirmStaleBuildReload`) and listens for the build tool's event on
 *  `target` (the window); returns the function that stops listening. */
export function installStaleBuildReload(target: Window = window,
  { storage, reload }: { storage?: Storage; reload?: () => void } = {}): () => void {
  confirmStaleBuildReload(storage);
  const handler = (event: Event) => { reloadForStaleBuild(event, { storage, reload }); };
  target.addEventListener("vite:preloadError", handler);
  return () => target.removeEventListener("vite:preloadError", handler);
}
