// 289 (the owner's request and decisions of 2026-12-02): Settings › Overall budget - per paid budget (OpenAI, which
// OpenAI Decisions also spends; JEV; Azure) what the owner approved, what is spent (in the call log, on other store
// copies, by correction), what is held for calls whose cost is not known yet, and what is left. The owner sets the
// overall budget (every change a version, with who and why) and corrects what is spent; a run, measurement or command
// whose budget is larger than what is left does not start (`jav/core/overall_budget.py`). The System page shows what is
// left in one card (`OverallBudgetCard`). The same as `python -m jav.cli budget`.
import { useState } from "react";
import { api, ApiError, type OverallBudget } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { FormActions } from "../../components/FormActions";
import { VersionState } from "../../components/VersionState";
import { useLoad } from "../../hooks";
import { t, useLocale } from "../../i18n";
import { usd, usdBudget, when } from "../../labels";
import { parseUsd, twoWays } from "../../logic/usdAmount";
import { settingsHash } from "../../route";

/** An amount typed by a person (the shared rule, `logic/usdAmount.ts`; `signed`: a correction's minus sign too). */
export const parseAmount = (text: string, signed = false): string | null => parseUsd(text, { signed });

/** How much of the overall budget is used (spent and held), 0-100, for its bar; null without an overall budget. */
export function usedShare(b: OverallBudget): number | null {
  if (b.total_usd === null || b.left_usd === null) return null;
  const total = Number(b.total_usd);
  if (!(total > 0)) return 100;
  return Math.min(100, Math.max(0, ((total - Number(b.left_usd)) / total) * 100));
}

/** The budget's state in one sentence: none set, something left, or nothing left. */
export function budgetState(b: OverallBudget): { level: "none" | "ok" | "out"; text: string } {
  if (b.total_usd === null || b.left_usd === null)
    return { level: "none", text: t("No overall budget is set: a paid start is checked only against its own budget.") };
  if (Number(b.left_usd) <= 0)
    return { level: "out", text: t("Nothing is left: a paid start with {{label}} is refused until the overall budget is raised.", { label: b.label }) };
  return { level: "ok", text: t("{{left}} left of {{total}}", { left: usdBudget(b.left_usd), total: usdBudget(b.total_usd) }) };
}

const MARK = { none: "s-held", ok: "s-done", out: "s-failed" } as const;

/** Why a typed amount is not taken: read two ways ("1.000"), or not a number (the example fitting the field). */
function amountProblem(text: string, notANumber: string): string {
  return twoWays(text)
    ? t("{{value}} can be read two ways: write the amount without a thousands separator (1000) or with two decimals (1.00)", { value: text.trim() })
    : notANumber;
}

function Breakdown({ b }: { b: OverallBudget }) {
  return (
    <dl className="kv">
      <dt>{t("Overall budget")}</dt><dd className="tnum">{b.total_usd === null ? t("not set") : usd(b.total_usd)}</dd>
      <dt>{t("Spent (this installation's call log)")}</dt><dd className="tnum">{usd(b.spent_here_usd)}</dd>
      <dt>{t("Spent on other store copies")}</dt><dd className="tnum">{usd(b.spent_elsewhere_usd)}</dd>
      <dt>{t("Corrections")}</dt><dd className="tnum">{usd(b.corrections_usd)}</dd>
      <dt>{t("Held for calls whose cost is not known yet")}</dt><dd className="tnum">{usd(b.held_usd)}</dd>
      <dt>{t("Reserved for queued and running runs (not spent yet)")}</dt><dd className="tnum">{usd(b.reserved_for_runs_usd)}</dd>
      <dt>{t("Left")}</dt><dd className="tnum"><strong>{b.left_usd === null ? "–" : usd(b.left_usd)}</strong></dd>
    </dl>
  );
}

