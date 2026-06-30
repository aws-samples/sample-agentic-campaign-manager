/**
 * Shared types + Zod schema for the `render_chart` frontend tool.
 *
 * Lives in its own file so tools.ts (frontend-tool registration) and
 * App.tsx (named tool-call renderer) can both import without dragging
 * react-vega into eager-eval scope on app boot.
 */

import { z } from 'zod';

export const CHART_TYPES = ['line', 'bar', 'area', 'pie'] as const;
export const X_TYPES = ['temporal', 'ordinal', 'quantitative'] as const;
export const CHART_SOURCE_KINDS = ['segment_eda', 'campaign_analytics'] as const;
export const Y_UNITS = ['count', 'percent', 'currency'] as const;

export const renderChartSchema = z.object({
  chart_type: z.enum(CHART_TYPES).describe(
    "Visual shape. line=time series; bar=categorical comparison; area=cumulative over time; pie=composition (≤8 slices).",
  ),
  title: z.string().describe('Short title shown above the chart.'),
  x_field: z
    .string()
    .describe(
      "Name of the x-axis field in `values`. For pie this is the category field.",
    ),
  y_field: z
    .string()
    .describe(
      "Name of the y-axis (numeric) field in `values`. For pie this is the magnitude field.",
    ),
  values: z
    .array(z.record(z.string(), z.unknown()))
    .describe(
      "Row-oriented data. Each row is an object whose keys must include x_field and y_field (plus series_field if set). Capped server-side and client-side at 500 rows.",
    ),
  series_field: z
    .string()
    .optional()
    .describe(
      "Optional grouping field for line/bar/area — produces one line/bar group per distinct value.",
    ),
  x_type: z
    .enum(X_TYPES)
    .optional()
    .default('ordinal')
    .describe(
      "Vega-Lite x-axis type. Use 'temporal' when x_field is an ISO date/timestamp; 'ordinal' for categories; 'quantitative' for numeric x.",
    ),
  source_kind: z
    .enum(CHART_SOURCE_KINDS)
    .optional()
    .describe(
      "Provenance tag — controls where the chart is rendered. Set to 'segment_eda' for a segment's EDA pass (renders in the segment detail panel) or 'campaign_analytics' for a single-campaign analytics pass (renders on the campaign detail's Analytics tab). Omit for cross-campaign / dashboard charts — those land on the standalone Analytics tab.",
    ),
  source_id: z
    .string()
    .optional()
    .describe(
      "Provenance id paired with `source_kind`. For 'segment_eda' pass the segment_id; for 'campaign_analytics' pass the campaign_id. Required when source_kind is set.",
    ),
  y_unit: z
    .enum(Y_UNITS)
    .optional()
    .describe(
      "Unit of the y_field values. 'count' (default) = absolute counts (formatted with thousands separators; bar/line/area datum labels show share-of-total). 'percent' = values are already percentages 0-100 (rendered with %, NO share-of-total). 'currency' = USD (rendered $X.XX, no share-of-total). Set 'percent' for open_rate / click_rate / bounce_rate / delivery_rate / share / pct_* fields — otherwise the share-of-total label is meaningless.",
    ),
});

export type ChartArgs = z.infer<typeof renderChartSchema>;
