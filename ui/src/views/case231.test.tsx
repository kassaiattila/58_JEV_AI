// 231 (plan stage A, A6; DECISIONS 231): a process pack's case page: its pack's tabs, each built from registered screen
// elements; the quote's elements render the quote package's parts from the quote view their data carries, with the
// quote package's status lines; asking for the proposal starts the case's step. Synthetic data, a mocked service.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, setActor, type CaseView, type WorkpackageView } from "../api";
import type { QuoteView } from "../domains/quotes/api";
import { setLanguage } from "../i18n";
import { CasePage, moving, settling } from "./CasePage";

beforeEach(async () => { await setLanguage("en"); setActor("Synthetic reviewer"); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.location.hash = ""; });

const QUOTE: QuoteView = {
  request: {
    workpackage_id: "wp-000000000191", item_id: "item-1", kind: "email", title: "Request for monitors", sender: "buyer@example.com",
    received_at: "2026-11-02T10:00:00", parts: [{ kind: "email_text", name: "Request for monitors", item_id: null, doc_id: "d1", values: {} }],
    fields: { customer_name: "Invented Buyer Ltd", deadline: null }, sources: { customer_name: 0 },
    items: [{ description: "24 inch monitor", quantity: "3", unit: "pc" }], items_from: 0,
  },
  source: { workpackage_id: "wp-000000000191", item_id: "item-1", workpackage_name: "Invented mailbox" },
  price_lists: [{ price_list: "pl-0123456789", name: "Invented 2026", version: 2, currency: "HUF", vat_percent: "27", items: 24,
                  discounts: [], fingerprint: "f" }],
  blockers: [], proposal: null, proposal_cap: { engine: "jev", items: 1, usd: { jev: "0.003" } },
  draft: { draft: null, state: 0, approval: { active: null, versions: [] }, approved: null, lines: [], totals: null, currency: null,
           vat_percent: null, blockers: [], warnings: [], fingerprint: null, price_list: null, proposal_newer: false, language: null,
           languages: ["hu", "en"] },
};
const step = (state: string, extra: Partial<CaseView["steps"][string]> = {}) => ({
  title: null, uses: "x@1", start: "auto" as const, state, phase: null, waiting_for: null, awaiting_start: false, note: null, result: null, ...extra,
});
const PAGE: CaseView = {
  case: { id: "wp-000000000231", pack: "it_quote", version: "1.0.0", title: "IT quote", name: "Quote: Invented Buyer Ltd", status: "open" },
  steps: { request: step("done"), match: step("running", { start: "person", awaiting_start: true, phase: "awaiting_start" }),
           compose: step("waiting"), document: step("waiting"), letter: step("waiting") },
  tabs: [
    { id: "request", label: "Request", elements: [{ type: "record_view", step: "request", data: { quote: QUOTE } }] },
    { id: "quote", label: "Quote", elements: [{ type: "match_proposal", step: "match", data: { quote: QUOTE } },
                                               { type: "line_editor", step: "compose", data: { quote: QUOTE } }] },
    { id: "approval", label: "Approval", elements: [{ type: "approval", step: "compose", letter_step: "letter", data: { quote: QUOTE } }] },
  ],
  next: { code: "quote_propose", label: "Ask for the proposal", stage: "review", tab: "quote" },
};

