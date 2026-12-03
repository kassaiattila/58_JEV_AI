// 289 (the owner's request and decisions of 2026-12-02): Settings › Cost budget shows per paid budget what is set,
// spent, held and left, and lets the owner set the overall budget (with the version the page read, so a change made
// meanwhile is not overwritten) and correct what is spent; the System page shows what is left. Invented amounts; the
// local service is replaced by spies.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, setActor, type OverallBudget } from "./api";
import { setLanguage } from "./i18n";
import { parseUsd, twoWays } from "./logic/usdAmount";
import { settingsSections } from "./logic/settingsSections";
import { Settings } from "./views/Settings";
import { parseCost } from "./views/settings/UncertainCallsPanel";
import { budgetState, OverallBudgetCard, OverallBudgetPanel, parseAmount, usedShare } from "./views/settings/OverallBudgetPanel";

function budget(over: Partial<OverallBudget> = {}): OverallBudget {
  return {
    budget: "openai", label: "OpenAI", total_usd: "20", version: 2, spent_here_usd: "5.5", spent_elsewhere_usd: "1.5",
    corrections_usd: "0.25", held_usd: "0.25", reserved_for_runs_usd: "0", left_usd: "12.5",
    history: [{ version: 2, state: "active", usd: "20", note: "an invented amount", by: "Synthetic owner", at: "2026-12-02T10:00:00+00:00" },
      { version: 1, state: "superseded", usd: "7", note: "first", by: "Synthetic owner", at: "2026-11-02T10:00:00+00:00" }],
    corrections: [{ usd: "0.25", note: "a deleted copy", by: "Synthetic owner", at: "2026-12-02T11:00:00+00:00" }],
    ...over,
  };
}
const JEV_NONE = budget({ budget: "jev", label: "JEV", total_usd: null, version: null, spent_here_usd: "2", spent_elsewhere_usd: "0",
  corrections_usd: "0", held_usd: "0", reserved_for_runs_usd: "0", left_usd: null, history: [], corrections: [] });

beforeEach(async () => { await setLanguage("en"); setActor("Synthetic owner"); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("the overall budget's figures", () => {
  it("reads an amount with a point or a comma, a correction with a sign", () => {
    expect(parseAmount(" 12,50 ")).toBe("12.50");
    expect(parseAmount("-1")).toBeNull();
    expect(parseAmount("-0.10", true)).toBe("-0.10");
    expect(parseAmount("nine")).toBeNull();
    expect(parseAmount("1.1234567")).toBeNull();
  });

  it("says what is left, nothing left, or none set", () => {
    expect(budgetState(budget()).level).toBe("ok");
    expect(budgetState(budget()).text).toBe("12.50 USD left of 20.00 USD");
    expect(budgetState(budget({ left_usd: "-0.02" })).level).toBe("out");
    expect(budgetState(JEV_NONE).level).toBe("none");
    expect(usedShare(budget())).toBeCloseTo((7.5 / 20) * 100);
    expect(usedShare(JEV_NONE)).toBeNull();
  });

  it("stands in Settings' system group", () => {
    const s = settingsSections().find((x) => x.key === "budget");
    expect(s?.group).toBe("system");
    expect(s?.label).toBe("Cost budget");
  });
});

describe("Settings › Cost budget", () => {
  it("shows the breakdown and the history of each budget", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [JEV_NONE, budget()] });
    render(<OverallBudgetPanel />);
    const card = await screen.findByRole("region", { name: "OpenAI" });
    expect(within(card).getByText("12.50 USD left of 20.00 USD")).toBeTruthy();
    expect(within(card).getByRole("meter", { name: "OpenAI overall budget used" }).getAttribute("aria-valuenow")).toBe("38");
    expect(within(card).getByText(/^Version 2, set by Synthetic owner, /)).toBeTruthy();
    expect(within(card).getByText("History: 2 version(s), 1 correction(s)")).toBeTruthy();
    const jev = screen.getByRole("region", { name: "JEV" });
    expect(within(jev).getByText(/No overall budget is set/)).toBeTruthy();
    expect(within(jev).queryByRole("meter")).toBeNull();
    expect(within(jev).queryByRole("form")).toBeNull();  // the changes open from the card's title row
    fireEvent.click(within(jev).getByRole("button", { name: "Set it" }));
    expect(within(jev).getByRole("heading", { name: "Set the overall budget" })).toBeTruthy();
  });

  it("shows what the queued and running runs hold beside what is held for calls (298)", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget({ reserved_for_runs_usd: "1.5", left_usd: "11" })] });
    render(<OverallBudgetPanel />);
    const card = await screen.findByRole("region", { name: "OpenAI" });
    const line = within(card).getByText("Reserved for queued and running runs (not spent yet)");
    expect(line.nextElementSibling?.textContent).toBe("1.5000 USD");
    expect(within(card).getByText("11.00 USD left of 20.00 USD")).toBeTruthy();
    expect(within(card).getByRole("meter", { name: "OpenAI overall budget used" }).getAttribute("aria-valuenow")).toBe("45");
  });

  it("sets it with the version the page read, after a confirmation", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    const set = vi.spyOn(api, "setOverallBudget").mockResolvedValue({ budget: budget({ total_usd: "12", left_usd: "4.5", version: 3 }) });
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Change or correct" }));
    const form = await screen.findByRole("form", { name: "Set the OpenAI overall budget" });
    const save = within(form).getByRole("button", { name: "Save" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "12" } });
    expect(save.disabled).toBe(true);  // no reason yet
    fireEvent.change(within(form).getByLabelText("Why it changes"), { target: { value: "raised by the owner" } });
    fireEvent.click(save);
    expect(screen.getByText(/The OpenAI overall budget becomes 12.00 USD/)).toBeTruthy();  // the confirmation says what happens
    fireEvent.click(screen.getAllByRole("button", { name: "Save" }).at(-1)!);
    await waitFor(() => expect(set).toHaveBeenCalledWith("openai", { usd: "12", note: "raised by the owner", expected_version: 2 }));
    expect(await screen.findByText("Saved: the overall budget is 12.00 USD, 4.50 USD is left.")).toBeTruthy();
  });

  it("names a change made meanwhile and reads the budget again", async () => {
    const read = vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [JEV_NONE] });
    vi.spyOn(api, "setOverallBudget").mockRejectedValue(new ApiError(409, "revision_conflict", "The overall budget changed meanwhile; reload it"));
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Set it" }));
    const form = await screen.findByRole("form", { name: "Set the JEV overall budget" });
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "20" } });
    fireEvent.change(within(form).getByLabelText("Why it changes"), { target: { value: "an invented reason" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Save" }).at(-1)!);
    expect((await screen.findByRole("alert")).textContent).toBe("The overall budget changed meanwhile; reload it");
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  });

  it("records a correction with its sign", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    const fix = vi.spyOn(api, "correctOverallBudget").mockResolvedValue({ budget: budget({ left_usd: "1.6" }) });
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Change or correct" }));
    const form = await screen.findByRole("form", { name: "Correct what is spent on OpenAI" });
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "-0,10" } });
    fireEvent.change(within(form).getByLabelText("Why"), { target: { value: "given back" } });
    fireEvent.click(within(form).getByRole("button", { name: "Record the correction" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Record the correction" }).at(-1)!);
    await waitFor(() => expect(fix).toHaveBeenCalledWith("openai", { usd: "-0.10", note: "given back" }));
    expect(await screen.findByText("Correction recorded: 1.60 USD is left.")).toBeTruthy();
  });
});

