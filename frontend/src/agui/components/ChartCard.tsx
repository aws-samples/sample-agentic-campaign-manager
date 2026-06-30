/**
 * Inline chart card — frontend renderer for the agent's `render_chart`
 * tool call. The agent declares WHAT (chart_type, fields, values); this
 * component owns LAYOUT (sizing, padding, title placement) and the
 * deterministic Vega-Lite spec build.
 *
 * One card per `render_chart` call. The chat surface stacks them in
 * tool-call order — that stacking IS the dashboard. The agent never
 * directs side-by-side / grid placement.
 */

import { Component, type ReactNode } from 'react';
import { Vega } from 'react-vega';
import type { ChartArgs } from './chartTypes';

const DEFAULT_CHART_WIDTH = 460;
const DEFAULT_CHART_HEIGHT = 280;
// Card horizontal padding (12 left + 14 right). Subtracted from the
// outer width before sizing the Vega spec so the SVG (plot + axes +
// legend) fits inside the card instead of bleeding past it.
const CARD_PADDING_X = 12 + 14;
// Vega-Lite needs extra room beyond the plot rect for axis labels +
// legend; pad another ~20px so wide axis labels don't push the SVG
// past the card edge.
const CHART_INSET = 20;

export function ChartCard({
  args,
  width = DEFAULT_CHART_WIDTH,
  height = DEFAULT_CHART_HEIGHT,
}: {
  args: ChartArgs;
  width?: number;
  height?: number;
}): ReactNode {
  const innerWidth = Math.max(160, width - CARD_PADDING_X - CHART_INSET);
  const spec = buildVegaLiteSpec(args, innerWidth, height);
  return (
    <div
      style={{
        boxSizing: 'border-box',
        width: '100%',
        margin: '6px 0',
        padding: '12px 14px 14px',
        background: '#fff',
        border: '1px solid #e2e8f0',
        borderRadius: 8,
        boxShadow: '0 1px 2px rgba(15,23,42,0.04)',
        overflow: 'hidden',
      }}
    >
      <ChartErrorBoundary args={args}>
        <Vega spec={spec} actions={false} renderer="svg" />
      </ChartErrorBoundary>
    </div>
  );
}

/**
 * Deterministic Vega-Lite v5 spec from a small structured arg surface.
 * The agent never emits raw spec — keeps the LLM out of the part of
 * the schema where mistakes turn into "data.url loads remote JSON".
 *
 * Sanitization: `data.url`, top-level `params`, and `encoding.href` are
 * never produced by this builder, so the spec is safe by construction.
 */
