// 285 (S3, the last writer no longer wins): each changed call puts the version the page read into the request itself.
// The service treats a request without one as a script's own and does not check it, so a version dropped here would
// quietly bring the last writer back. A mocked service keeps the requests' bodies (as reconcileJournal187.test.ts).
import { afterEach, expect, it, vi } from "vitest";
import { api, type WatchedFolder } from "./api";

afterEach(() => { vi.restoreAllMocks(); });

function service(answer: Record<string, unknown> = {}) {
  const sent: { url: string; body: Record<string, unknown> }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    sent.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {} });
    return new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  return sent;
}

it("sends the version of the batch's own settings with each of its changes", async () => {
  const sent = service();
  const scope = { party_id: null, period_start: "2026-01-01", period_end: "2026-01-31", role: null };
  await api.renameWorkpackage("wp-1", "New name", 4);
  await api.setOwner("wp-1", null, 4);
  await api.archiveWorkpackage("wp-1", 4);
  await api.restoreWorkpackage("wp-1", 4);
  await api.setPackageScope("wp-1", scope, 4);
  await api.clearPackageScope("wp-1", 4);
  await api.deleteWorkpackage("wp-1", 2, 4);
  expect(sent.map((s) => [s.url.replace(/^.*\/workpackages\/wp-1\//, ""), s.body])).toEqual([
    ["rename", { name: "New name", expected_meta_revision: 4 }],
    ["owner", { owner: null, expected_meta_revision: 4 }],
    ["archive", { expected_meta_revision: 4 }],
    ["restore", { expected_meta_revision: 4 }],
    ["scope", { ...scope, expected_meta_revision: 4 }],
    ["scope/clear", { expected_meta_revision: 4 }],
    ["delete", { expected_revision: 2, expected_meta_revision: 4 }],
  ]);
});

it("sends a list's version with its save", async () => {
  const sent = service({ users: [], folders: [], roots: [] });
  const folder: WatchedFolder = { id: "wf-0000000001", name: "Incoming", path: "D:\\Synthetic\\in", enabled: true, recursive: false,
    batch_mode: "folder", recipe_id: null, params: {}, interval_min: 15 };
  await api.saveUsers(["Minta Anna"], "0123456789abcdef");
  await api.saveFolders([folder], "fedcba9876543210");
  expect(sent[0].body).toEqual({ users: ["Minta Anna"], expected_version: "0123456789abcdef" });
  expect(sent[1].body).toEqual({ folders: [folder], expected_version: "fedcba9876543210" });
});