/** The two changes a person makes: the overall budget itself (a new version) and a correction of what is spent. */
function Changes({ b, onDone }: { b: OverallBudget; onDone: () => void }) {
  const [total, setTotal] = useState("");
  const [why, setWhy] = useState("");
  const [fix, setFix] = useState("");
  const [fixWhy, setFixWhy] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ error: boolean; warn?: boolean; text: string } | null>(null);
  const amount = parseAmount(total);
  const fixAmount = parseAmount(fix, true);
  const canSet = amount !== null && why.trim().length > 0;
  const canFix = fixAmount !== null && Number(fixAmount) !== 0 && fixWhy.trim().length > 0;

  async function act(call: () => Promise<{ budget: OverallBudget }>, done: (row: OverallBudget) => string, clear: () => void) {
    setBusy(true);
    setMsg(null);
    try {
      const res = await call();
      clear();
      setMsg({ error: false, warn: Boolean(res.budget.status_error), text: done(res.budget) });  // 312: saved, status unread
    } catch (e) {
      setMsg({ error: true, text: e instanceof ApiError ? e.message : String(e) });  // a change made meanwhile: reloaded below
    } finally {
      setBusy(false);
      onDone();
    }
  }
  const left = (row: OverallBudget) => (row.left_usd === null ? "–" : usdBudget(row.left_usd));

  return (
    <>
      <form className="budget-form" aria-label={t("Set the {{label}} overall budget", { label: b.label })} onSubmit={(e) => e.preventDefault()}>
        <h4>{b.total_usd === null ? t("Set the overall budget") : t("Change the overall budget")}</h4>
        <div className="form-row">
          <label className="block budget-amount">{t("Amount (USD)")}
            <input value={total} onChange={(e) => { setTotal(e.target.value); setMsg(null); }} inputMode="decimal"
              placeholder={b.total_usd ?? ""} aria-invalid={total.trim() !== "" && amount === null} />
          </label>
          <label className="block grow">{t("Why it changes")}
            <input value={why} onChange={(e) => { setWhy(e.target.value); setMsg(null); }} maxLength={500}
              placeholder={t("for example the owner's decision and its date")} />
          </label>
        </div>
        {total.trim() !== "" && amount === null ? <p className="notice error small">{amountProblem(total, t("The amount is not a number (for example 20 or 12.50)."))}</p> : null}
        <FormActions busy={busy} note={canSet ? null : t("Give the amount and why it changes.")}>
          <ConfirmButton className={canSet ? "primary" : "secondary"} disabled={!canSet || busy}
            question={t("The {{label}} overall budget becomes {{amount}}. Every paid start is checked against what is left of it.", { label: b.label, amount: usdBudget(amount ?? "0") })}
            onConfirm={() => void act(() => api.setOverallBudget(b.budget, { usd: amount ?? "", note: why.trim(), expected_version: b.version ?? 0 }),
              (row) => row.status_error
                ? t("Saved: the overall budget is {{total}}; what is left cannot be read now ({{error}}).", { total: usdBudget(row.total_usd), error: row.status_error })
                : t("Saved: the overall budget is {{total}}, {{left}} is left.", { total: usdBudget(row.total_usd), left: left(row) }),
              () => { setTotal(""); setWhy(""); })}>
            {t("Save")}
          </ConfirmButton>
        </FormActions>
      </form>
      <form className="budget-form" aria-label={t("Correct what is spent on {{label}}", { label: b.label })} onSubmit={(e) => e.preventDefault()}>
        <h4>{t("Correct what is spent")}</h4>
        <p className="muted small">{t("A positive amount adds to what is spent (spent where no call log shows it, for example on a deleted store copy); a negative one takes off it (given back).")}</p>
        <div className="form-row">
          <label className="block budget-amount">{t("Amount (USD)")}
            <input value={fix} onChange={(e) => { setFix(e.target.value); setMsg(null); }} inputMode="decimal"
              aria-invalid={fix.trim() !== "" && fixAmount === null} />
          </label>
          <label className="block grow">{t("Why")}
            <input value={fixWhy} onChange={(e) => { setFixWhy(e.target.value); setMsg(null); }} maxLength={500} />
          </label>
        </div>
        {fix.trim() !== "" && fixAmount === null ? <p className="notice error small">{amountProblem(fix, t("The amount is not a number (for example 0.25 or -0.10)."))}</p> : null}
        <FormActions busy={busy}>
          <ConfirmButton className="secondary" disabled={!canFix || busy}
            question={t("{{amount}} is recorded as a correction of what is spent on {{label}}.", { amount: usd(fixAmount ?? "0"), label: b.label })}
            onConfirm={() => void act(() => api.correctOverallBudget(b.budget, { usd: fixAmount ?? "", note: fixWhy.trim() }),
              (row) => row.status_error
                ? t("Correction recorded; what is left cannot be read now ({{error}}).", { error: row.status_error })
                : t("Correction recorded: {{left}} is left.", { left: left(row) }),
              () => { setFix(""); setFixWhy(""); })}>
            {t("Record the correction")}
          </ConfirmButton>
        </FormActions>
      </form>
      {msg ? <p className={msg.error ? "notice error" : msg.warn ? "notice warn small" : "muted small"} role={msg.error ? "alert" : "status"}>{msg.text}</p> : null}
    </>
  );
}

