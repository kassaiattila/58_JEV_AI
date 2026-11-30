// 282 (V5, the owner's decision of 2026-11-29): the review marks a page whose text came from text recognition (a text
// PDF's scanned page, or every page of a scan) beside the pager, and a native element located on a recognised word
// layer beside its location. Artificial data, no service.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type DsPage, type ItemResult, type RunView, type SourcePage, type Workpackage } from "../api";
import { setLanguage } from "../i18n";
import type { NativeElement, NativeSourcePage } from "../native";
import { ReviewWorkspace } from "../views/ReviewWorkspace";
import { NativeSourceViewer } from "./NativeSourceViewer";
import { PageViewer } from "./PageViewer";

const PAGE_HINT = "Ennek az oldalnak a szövegét szövegfelismerés olvasta ki a képéből, nem a PDF szövegrétegéből. Az értékeket vesd össze a képpel.";

afterEach(async () => { vi.restoreAllMocks(); await setLanguage("hu"); });

function viewer(pageCount: number, recognisedPages?: number[]) {
  const pages: SourcePage[] = Array.from({ length: pageCount }, (_, i) => ({ page: i + 1, width_pt: 595, height_pt: 842 }));
  return render(
    <PageViewer pageUrl={(n) => `/page-${n}.png`} pages={pages} pageCount={pageCount} prov={{}} activeField={null}
      focusRequest={0} colorOf={() => "check"} labelOf={(f) => f} onPickField={() => {}} onChooseAlternative={() => {}}
      selectMode={false} words={null} selected={[]} onSelect={() => {}} recognisedPages={recognisedPages} />,
  );
}

