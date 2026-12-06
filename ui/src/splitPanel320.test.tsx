// 320 (batch scan split): the plan's parts, the split panel (the suggestion as the starting point, "New document from
// here", a left-out page with its reason, saving, undoing) and the item list's action and tally. Artificial data, no
// service.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError, type DsRow, type ItemSplitView, type Readiness, type Workpackage, type WorkpackageView } from "./api";
import { setLanguage } from "./i18n";
import { partsOf, planOf, planProblem, samePlan } from "./logic/splitPlan";
import { PackageItemsPanel } from "./views/PackageItems";
import { SplitPanel } from "./views/SplitPanel";

const rows = vi.hoisted(() => ({ current: [] as Record<string, unknown>[] }));

// the table shows each row's actions
vi.mock("./components/DataTable", () => ({
  DataTable: ({ actions }: { actions?: (row: DsRow) => ReactNode }) => (
    <div data-testid="table">{rows.current.map((r) => <div key={String(r._key)} data-testid={`row-${String(r._key)}`}>
      {actions?.(r as DsRow)}</div>)}</div>
  ),
}));

beforeEach(async () => { await setLanguage("en"); localStorage.setItem("jav.actor", "Example Person"); });
afterEach(async () => { vi.restoreAllMocks(); localStorage.clear(); await setLanguage("hu"); });

const WP = { id: "wp-1", name: "Scans", source_kind: "folder", source_ref: "C:/in", revision: 7, status: "open", created_at: "",
  updated_at: "", items: [{ item_id: "scan" }], assignment: null } as unknown as Workpackage;
const READY = { workpackage_id: "wp-1", ready: true, blockers: [], warnings: [], counts: { items: 1 }, budget: {},
  assignment_revision: 0, input_hash: "0123456789abcdef" } as unknown as Readiness;
const VIEW = { workpackage: WP, readiness: READY, next: { code: "start", label: "", stage: "process" }, last_run: null,
  current_run: null, runs: 0, open_runs: [], item_counts: { pending: 2, split: 1 } } as unknown as WorkpackageView;

function splitView(over: Partial<ItemSplitView> = {}): ItemSplitView {
  return { workpackage_id: "wp-1", revision: 7, item_id: "scan", name: "scan.pdf", page_count: 4,
    suggestion: { state: "done", page_count: 4, rules_version: "1.1.0", error: null, updated_at: "",
      suggestion: { parts: [[1, 2], [3, 4]], several: true, sure: false, unread: [], boundaries: [] } },
    split: null, part_of: null, ...over };
}

it("the plan's parts: a start cuts, a left-out page ends the part before it", () => {
  expect(partsOf(5, { starts: new Set([3]), leftOut: {} })).toEqual([[1, 2], [3, 4, 5]]);
  expect(partsOf(5, { starts: new Set(), leftOut: { 3: "blank" } })).toEqual([[1, 2], [4, 5]]);
  expect(partsOf(2, { starts: new Set(), leftOut: { 1: "a", 2: "b" } })).toEqual([]);
  const plan = planOf([[1, 2], [4]], { 3: "blank page" });
  expect([...plan.starts]).toEqual([4]);
  expect(partsOf(4, plan)).toEqual([[1, 2], [4]]);
  expect(samePlan(4, plan, { starts: new Set([4]), leftOut: { 3: " blank page " } })).toBe(true);
  expect(planProblem(4, { starts: new Set(), leftOut: {} })).toBe("nothing");
  expect(planProblem(4, { starts: new Set(), leftOut: { 2: " " } })).toBe("reason");
  expect(planProblem(4, plan)).toBeNull();
});

