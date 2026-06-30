/**
 * External store + dispatcher for the agent-driven per-campaign analytics flow.
 *
 * Triggered by the explicit "Analyze campaign" button on the campaign
 * detail's Analytics tab. Mirrors segmentEdaController — the
 * orchestrator routes to `analytics_expert`, scopes its Athena queries
 * to the campaign_id, and emits `render_chart` calls with
 * `source_kind='campaign_analytics'`. Charts render on the campaign
 * detail's Analytics tab (filtered by source_id), not the standalone
 * Analytics tab.
 *
 * Same dispatch shape as the form controllers + segmentEdaController:
 * a runner is wired once in HITLForms (per agent change) and the
 * detail panel calls dispatch().
 */

type CampaignAnalyticsTarget = {
  campaign_id: string;
  /** Display name surfaced in the visible chat line. */
  name?: string;
  /** Regenerate variant — tells the agent to ignore any cache and run
   *  a fresh pass. The cache write at the end overwrites. */
  force_refresh?: boolean;
};

type DispatchPayload = {
  visible: string;
  forwarded: Record<string, unknown>;
};

type DispatchRunner = (payload: DispatchPayload) => Promise<void> | void;

let runner: DispatchRunner | null = null;

function buildPayload(target: CampaignAnalyticsTarget): DispatchPayload {
  const label = target.name ? `${target.name} (${target.campaign_id})` : target.campaign_id;
  const visible = target.force_refresh
    ? `Re-analyze campaign ${label}.`
    : `Analyze campaign ${label}.`;
  return {
    visible,
    forwarded: {
      campaign_analytics_request: {
        campaign_id: target.campaign_id,
        name: target.name ?? null,
        force_refresh: !!target.force_refresh,
      },
    },
  };
}

export const campaignAnalyticsController = {
  setRunner: (next: DispatchRunner | null): void => {
    runner = next;
  },

  /**
   * Fire an analytics prompt for one campaign. Returns immediately;
   * chart results land on the campaign's Analytics tab via render_chart
   * tool calls (filtered by source_kind+source_id).
   */
  dispatch: async (target: CampaignAnalyticsTarget): Promise<void> => {
    if (!target.campaign_id) return;
    if (!runner) return;
    await runner(buildPayload(target));
  },
};
