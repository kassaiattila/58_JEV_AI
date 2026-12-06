// 320 (batch scan split; the owner's decisions of 2026-12-06): a batch's PDF in which several documents were scanned
// one after another is cut into one part per document. The panel opens above the item list, as the removal form does:
// each document's pages in a row of their own, each page with "New document from here" and "Leave out" (a left-out page
// needs its reason; a document's first page offers "Join to the previous document" instead); the code's suggestion
// is the starting point when the PDF is not split yet. Saving writes the parts
// as items of the batch; the original stays in the list, marked, and no run processes it. A split can be made again or
// undone with a reason.
import { useState, type FormEvent } from "react";
import { api, ApiError, getActor, type ItemSplitView, type KeptSplitSuggestion, type Workpackage } from "../api";
import { ConfirmButton } from "../components/ConfirmButton";
import { FormActions } from "../components/FormActions";
import { useLoad } from "../hooks";
import { t, useLocale } from "../i18n";
import { partsOf, planOf, planProblem, samePlan, type SplitPlan } from "../logic/splitPlan";

const THUMB_DPI = 72;

function suggestionLine(kept: KeptSplitSuggestion | null): string {
  if (!kept) return t("No suggestion yet.");
  const s = kept.suggestion;
  switch (kept.state) {
    case "queued": return t("The suggestion is being prepared in the background.");
    case "single_page": return t("A single page: there is nothing to split.");
    case "too_many_pages": return t("Too many pages for a suggestion: set the boundaries by hand.");
    case "failed": return t("The pages could not be read for a suggestion: set the boundaries by hand.");
    default:
      if (!s?.several) return t("The suggestion sees one document.");
      return s.sure ? t("The suggestion: {{n}} documents, every boundary sure.", { n: s.parts.length })
        : t("The suggestion: {{n}} documents; check the boundaries.", { n: s.parts.length });
  }
}

function errorText(e: unknown): string {
  const err = e as ApiError;
  if (err.status === 409) return t("The package changed meanwhile. We refreshed the list: check it and try again.");
  if (err.status === 422 && !getActor()) return t("Choose your name at the top first: a split is recorded with it.");
  return err.message;
}

export function SplitPanel({ wp, itemId, onClose, onChanged }: {
  wp: Workpackage;
  itemId: string;
  onClose: () => void;
  /** the package changed (split, split again or undone): the caller reloads it */
  onChanged: () => void;
}) {
  useLocale();
  const loaded = useLoad(`split:${wp.id}:${itemId}:${wp.revision}`, () => api.itemSplit(wp.id, itemId));
  if (loaded.error) {
    return (
      <section className="inline-form split-panel" aria-label={t("Split the PDF")}>
        <p className="notice error" role="alert">{loaded.error.message}</p>
        <FormActions onCancel={onClose} cancelLabel={t("Close")} />
      </section>
    );
  }
  if (!loaded.data) return <p className="muted small" role="status">{t("Loading…")}</p>;
  return <SplitEditor key={`${loaded.data.revision}:${loaded.data.split?.version ?? 0}`} wp={wp} view={loaded.data}
    onClose={onClose} onChanged={onChanged} />;
}