it("the suggestion is the starting point; a boundary and a left-out page change the parts sent", async () => {
  vi.spyOn(api, "itemSplit").mockResolvedValue(splitView());
  const save = vi.spyOn(api, "splitItem").mockResolvedValue(VIEW);
  const changed = vi.fn();
  const closed = vi.fn();
  render(<SplitPanel wp={WP} itemId="scan" onClose={closed} onChanged={changed} />);
  const panel = await screen.findByRole("form", { name: "Split the PDF" });
  expect(within(panel).getByText(/The suggestion: 2 documents; check the boundaries/)).toBeTruthy();
  expect(within(panel).getByRole("heading", { name: "Document 1 · pages 1–2" })).toBeTruthy();
  expect(within(panel).getByRole("heading", { name: "Document 2 · pages 3–4" })).toBeTruthy();
  // pages 2 and 4 may start a document; page 3 starts one and may join the one before (page 1 always starts one)
  expect(within(panel).getAllByRole("button", { name: "New document from here" })).toHaveLength(2);
  expect(within(panel).getAllByRole("button", { name: "Join to the previous document" })).toHaveLength(1);
  fireEvent.click(within(panel).getAllByRole("button", { name: "New document from here" })[1]); // page 4 starts one
  fireEvent.click(within(panel).getAllByRole("button", { name: "Leave out" })[1]); // page 2
  const submit = within(panel).getByRole("button", { name: "Split into 3 parts" }) as HTMLButtonElement;
  expect(submit.disabled).toBe(true);
  expect(within(panel).getByText("Every page left out needs its reason.")).toBeTruthy();
  fireEvent.change(within(panel).getByRole("textbox", { name: "Why is page 2 left out?" }), { target: { value: " blank page " } });
  expect(submit.disabled).toBe(false);
  fireEvent.click(submit);
  await waitFor(() => expect(save).toHaveBeenCalledWith("wp-1", "scan", 7, [[1], [3], [4]], { 2: "blank page" }));
  await waitFor(() => expect(closed).toHaveBeenCalled());
  expect(changed).toHaveBeenCalled();
});

it("a split in force is shown as it is; unchanged it is not sent again, and it can be undone with a reason", async () => {
  vi.spyOn(api, "itemSplit").mockResolvedValue(splitView({ split: { version: 1, page_count: 4, source: "person",
    parts: [{ item_id: "p1", pages: [1, 2] }, { item_id: "p2", pages: [4] }], left_out: { 3: "separator sheet" },
    rules_version: null, revision: 7, created_at: "", created_by: "Example Person" } }));
  const undo = vi.spyOn(api, "undoItemSplit").mockResolvedValue(VIEW);
  render(<SplitPanel wp={WP} itemId="scan" onClose={() => {}} onChanged={() => {}} />);
  const panel = await screen.findByRole("form", { name: "Split the PDF" });
  expect(within(panel).getByText(/Split into 2 parts by Example Person/)).toBeTruthy();
  expect((within(panel).getByRole("textbox", { name: "Why is page 3 left out?" }) as HTMLInputElement).value).toBe("separator sheet");
  expect((within(panel).getByRole("button", { name: "Split again into 2 parts" }) as HTMLButtonElement).disabled).toBe(true);
  expect(within(panel).getByText("This is the split in force.")).toBeTruthy();
  const undoButton = within(panel).getByRole("button", { name: "Undo the split" }) as HTMLButtonElement;
  expect(undoButton.disabled).toBe(true);
  fireEvent.change(within(panel).getByRole("textbox", { name: "Why undo the split?" }), { target: { value: "one document" } });
  fireEvent.click(undoButton);
  const confirm = await screen.findAllByRole("button", { name: "Undo the split" });
  fireEvent.click(confirm[confirm.length - 1]);
  await waitFor(() => expect(undo).toHaveBeenCalledWith("wp-1", "scan", 7, "one document"));
});

it("a refusal is shown with its reason, and a conflict reloads the package", async () => {
  vi.spyOn(api, "itemSplit").mockResolvedValue(splitView());
  vi.spyOn(api, "splitItem").mockRejectedValue(new ApiError(409, "revision_conflict", "changed meanwhile"));
  const changed = vi.fn();
  render(<SplitPanel wp={WP} itemId="scan" onClose={() => {}} onChanged={changed} />);
  const panel = await screen.findByRole("form", { name: "Split the PDF" });
  fireEvent.click(within(panel).getByRole("button", { name: "Split into 2 parts" }));
  expect((await within(panel).findByRole("alert")).textContent).toContain("The batch changed meanwhile");
  expect(changed).toHaveBeenCalled();
});

it("the item list offers the split on a PDF but not on a part, and the tally counts the split original", async () => {
  rows.current = [
    { _key: "scan", item_id: "scan", source_path: "C:/in/scan.pdf", name: "scan.pdf", split: "split" },
    { _key: "part", item_id: "part", source_path: "C:/tmp/scan (pages 1-2).pdf", name: "part", split: "part" },
    { _key: "mail", item_id: "mail", source_path: "C:/in/letter.eml", name: "letter.eml", split: null },
    { _key: "one", item_id: "one", source_path: "C:/in/one.pdf", name: "one.pdf", split: null, _pages: 1 },
  ];
  vi.spyOn(api, "itemSplit").mockResolvedValue(splitView());
  const { container } = render(<PackageItemsPanel view={VIEW} onChanged={() => {}} />);
  expect(container.querySelector(".items-tally")?.textContent).toContain("1 split into parts");
  expect(within(screen.getByTestId("row-scan")).getByRole("button", { name: "Split…" })).toBeTruthy();
  expect(within(screen.getByTestId("row-part")).queryByRole("button", { name: "Split…" })).toBeNull();
  expect(within(screen.getByTestId("row-mail")).queryByRole("button", { name: "Split…" })).toBeNull();
  expect(within(screen.getByTestId("row-one")).queryByRole("button", { name: "Split…" })).toBeNull(); // a single page
  fireEvent.click(within(screen.getByTestId("row-scan")).getByRole("button", { name: "Split…" }));
  expect(await screen.findByRole("form", { name: "Split the PDF" })).toBeTruthy();
});