describe("282 the classic review marks a recognised page", () => {
  it("only on the recognised page, beside the pager, with what it means", () => {
    viewer(3, [2]);
    expect(screen.queryByText("Felismert oldal")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Következő oldal" }));
    const toolbar = screen.getByRole("toolbar", { name: "Oldalkép" });
    expect(within(toolbar).getByText("Felismert oldal").getAttribute("title")).toBe(PAGE_HINT);
    expect(screen.getAllByText("Felismert oldal")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Következő oldal" }));
    expect(screen.queryByText("Felismert oldal")).toBeNull();
  });

  it("a one-page document is marked too", () => {
    viewer(1, [1]);
    expect(screen.getByText("Felismert oldal")).toBeTruthy();
  });

  it("a document without recognised pages has no marker", () => {
    viewer(2);
    fireEvent.click(screen.getByRole("button", { name: "Következő oldal" }));
    expect(screen.queryByText("Felismert oldal")).toBeNull();
  });

  it("in English as well", async () => {
    await setLanguage("en");
    viewer(1, [1]);
    expect(screen.getByText("Recognised page")).toBeTruthy();
  });
});

describe("282 the review takes the recognised pages from the word layer", () => {
  const RUN = "run-000000000282";
  function view(): RunView {
    const runs: DsPage = { dataset: { name: "runs", label: "Futások", scope: ["workpackage_id"], optional_scope: [], natural_sort: [] },
      columns: [], rows: [{ _key: RUN, run_id: RUN }], total: 1, matched: 1, offset: 0, limit: 1, facets: {} };
    vi.spyOn(api, "datasetQuery").mockResolvedValue(runs);
    return {
      run: { run_id: RUN, approval: null, items: [{ item_id: "a", status: "done", final_status: "needs_review" }],
        input: { items: [{ item_id: "a", source_path: "C:/x/a.pdf" }] } },
      titles: {}, open_reasons: {}, earlier_open_reasons: {},
    } as unknown as RunView;
  }
  function item(source: ItemResult["source"], pageCount: number): ItemResult {
    return {
      run_id: RUN, item_id: "a", page_count: pageCount,
      extraction: { doc_type: "invoice_hu", arm: "S", datapoints: { invoice_number: "MINTA-1" }, field_conf: {}, validation: [],
        final_status: "needs_review", review_reasons: [] },
      correction: { run_id: RUN, item_id: "a", revision: 0, fields: {}, sources: {}, confirmed: {}, actor: null, note: null, created_at: null },
      effective: { invoice_number: "MINTA-1" }, open_reasons: [], earlier_open_reasons: [],
      provenance: { invoice_number: { status: "located", method: "pick", alternatives: [], confidence: 0.99 } },
      source,
    } as ItemResult;
  }
  async function open(result: ItemResult) {
    vi.spyOn(api, "run").mockResolvedValue(view());
    vi.spyOn(api, "settings").mockResolvedValue({ confidence_bands: { confident: 0.9, check: 0.5 } });
    vi.spyOn(api, "words").mockReturnValue(new Promise(() => {}));
    vi.spyOn(api, "item").mockResolvedValue(result);
    window.location.hash = "";
    render(<ReviewWorkspace wp={{ id: "wp-282" } as Workpackage} itemId="a" />);
    await waitFor(() => expect(screen.getByRole("toolbar", { name: "Oldalkép" })).toBeTruthy());
  }

  it("a text PDF's scanned page, by its own page source", async () => {
    await open(item({ layer_id: "L", text_source: "pdf", pages: [
      { page: 1, width_pt: 595, height_pt: 842 }, { page: 2, width_pt: 595, height_pt: 842, source: "ocr" }] }, 2));
    expect(screen.queryByText("Felismert oldal")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Következő oldal" }));
    expect(screen.getByText("Felismert oldal")).toBeTruthy();
  });

  it("every page of a scan, by the layer's text source", async () => {
    await open(item({ layer_id: "L", text_source: "ocr", pages: [
      { page: 1, width_pt: 595, height_pt: 842 }, { page: 2, width_pt: 595, height_pt: 842 }] }, 2));
    expect(screen.getByText("Felismert oldal")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Következő oldal" }));
    expect(screen.getByText("Felismert oldal")).toBeTruthy();
  });

  it("a text PDF without scanned pages has no marker", async () => {
    await open(item({ layer_id: "L", text_source: "pdf", pages: [{ page: 1, width_pt: 595, height_pt: 842 }] }, 1));
    expect(screen.queryByText("Felismert oldal")).toBeNull();
  });
});

describe("282 the native review marks an element on a recognised word layer", () => {
  function element(id: string, layer: string, page: number, text: string): NativeElement {
    return { element_id: id, parent_id: null, order: page, kind: "text", availability: "read", text, cell: null, hidden: false,
      locator: { kind: "pdf", source_layer_id: layer, page, word_ids: [0] }, occurrence_id: "o0", attempt_id: "read:o0",
      reader_key: "k".repeat(64) } as unknown as NativeElement;
  }
  function source(recognised?: string[]): NativeSourcePage {
    return {
      publication_id: "np-1", reading_id: "nr-1", result_version: "v".repeat(64), bundle_sha256: "b".repeat(64), source_sha256: "s".repeat(64),
      occurrences: [{ occurrence_id: "o0", parent_id: null, source_version: "synthetic", original_name: "mixed.pdf", role: "document",
        acquisition: "received", object_sha256: "s".repeat(64), issues: [] }],
      results: [], elements: [element("e1", "text-layer", 1, "Cover page line"), element("e2", "ocr-layer", 2, "Scanned page line")],
      texts: {}, offset: 0, limit: 200, total: 2, has_more: false, next_offset: null,
      ...(recognised ? { recognised_layers: recognised } : {}),
    } as unknown as NativeSourcePage;
  }

  it("only the element located on a recognised layer, beside its location, with what it means", () => {
    render(<NativeSourceViewer source={source(["ocr-layer"])} selected={null} citation={null} onPick={() => {}} />);
    const marks = screen.getAllByText("Felismert oldal");
    expect(marks).toHaveLength(1);
    expect(marks[0].closest("article")?.textContent).toContain("Scanned page line");
    expect(marks[0].getAttribute("title")).toBe("Ezt a szöveget szövegfelismerés olvasta ki az oldal képéből, nem a PDF szövegrétegéből.");
    expect(marks[0].parentElement?.querySelector(".native-source-location")?.textContent).toBe("2. oldal");
  });

  it("a source page without recognised layers (an earlier service) marks nothing", () => {
    render(<NativeSourceViewer source={source()} selected={null} citation={null} onPick={() => {}} />);
    expect(screen.queryByText("Felismert oldal")).toBeNull();
  });
});
