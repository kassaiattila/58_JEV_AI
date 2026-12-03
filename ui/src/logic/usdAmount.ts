// 289 (review): a dollar amount a person types, read by one rule wherever one is typed - the actual cost of an
// uncertain call (076) and the overall budget and its corrections (289).

/** One separator after a non-zero number and exactly three digits ("1.000", "2,500"): a thousands separator or a
 *  decimal one, so it is refused, as the service and the shared number rule refuse it (081). */
export const twoWays = (text: string): boolean => /^-?[1-9]\d{0,2}[.,]\d{3}$/.test(text.trim());

/** The amount with a decimal point (a decimal comma is taken too) and at most six decimals; null when it is not one
 *  or can be read two ways. `digits`: at most so many digits before the point; `signed`: a minus sign is allowed. */
export function parseUsd(text: string, { digits = 6, signed = false }: { digits?: number; signed?: boolean } = {}): string | null {
  if (twoWays(text)) return null;
  const s = text.trim().replace(",", ".");
  return new RegExp(`^${signed ? "-?" : ""}\\d{1,${digits}}(\\.\\d{1,6})?$`).test(s) ? s : null;
}
