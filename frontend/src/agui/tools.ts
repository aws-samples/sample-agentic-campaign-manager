/**
 * Frontend tools the orchestrator can call to drive the dashboard.
 *
 * Frontend tools have NO server-side authorization — the agent decides
 * to call them, the runtime forwards a TOOL_CALL event, and the
 * `handler` runs locally. Keep them read-only / navigation-only. Any
 * write-side operation belongs in a backend Strands tool.
 *
 * `useFrontendTools()` is a single hook that registers every tool.
 * Mount it once inside the CopilotKit tree.
 *
 * NOTE: `open_resource`, `set_filter`, and `refresh_resource` were
 * removed in favor of the `nav_command` shared-state slot — every
 * specialist tool yields nav_command{type, id?, action, refresh,
 * nonce} mid-stream and the NavigationConsumer drives the dashboard.
 * Refresh is a flag on nav_command (set true by the helper for
 * created/updated/deleted actions). Adding nav tools back invites
 * the orchestrator to call them in parallel with the specialist
 * (it routinely did, producing 404s when names were passed where
 * ids belonged) and reintroduces the snap-back race. If you need a
 * "switch to tab X without a specialist call" intent, route through
 * the matching specialist's list tool instead.
 */

import { useFrontendTool } from '@copilotkit/react-core/v2';

import { chartStore } from './chartStore';
import { dashboardController } from './dashboardController';
import { renderChartSchema, type ChartArgs } from './components/chartTypes';

/** Wrap a frontend-tool handler in a soft timeout. If the inner work
 *  doesn't resolve within `ms`, return an error result so Bedrock
 *  still gets a tool_result paired with the tool_use — otherwise the
 *  next user send 400s with `tool_use ids ... without tool_result`.
 *
 *  Plain handler errors (uncaught throws) are also caught here and
 *  converted to error results for the same reason. The agent sees the
 *  failure and can react; the conversation stays valid. */
function withSafeHandler<TArgs, TResult>(
  toolName: string,
  ms: number,
  handler: (args: TArgs) => Promise<TResult>,
): (args: TArgs) => Promise<TResult | { error: string; tool_name: string; reason?: string }> {
  return async (args) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([
        handler(args),
        new Promise<{ error: string; tool_name: string; reason: string }>((resolve) => {
          timer = setTimeout(() => {
            resolve({
              error: 'frontend_tool_timed_out',
              tool_name: toolName,
              reason: `Handler did not resolve within ${ms}ms.`,
            });
          }, ms);
        }),
      ]);
    } catch (err) {
      return {
        error: 'frontend_tool_threw',
        tool_name: toolName,
        reason: err instanceof Error ? err.message : String(err),
      };
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  };
}

export function useFrontendTools(): void {
  useFrontendTool({
    name: 'render_chart',
    description:
      "Add a chart to the user's Analytics tab. Call after " +
      "analytics_expert returns rows. Pick chart_type per the " +
      "ANALYTICS CHART FLOW in the system prompt: line/area for " +
      "trends, bar for categorical comparisons, pie for composition " +
      "(≤8 slices). Multiple render_chart calls per turn are " +
      "encouraged when the question has both temporal and " +
      "compositional interpretations. Charts render on the dashboard's " +
      "Analytics page, not in chat — chat shows a confirmation pill " +
      "and the user navigates to Analytics to view them. The frontend " +
      "owns layout — you only declare what each chart is.",
    parameters: renderChartSchema,
    // 30s timeout is a generous ceiling — render_chart itself is
    // synchronous, but the wrapper guards future async handlers + any
    // unexpected throw. See withSafeHandler for why this matters.
    handler: withSafeHandler('render_chart', 30_000, async (args) => {
      // Push the spec into the chart store. Subscribers (AnalyticsList
      // for untagged charts, SegmentDetail for segment_eda charts,
      // CampaignAnalyticsPanel for campaign_analytics charts)
      // re-render their grids.
      //
      // Drive navigation by source_kind:
      // - untagged → standalone Analytics tab
      // - 'campaign_analytics' → focus the campaign + land on its
      //   Analytics tab. Covers chat-driven "analyze campaign X"
      //   from any tab, even when the campaign isn't open yet.
      // - 'segment_eda' → focus the segment + land on its Analytics
      //   tab. Same shape as campaign — covers chat-driven "show me
      //   analytics for segment X" from any tab.
      const chartArgs = args as ChartArgs;
      const entry = chartStore.add(chartArgs);
      if (chartArgs.source_kind === 'campaign_analytics' && chartArgs.source_id) {
        dashboardController.focusResource('campaign', chartArgs.source_id, 'analytics');
      } else if (chartArgs.source_kind === 'segment_eda' && chartArgs.source_id) {
        dashboardController.focusResource('segment', chartArgs.source_id, 'analytics');
      } else if (
        !chartArgs.source_kind &&
        dashboardController.getSnapshot().tab !== 'analytics'
      ) {
        dashboardController.setTab('analytics');
      }
      return { ok: true, chart_id: entry.id };
    }),
  });
}