describe("the System page's card", () => {
  it("shows what is left of each budget set, and links to its settings", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [JEV_NONE, budget({ left_usd: "0" })] });
    render(<OverallBudgetCard />);
    expect(await screen.findByText(/Nothing is left: a paid start with OpenAI is refused/)).toBeTruthy();
    expect(screen.queryByText("JEV")).toBeNull();
    expect(screen.getByRole("link", { name: "Settings" }).getAttribute("href")).toBe("#/settings/budget");
  });

  it("says when none is set", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [JEV_NONE] });
    render(<OverallBudgetCard />);
    expect(await screen.findByText(/No overall budget is set/)).toBeTruthy();
  });
});

describe("on the Settings page itself", () => {
  it("opens the cost budget's cards in its section", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [JEV_NONE, budget()] });
    render(<Settings section="budget" />);
    expect(await screen.findByRole("region", { name: "OpenAI" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "JEV" })).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: "Cost budget" })).toBeTruthy();
  });

  it("shows what is left on the Operations page", async () => {
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    vi.spyOn(api, "worker").mockResolvedValue({ running: true, workers: 1, slots: 1, stop_requested: false, jobs: {} });
    render(<Settings section="system" />);
    const card = await screen.findByRole("region", { name: "Overall budget" });
    expect(await within(card).findByText("12.50 USD left of 20.00 USD")).toBeTruthy();
  });
});

describe("one rule for a typed dollar amount", () => {
  it("reads a cost and an overall budget alike", () => {
    expect(parseUsd("0,012")).toBe("0.012");
    expect(parseUsd("1000", { digits: 3 })).toBeNull();
    expect(parseCost("1000").ok).toBe(false);
    expect(parseCost("999.5")).toEqual({ ok: true, value: "999.5" });
    expect(parseUsd("-2", { signed: true })).toBe("-2");
  });
});

describe("the edges", () => {
  it("counts an overall budget of 0 as used up", () => {
    expect(usedShare(budget({ total_usd: "0", left_usd: "0" }))).toBe(100);
    expect(budgetState(budget({ total_usd: "0", left_usd: "0" })).level).toBe("out");
  });

  it("refuses an amount that reads two ways and says why", async () => {
    expect(twoWays("1.000") && twoWays("2,500") && !twoWays("0.125") && !twoWays("12.50")).toBe(true);
    expect(parseUsd("1.000")).toBeNull();
    expect(parseCost("1,250").ok).toBe(false);
    vi.spyOn(api, "overallBudget").mockResolvedValue({ budgets: [budget()] });
    render(<OverallBudgetPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Change or correct" }));
    const form = screen.getByRole("form", { name: "Set the OpenAI overall budget" });
    fireEvent.change(within(form).getByLabelText("Amount (USD)"), { target: { value: "1.000" } });
    expect(within(form).getByText(/^1\.000 can be read two ways/)).toBeTruthy();
    expect((within(form).getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("names a failed read on the Cost budget page", async () => {
    vi.spyOn(api, "overallBudget").mockRejectedValue(new ApiError(503, "unavailable", "The local service is not reachable."));
    render(<OverallBudgetPanel />);
    expect((await screen.findByRole("alert")).textContent).toBe("The local service is not reachable.");
  });

  it("names a failed read on the Operations card", async () => {
    vi.spyOn(api, "overallBudget").mockRejectedValue(new ApiError(503, "unavailable", "The local service is not reachable."));
    render(<OverallBudgetCard />);
    expect(await screen.findByText("The local service is not reachable.")).toBeTruthy();
  });
});