export function buildVegaLiteSpec(
  args: ChartArgs,
  width: number = DEFAULT_CHART_WIDTH,
  height: number = DEFAULT_CHART_HEIGHT,
): Record<string, unknown> {
  const {
    chart_type,
    title,
    x_field,
    y_field,
    series_field,
    x_type = 'ordinal',
    values,
    y_unit,
  } = args;

  // Coerce numeric strings (Athena returns everything as VarChar) so
  // Vega plots them on the y-axis instead of treating them as nominal.
  const numericFields = new Set([y_field]);
  if (chart_type === 'pie') numericFields.add(y_field);
  const safeValues = (Array.isArray(values) ? values.slice(0, 500) : []).map(
    (row) => coerceNumericFields(row, numericFields),
  );

  // Resolve the y-axis unit. Agent-supplied `y_unit` wins; otherwise
  // sniff from the field name + value range. Percentages mustn't carry
  // a share-of-total label (it's a meaningless ratio of percentages),
  // and the y-axis tick format differs.
  const resolvedUnit = resolveYUnit(y_unit, y_field, safeValues);
  const isPercent = resolvedUnit === 'percent';
  const isCurrency = resolvedUnit === 'currency';

  // Pick a thousands-separated format: `,d` for integer-only series
  // (counts, members, sends), `,.2f` for anything with decimals
  // (currency, ratios). d3-format spec — what Vega-Lite expects via
  // `axis.format` / `format` on text encodings.
  const numberFormat = isPercent
    ? ',.1f'
    : isCurrency
    ? '$,.2f'
    : pickNumberFormat(safeValues, y_field);
  const formatNumber = (n: number) =>
    Number.isInteger(n)
      ? n.toLocaleString('en-US')
      : n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  // Per-datum label: percentages → `XX.X%`, currency → `$X.XX`,
  // counts → `<n> (<share>%)`. Share-of-total only makes sense for
  // counts; suppress it otherwise.
  const formatLabel = (n: number, total: number): string => {
    if (!Number.isFinite(n)) return '';
    if (isPercent) return `${n.toLocaleString('en-US', { maximumFractionDigits: 1 })}%`;
    if (isCurrency)
      return `$${n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    const pct = Math.round((n / total) * 100);
    return `${formatNumber(n)} (${pct}%)`;
  };

  const base: Record<string, unknown> = {
    $schema: 'https://vega.github.io/schema/vega-lite/v5.json',
    title,
    data: { values: safeValues },
    width,
    height,
    autosize: { type: 'fit', contains: 'padding' },
  };

  if (chart_type === 'pie') {
    // Pie slices get "<count> (<pct>%)" labels stacked outside the arc.
    // Vega-Lite computes percentages in the data layer via a window
    // transform — the agent only supplies raw counts.
    const total = safeValues.reduce((acc, row) => {
      const n = Number(row[y_field]);
      return acc + (Number.isFinite(n) ? n : 0);
    }, 0) || 1;
    base.layer = [
      {
        mark: { type: 'arc', tooltip: true, innerRadius: 40, outerRadius: 90 },
        encoding: {
          theta: { field: y_field, type: 'quantitative', stack: true },
          color: { field: x_field, type: 'nominal' },
          // Tooltip thousands-separator (pies don't have an axis to
          // inherit format from).
          tooltip: [
            { field: x_field, type: 'nominal' },
            { field: y_field, type: 'quantitative', format: numberFormat },
          ],
        },
      },
      {
        mark: { type: 'text', radius: 110, fontSize: 11, fontWeight: 600 },
        encoding: {
          theta: { field: y_field, type: 'quantitative', stack: true },
          color: { value: '#0f172a' },
          text: {
            // `transform` would be cleaner but Vega-Lite's text encoding
            // only honors the field on the top layer. Compute the label
            // string client-side and inject as a synthetic field.
            field: '__label',
            type: 'nominal',
          },
        },
      },
    ];
    // Inject the synthetic __label field on each row.
    base.data = {
      values: safeValues.map((row) => {
        const n = Number(row[y_field]);
        return {
          ...row,
          __label: formatLabel(n, total),
        };
      }),
    };
    return base;
  }

  base.mark = { type: chart_type, tooltip: true, point: chart_type === 'line' };
  const encoding: Record<string, unknown> = {
    x: { field: x_field, type: x_type },
    // axis.format is a d3-format spec; ',d' = integer w/ thousands
    // separator, ',.2f' = float w/ thousands + 2 decimals. Tooltip
    // inherits the same format from the encoding.
    y: { field: y_field, type: 'quantitative', axis: { format: numberFormat } },
  };
  if (series_field) {
    encoding.color = { field: series_field, type: 'nominal' };
  }
  base.encoding = encoding;

  // Bar / area / line: overlay a text mark with the y-value on top of
  // each datum. Skip when there's a series_field — multiple series make
  // overlapping labels unreadable; tooltip is enough there.
  if (!series_field && (chart_type === 'bar' || chart_type === 'area' || chart_type === 'line')) {
    const total = safeValues.reduce((acc, row) => {
      const n = Number(row[y_field]);
      return acc + (Number.isFinite(n) ? n : 0);
    }, 0) || 1;
    const dataWithLabels = safeValues.map((row) => {
      const n = Number(row[y_field]);
      return {
        ...row,
        __label: formatLabel(n, total),
      };
    });

    // Move the existing mark + encoding into a layered structure.
    delete base.mark;
    delete base.encoding;
    base.data = { values: dataWithLabels };
    base.layer = [
      {
        mark: { type: chart_type, tooltip: true, point: chart_type === 'line' },
        encoding,
      },
      {
        mark: {
          type: 'text',
          dy: chart_type === 'bar' ? -6 : -8,
          fontSize: 10,
          fontWeight: 600,
          color: '#0f172a',
        },
        encoding: {
          x: encoding.x,
          y: encoding.y,
          text: { field: '__label', type: 'nominal' },
        },
      },
    ];
  }

  return base;
}

/**
 * Pick a d3-format spec for the y-axis based on the data:
 *   - all integers → ',d'   (e.g. 12,345)
 *   - else         → ',.2f' (e.g. 1,234.56)
 *
 * d3-format uses ',' for thousands separator. Vega-Lite passes this
 * through to its scale formatter for axis ticks AND tooltip values.
 */
function pickNumberFormat(rows: Record<string, unknown>[], yField: string): string {
  for (const row of rows) {
    const v = row[yField];
    if (typeof v !== 'number') continue;
    if (!Number.isInteger(v)) return ',.2f';
  }
  return ',d';
}

/**
 * Pick the y-axis unit. Agent-supplied wins. Heuristic fallback: the
 * field name names a rate / share / percentage AND every numeric value
 * is in [0, 100]. If both heuristics agree the column is percent-shaped,
 * label datum values as `XX%` and skip the share-of-total label.
 */
function resolveYUnit(
  agentSupplied: 'count' | 'percent' | 'currency' | undefined,
  yField: string,
  rows: Record<string, unknown>[],
): 'count' | 'percent' | 'currency' {
  if (agentSupplied) return agentSupplied;
  const lower = yField.toLowerCase();
  const looksLikePct = /(^|_)(rate|pct|percent|percentage|share)(_|$)/i.test(lower);
  if (!looksLikePct) return 'count';
  let sawNumber = false;
  for (const row of rows) {
    const v = row[yField];
    if (typeof v !== 'number') continue;
    sawNumber = true;
    if (v < 0 || v > 100) return 'count';
  }
  return sawNumber ? 'percent' : 'count';
}

function coerceNumericFields(
  row: Record<string, unknown>,
  numericFields: Set<string>,
): Record<string, unknown> {
  let mutated = false;
  const next: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(row)) {
    if (numericFields.has(k) && typeof v === 'string' && v.trim() !== '') {
      const n = Number(v);
      if (!Number.isNaN(n)) {
        next[k] = n;
        mutated = true;
        continue;
      }
    }
    next[k] = v;
  }
  return mutated ? next : row;
}

/**
 * Falls back to a tiny rows-as-table view when Vega throws — usually
 * because `x_type='temporal'` was claimed but values aren't ISO dates,
 * or `values` shape doesn't match the declared fields.
 */
class ChartErrorBoundary extends Component<
  { args: ChartArgs; children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: true } {
    return { failed: true };
  }

  componentDidCatch(err: unknown): void {
    console.warn('ChartCard: failed to render Vega spec', err);
  }

  render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    const { args } = this.props;
    const rows = (args.values ?? []).slice(0, 8);
    return (
      <div style={{ fontSize: 12, color: '#475569' }}>
        <strong>{args.title}</strong>
        <div style={{ marginTop: 4, color: '#94a3b8' }}>
          (chart unavailable — showing sample rows)
        </div>
        <pre style={{ margin: 0, marginTop: 6, fontSize: 11, whiteSpace: 'pre-wrap' }}>
          {JSON.stringify(rows, null, 2)}
        </pre>
      </div>
    );
  }
}