describe("a process pack's case (231)", () => {
  it("shows its pack's tabs with the quote's status lines and opens the tab of its first open step", async () => {
    vi.spyOn(api, "casePage").mockResolvedValue(PAGE);
    render(<CasePage caseId="wp-000000000231" />);
    expect(await screen.findByRole("heading", { name: "Quote: Invented Buyer Ltd" })).toBeTruthy();
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((x) => x.textContent)).toEqual([expect.stringContaining("Request"), expect.stringContaining("Quote"),
                                                    expect.stringContaining("Approval")]);
    expect(tabs[0].textContent).toContain("1 part(s), 1 requested item(s)");
    expect(tabs[1].getAttribute("aria-selected")).toBe("true");
    expect(await screen.findByRole("button", { name: /Ask for the proposal/ })).toBeTruthy();
    // 263 (E2): one main action - on the next step's own tab its panel's button, none in the title row
    await waitFor(() => expect(screen.getAllByRole("button", { name: /Ask for the proposal/ })).toHaveLength(1));
  });

  it("leads to the next step's tab by the title row's main button from another tab (263 E2)", async () => {
    vi.spyOn(api, "casePage").mockResolvedValue(PAGE);
    render(<CasePage caseId="wp-000000000231" tab="request" />);
    const head = (await screen.findByRole("heading", { name: "Quote: Invented Buyer Ltd" })).closest("header")!;
    fireEvent.click(await within(head).findByRole("button", { name: "Ask for the proposal →" }));
    expect(window.location.hash).toBe("#/cases/wp-000000000231/quote");
  });

  it("asks again while the worker has something to do for the case, not only while a step waits for it (U-A8)", () => {
    expect(moving(PAGE)).toBe(false);  // its steps wait for a person's start or for steps before them
    expect(moving({ ...PAGE, case: { ...PAGE.case, due: true } })).toBe(true);  // a person's decision the worker takes next
    expect(moving({ ...PAGE, case: { ...PAGE.case, due: true, status: "closed" } })).toBe(false);
    // U1: a step of a person's capability whose wait is the machine's (a live run working)
    expect(moving({ ...PAGE, steps: { ...PAGE.steps, match: step("running", { by_person: true, waiting_for: "run_end", waits_on: "work" }) } })).toBe(true);
  });

  it("shows a step a closed case never reached as not run, not as waiting (U1)", async () => {
    vi.spyOn(api, "casePage").mockResolvedValue({ ...PAGE, case: { ...PAGE.case, status: "closed" }, next: null });
    render(<CasePage caseId="wp-000000000231" tab="quote" />);
    expect(await screen.findAllByText("The case closed before this step ran.")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: /Ask for the proposal/ })).toBeNull();
  });

  it("offers what follows a closed case and starts it, then names the case it started (U1)", async () => {
    const closed = { ...PAGE, case: { ...PAGE.case, status: "closed" }, next: null,
                     follow_ups: [{ pack: "insurance_offer", title: "Start the full quote from these documents", case_id: null }] };
    vi.spyOn(api, "casePage").mockResolvedValue(closed);
    const made = vi.spyOn(api, "caseFollowUp").mockResolvedValue({ case_id: "wp-000000000999" });
    render(<CasePage caseId="wp-000000000231" />);
    fireEvent.click(await screen.findByRole("button", { name: /Start the full quote from these documents/ }));
    await waitFor(() => expect(made).toHaveBeenCalledWith("wp-000000000231", "insurance_offer"));
    cleanup();
    vi.spyOn(api, "casePage").mockResolvedValue({ ...closed, follow_ups: [{ ...closed.follow_ups[0], case_id: "wp-000000000999" }] });
    render(<CasePage caseId="wp-000000000231" />);
    expect((await screen.findByRole("link", { name: "Followed by: wp-000000000999" })).getAttribute("href")).toBe("#/cases/wp-000000000999");
  });

  it("asks again for a while after a person's action, for a step that looks again on its own (U1)", () => {
    expect(settling(null, 1000)).toBe(false);
    expect(settling(1000 + 12000, 1000)).toBe(true);
    expect(settling(1000 + 12000, 1000 + 12001)).toBe(false);
  });

  it("an owner picked right after a rename in the case's header carries the version the rename returned (285)", async () => {
    const container = (meta: number): WorkpackageView => ({
      workpackage: { id: PAGE.case.id, name: PAGE.case.name ?? "Case", source_kind: "case", source_ref: null, revision: 0, meta_revision: meta,
                     status: "open", created_at: "2026-11-02T10:00:00Z", updated_at: "2026-11-02T10:00:00Z", owner: null, items: [],
                     assignment: null },
      readiness: { workpackage_id: PAGE.case.id, ready: false, blockers: [], warnings: [], counts: { items: 0 }, budget: {}, assignment_revision: 0,
                   input_hash: "0123456789abcdef" },
      next: { code: "none", label: "", stage: "process" }, last_run: null, runs: 0,
    });
    vi.spyOn(api, "casePage").mockResolvedValue(PAGE);
    vi.spyOn(api, "workpackage").mockResolvedValue(container(2));  // its reload still brings the older one back
    vi.spyOn(api, "users").mockResolvedValue({ users: ["Synthetic Owner"], version: "0123456789abcdef" });
    vi.spyOn(api, "renameWorkpackage").mockResolvedValue(container(3));
    const owner = vi.spyOn(api, "setOwner").mockResolvedValue(container(4));
    const user = userEvent.setup();
    render(<CasePage caseId={PAGE.case.id} />);
    await user.click(await screen.findByRole("button", { name: "Manage case" }));
    await user.click(screen.getByRole("button", { name: "Rename" }));
    await user.clear(screen.getByLabelText("New name"));
    await user.type(screen.getByLabelText("New name"), "Renamed case");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await user.click(await screen.findByRole("button", { name: /Assignee/ }));
    await user.click(await screen.findByRole("option", { name: "Synthetic Owner" }));
    await waitFor(() => expect(owner).toHaveBeenCalledWith(PAGE.case.id, "Synthetic Owner", 3));
  });

  it("asks for the proposal by starting the case's step", async () => {
    vi.spyOn(api, "casePage").mockResolvedValue(PAGE);
    const start = vi.spyOn(api, "startCaseStep").mockResolvedValue(PAGE);
    const direct = vi.spyOn(api, "requestQuoteProposal");
    render(<CasePage caseId="wp-000000000231" tab="quote" />);
    fireEvent.click(await screen.findByRole("button", { name: /Ask for the proposal/ }));
    await waitFor(() => expect(start).toHaveBeenCalledWith("wp-000000000231", "match"));
    expect(direct).not.toHaveBeenCalled();
  });

  it("says when there is no such case", async () => {
    vi.spyOn(api, "casePage").mockRejectedValue(new ApiError(404, "not_found", "not found"));
    render(<CasePage caseId="wp-000000000000" />);
    expect(await screen.findByRole("heading", { name: "The case was not found" })).toBeTruthy();
  });
});