function History({ b }: { b: OverallBudget }) {
  if (!b.history.length && !b.corrections.length) return null;
  return (
    <details className="budget-history">
      <summary>{t("History: {{versions}} version(s), {{corrections}} correction(s)", { versions: b.history.length, corrections: b.corrections.length })}</summary>
      {b.history.length ? (
        <table className="table compact" aria-label={t("Versions")}>
          <thead><tr><th className="num">{t("Version")}</th><th className="num">{t("Amount")}</th><th>{t("State")}</th><th>{t("Set by")}</th></tr></thead>
          <tbody>
            {b.history.map((h) => (
              <tr key={h.version}>
                <td className="num tnum">{t("version {{n}}", { n: h.version })}</td>
                <td className="num tnum">{usd(h.usd)}</td>
                <td><VersionState state={h.state} /></td>
                <td><span>{h.by}</span> <span className="muted tnum">{when(h.at)}</span><span className="muted small default-note">{h.note}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {b.corrections.length ? (
        <table className="table compact" aria-label={t("Corrections")}>
          <thead><tr><th className="num">{t("Amount")}</th><th>{t("Why")}</th><th>{t("Made by")}</th></tr></thead>
          <tbody>
            {b.corrections.map((k, i) => (
              <tr key={`${k.at}-${i}`}>
                <td className="num tnum">{usd(k.usd)}</td>
                <td>{k.note}</td>
                <td><span>{k.by}</span> <span className="muted tnum">{when(k.at)}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </details>
  );
}

function BudgetCard({ b, onDone }: { b: OverallBudget; onDone: () => void }) {
  const [editing, setEditing] = useState(false);
  const state = budgetState(b);
  const share = usedShare(b);
  const active = b.history.find((h) => h.state === "active");
  return (
    <section className="card wide" aria-label={b.label}>
      <div className="card-head">
        <h3>{b.label}</h3>
        {/* the card's main action at the right end of its title row: the two changes open under the figures */}
        <button type="button" className="secondary small-btn" aria-expanded={editing} onClick={() => setEditing((e) => !e)}>
          {editing ? t("Close") : b.total_usd === null ? t("Set it") : t("Change or correct")}
        </button>
      </div>
      <p role="status" className={state.level === "out" ? "notice error" : ""}>
        <span className={`status ${MARK[state.level]}`}>{state.level === "none" ? t("Not set") : state.level === "out" ? t("Used up") : t("Left")}</span>{" "}
        <span className={state.level === "ok" ? "tnum" : ""}>{state.text}</span>
      </p>
      {active ? <p className="muted small">{t("Version {{n}}, set by {{by}}, {{when}}", { n: active.version, by: active.by, when: when(active.at) })}</p> : null}
      {share !== null ? (
        <div className="bar" role="meter" aria-label={t("{{label}} overall budget used", { label: b.label })}
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share)}>
          <span style={{ width: `${share}%` }} />
        </div>
      ) : null}
      <Breakdown b={b} />
      {editing ? <Changes b={b} onDone={onDone} /> : null}
      <History b={b} />
    </section>
  );
}

export function OverallBudgetPanel() {
  useLocale();
  const d = useLoad("overall-budget", api.overallBudget);
  return (
    <div className="stage-stack">
      <p className="small">{t("What is spent counts every paid call of this installation, also those a measurement made on a store copy; what is held is the maximum of the calls whose cost is not known yet; what the queued and running runs have not spent of their budgets yet is reserved for them. A run, a measurement or a command whose budget is larger than what is left does not start, and says how much is left.")}</p>
      {d.error ? <p className="notice error" role="alert">{d.error.message}</p> : null}
      {d.data ? d.data.budgets.map((b) => <BudgetCard key={b.budget} b={b} onDone={d.reload} />)
        : !d.error ? <p className="muted">{t("Loading…")}</p> : null}
    </div>
  );
}

/** 289: what is left of each overall budget set, on the System page, with the way to its settings. */
export function OverallBudgetCard() {
  useLocale();
  const d = useLoad("overall-budget", api.overallBudget, 60000);
  const set = d.data?.budgets.filter((b) => b.total_usd !== null) ?? [];
  return (
    <section className="card wide" aria-label={t("Overall budget")}>
      <div className="card-head">
        <h3>{t("Overall budget")}</h3>
        <a className="button secondary small-btn" href={settingsHash("budget")}>{t("Settings")}</a>
      </div>
      {d.error ? <p className="notice error">{d.error.message}</p> : null}
      {d.data && !set.length ? <p className="muted small">{t("No overall budget is set: a paid start is checked only against its own budget.")}</p> : null}
      {set.map((b) => {
        const state = budgetState(b);
        return (
          <p key={b.budget} className={state.level === "out" ? "notice error" : ""}>
            <span className={`status ${MARK[state.level]}`}>{b.label}</span>{" "}
            <span className={state.level === "ok" ? "tnum" : ""}>{state.text}</span>
          </p>
        );
      })}
    </section>
  );
}