function SplitEditor({ wp, view, onClose, onChanged }: {
  wp: Workpackage; view: ItemSplitView; onClose: () => void; onChanged: () => void;
}) {
  useLocale();
  const count = view.page_count;
  const suggested = view.suggestion?.suggestion?.several ? planOf(view.suggestion.suggestion.parts) : null;
  const current = view.split ? planOf(view.split.parts.map((p) => p.pages), view.split.left_out) : null;
  const [plan, setPlan] = useState<SplitPlan>(current ?? suggested ?? { starts: new Set(), leftOut: {} });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [undoReason, setUndoReason] = useState("");
  const parts = partsOf(count, plan);
  const problem = planProblem(count, plan);
  const unchanged = current !== null && samePlan(count, plan, current);
  const page = (n: number) => api.pageUrl(wp.id, view.item_id, n, THUMB_DPI);

  function toggleStart(n: number) {
    const starts = new Set(plan.starts);
    if (starts.has(n)) starts.delete(n); else starts.add(n);
    setPlan({ ...plan, starts });
  }

  function toggleLeftOut(n: number, on: boolean) {
    const leftOut = { ...plan.leftOut };
    if (on) leftOut[n] = ""; else delete leftOut[n];
    setPlan({ ...plan, leftOut });
  }

  async function act(call: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await call();
      onChanged();
      onClose();
    } catch (e) {
      setError(errorText(e));
      if ((e as ApiError).status === 409) onChanged();
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (problem || unchanged) return;
    const leftOut = Object.fromEntries(Object.entries(plan.leftOut).map(([k, v]) => [k, v.trim()]));
    void act(() => api.splitItem(wp.id, view.item_id, wp.revision, parts, leftOut));
  }

  const note = problem === "reason" ? t("Every page left out needs its reason.")
    : problem === "nothing" ? t("Mark where a new document starts, or leave a page out.")
      : unchanged ? t("This is the split in force.") : null;
  const left = Object.keys(plan.leftOut).map(Number).sort((a, b) => a - b);
  const startsBySuggestion = suggested?.starts ?? new Set<number>();

  return (
    <form className="inline-form split-panel" onSubmit={submit} aria-label={t("Split the PDF")}>
      <div className="split-head">
        <h3>{t("Split “{{name}}”", { name: view.name })}</h3>
        <p className="muted small">
          {t("{{n}} pages", { n: count })} · {suggestionLine(view.suggestion)}
          {view.split ? <> · {view.split.source === "suggestion"
            ? t("Split into {{n}} parts by the sure suggestion.", { n: view.split.parts.length })
            : t("Split into {{n}} parts by {{who}}.", { n: view.split.parts.length, who: view.split.created_by ?? "?" })}</> : null}
        </p>
        <p className="muted small">{t("Mark where a new document starts. Every page goes into one part or is left out with its reason; the pages are copied unchanged, and the original stays in the batch without being processed.")}</p>
        {suggested && !samePlan(count, plan, suggested) ? (
          <button type="button" className="quiet small-btn" onClick={() => setPlan(suggested)}>{t("Use the suggestion")}</button>
        ) : null}
      </div>
      {error ? <p className="notice error" role="alert">{error}</p> : null}
      <ol className="split-parts">
        {parts.map((pages, k) => (
          <li key={pages[0]} className="split-part">
            <h4 className="split-part-title">{pages.length === 1
              ? t("Document {{k}} · page {{a}}", { k: k + 1, a: pages[0] })
              : t("Document {{k}} · pages {{a}}–{{b}}", { k: k + 1, a: pages[0], b: pages[pages.length - 1] })}</h4>
            <ul className="split-pages">
              {pages.map((n) => (
                <PageTile key={n} n={n} src={page(n)} starts={plan.starts.has(n)} suggested={startsBySuggestion.has(n)}
                  onToggleStart={n > 1 && !(n - 1 in plan.leftOut) ? () => toggleStart(n) : undefined}
                  onLeaveOut={() => toggleLeftOut(n, true)} />
              ))}
            </ul>
          </li>
        ))}
      </ol>
      {left.length ? (
        <div className="split-left" role="group" aria-label={t("Pages left out")}>
          <h4 className="split-part-title">{t("Left out ({{n}})", { n: left.length })}</h4>
          <ul className="split-pages">
            {left.map((n) => (
              <li key={n} className="split-page is-left">
                <img className="split-thumb" src={page(n)} alt={t("Page {{n}}", { n })} loading="lazy" />
                <span className="small">{t("Page {{n}}", { n })}</span>
                <input value={plan.leftOut[n]} maxLength={500} required aria-label={t("Why is page {{n}} left out?", { n })}
                  placeholder={t("why: a blank page, a separator sheet")}
                  onChange={(e) => setPlan({ ...plan, leftOut: { ...plan.leftOut, [n]: e.target.value } })} />
                <button type="button" className="quiet small-btn" onClick={() => toggleLeftOut(n, false)}>{t("Take it back")}</button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <FormActions onCancel={onClose} busy={busy} note={note} start={view.split ? (
        <div className="split-undo">
          <input value={undoReason} maxLength={500} aria-label={t("Why undo the split?")}
            placeholder={t("why undo: one document after all")} onChange={(e) => setUndoReason(e.target.value)} />
          <ConfirmButton className="secondary" disabled={busy || !undoReason.trim()}
            question={t("The parts leave the batch, and the original is processed again as one document.")}
            onConfirm={() => void act(() => api.undoItemSplit(wp.id, view.item_id, wp.revision, undoReason.trim()))}>
            {t("Undo the split")}</ConfirmButton>
        </div>
      ) : null}>
        <button type="submit" className="primary" disabled={busy || problem !== null || unchanged}>
          {view.split ? t("Split again into {{n}} parts", { n: parts.length }) : t("Split into {{n}} parts", { n: parts.length })}
        </button>
      </FormActions>
    </form>
  );
}

function PageTile({ n, src, starts, suggested, onToggleStart, onLeaveOut }: {
  n: number; src: string; starts: boolean; suggested: boolean;
  /** none for the first page, or after a page left out: a document always starts there */
  onToggleStart?: () => void;
  onLeaveOut: () => void;
}) {
  useLocale();
  return (
    <li className="split-page">
      <img className="split-thumb" src={src} alt={t("Page {{n}}", { n })} loading="lazy" />
      <span className="small">{t("Page {{n}}", { n })}{suggested ? <span className="muted"> · {t("suggested start")}</span> : null}</span>
      {onToggleStart ? (
        <button type="button" className="secondary small-btn" onClick={onToggleStart}>
          {starts ? t("Join to the previous document") : t("New document from here")}</button>
      ) : null}
      <button type="button" className="quiet small-btn" onClick={onLeaveOut}>{t("Leave out")}</button>
    </li>
  );
}
