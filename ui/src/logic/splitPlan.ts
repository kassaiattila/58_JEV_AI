// 320 (batch scan split): a split's plan as the panel edits it - the pages where a new document starts and the pages
// left out with their reasons - and the parts it gives. A left-out page always ends the part before it, as a part is a
// run of pages that follow one another (the service refuses anything else).

export interface SplitPlan {
  /** the pages (from 2) where a new document starts */
  starts: ReadonlySet<number>;
  /** the pages left out, each with its reason (an empty reason while it is being typed) */
  leftOut: Readonly<Record<number, string>>;
}

/** The parts of the plan, in page order. */
export function partsOf(pageCount: number, plan: SplitPlan): number[][] {
  const parts: number[][] = [];
  let current: number[] = [];
  for (let page = 1; page <= pageCount; page += 1) {
    if (page in plan.leftOut) {
      if (current.length) parts.push(current);
      current = [];
      continue;
    }
    if (plan.starts.has(page) && current.length) {
      parts.push(current);
      current = [];
    }
    current.push(page);
  }
  if (current.length) parts.push(current);
  return parts;
}

/** The plan that gives these parts and left-out pages (a split in force, or a suggestion). */
export function planOf(parts: number[][], leftOut: Record<string | number, string> = {}): SplitPlan {
  const left: Record<number, string> = {};
  for (const [page, reason] of Object.entries(leftOut)) left[Number(page)] = reason;
  return { starts: new Set(parts.map((p) => p[0]).filter((page) => page > 1)), leftOut: left };
}

/** Whether two plans give the same parts and leave out the same pages for the same reasons. */
export function samePlan(pageCount: number, a: SplitPlan, b: SplitPlan): boolean {
  const reasons = (p: SplitPlan) => JSON.stringify(Object.entries(p.leftOut).map(([k, v]) => [Number(k), v.trim()])
    .sort((x, y) => (x[0] as number) - (y[0] as number)));
  return JSON.stringify(partsOf(pageCount, a)) === JSON.stringify(partsOf(pageCount, b)) && reasons(a) === reasons(b);
}

/** What holds the plan back from being saved, or null: a left-out page without its reason, or nothing to split. */
export function planProblem(pageCount: number, plan: SplitPlan): "reason" | "nothing" | "empty" | null {
  if (Object.values(plan.leftOut).some((reason) => !reason.trim())) return "reason";
  const parts = partsOf(pageCount, plan);
  if (!parts.length) return "empty";
  if (parts.length === 1 && !Object.keys(plan.leftOut).length) return "nothing";
  return null;
}
