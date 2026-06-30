/**
 * Shared number formatters. Defensively coerce string-shaped numbers
 * (Athena ships every column as a string when paths forget to cast).
 *
 * Locale is pinned to en-US because the demo dataset is USD and the
 * thousands grouping is "1,234". If we ever localize, swap to
 * `undefined` (browser default) and surface the choice via a context.
 */

const LOCALE = 'en-US';

/** Integer with thousands separator. "" / null / NaN → "0". */
export function formatInt(raw: unknown): string {
  if (raw == null || raw === '') return '0';
  const n = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(n)) return '0';
  return Math.trunc(n).toLocaleString(LOCALE);
}

/** Money — always 2 decimals, thousands separator. No currency symbol. */
export function formatMoney(raw: unknown): string {
  if (raw == null || raw === '') return '0.00';
  const n = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(n)) return '0.00';
  return n.toLocaleString(LOCALE, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/**
 * Adaptive numeric format — integer if the value is integer, else 2-dp.
 * Matches the chart axis auto-detection so list-row labels and chart
 * axes agree on shape.
 */
export function formatNumber(raw: unknown): string {
  if (raw == null || raw === '') return '0';
  const n = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(n)) return '0';
  return Number.isInteger(n)
    ? n.toLocaleString(LOCALE)
    : n.toLocaleString(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