it("the suggestion can be taken back as the starting point, and a left-out page taken back", async () => {
  vi.spyOn(api, "itemSplit").mockResolvedValue(splitView());
  render(<SplitPanel wp={WP} itemId="scan" onClose={() => {}} onChanged={() => {}} />);
  const panel = await screen.findByRole("form", { name: "Split the PDF" });
  expect(within(panel).queryByRole("button", { name: "Use the suggestion" })).toBeNull(); // it is the plan already
  fireEvent.click(within(panel).getAllByRole("button", { name: "Leave out" })[0]); // page 1
  expect(within(panel).getByRole("group", { name: "Pages left out" })).toBeTruthy();
  fireEvent.click(within(panel).getByRole("button", { name: "Take it back" }));
  expect(within(panel).queryByRole("group", { name: "Pages left out" })).toBeNull();
  fireEvent.click(within(panel).getByRole("button", { name: "Join to the previous document" })); // page 3 joins
  expect(within(panel).getByText("Mark where a new document starts, or leave a page out.")).toBeTruthy(); // one part
  fireEvent.click(within(panel).getByRole("button", { name: "Use the suggestion" }));
  expect(within(panel).getByRole("heading", { name: "Document 2 · pages 3–4" })).toBeTruthy();
});

it.each([
  [{ state: "queued", suggestion: null }, "The suggestion is being prepared in the background."],
  [{ state: "single_page", suggestion: null }, "A single page: there is nothing to split."],
  [{ state: "too_many_pages", suggestion: null }, "Too many pages for a suggestion: set the boundaries by hand."],
  [{ state: "failed", suggestion: null }, "The pages could not be read for a suggestion: set the boundaries by hand."],
  [{ state: "done", suggestion: { parts: [[1, 2, 3, 4]], several: false, sure: true, unread: [], boundaries: [] } },
    "The suggestion sees one document."],
] as const)("the panel says what the suggestion is: %o", async (over, text) => {
  const base = splitView();
  vi.spyOn(api, "itemSplit").mockResolvedValue({ ...base, suggestion: { ...base.suggestion!, ...over } } as ItemSplitView);
  render(<SplitPanel wp={WP} itemId="scan" onClose={() => {}} onChanged={() => {}} />);
  const panel = await screen.findByRole("form", { name: "Split the PDF" });
  expect(within(panel).getByText(text, { exact: false })).toBeTruthy();
  expect(within(panel).queryByRole("button", { name: "Use the suggestion" })).toBeNull();
  // no suggestion of several documents: every page is one document until a person marks a boundary
  expect(within(panel).getByRole("heading", { name: "Document 1 · pages 1–4" })).toBeTruthy();
});


it("without a suggestion the panel says so, and a sure one and a split it made are named", async () => {
  vi.spyOn(api, "itemSplit").mockResolvedValueOnce(splitView({ suggestion: null }));
  const first = render(<SplitPanel wp={WP} itemId="scan" onClose={() => {}} onChanged={() => {}} />);
  expect(within(await screen.findByRole("form", { name: "Split the PDF" })).getByText("No suggestion yet.", { exact: false }))
    .toBeTruthy();
  first.unmount();
  const base = splitView();
  vi.spyOn(api, "itemSplit").mockResolvedValueOnce({
    ...base,
    suggestion: { ...base.suggestion!, suggestion: { ...base.suggestion!.suggestion!, sure: true } },
    split: { version: 1, page_count: 4, source: "suggestion", parts: [{ item_id: "p1", pages: [1, 2] }, { item_id: "p2", pages: [3, 4] }],
      left_out: {}, rules_version: "1.1.0", revision: 7, created_at: "", created_by: "batch scan split" },
  });
  render(<SplitPanel wp={WP} itemId="scan" onClose={() => {}} onChanged={() => {}} />);
  const panel = await screen.findByRole("form", { name: "Split the PDF" });
  expect(within(panel).getByText("The suggestion: 2 documents, every boundary sure.", { exact: false })).toBeTruthy();
  expect(within(panel).getByText("Split into 2 parts by the sure suggestion.", { exact: false })).toBeTruthy();
});
