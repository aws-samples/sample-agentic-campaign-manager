/**
 * External store + dispatcher for the agent-driven segment EDA flow.
 *
 * Triggered by the explicit "Analyze segment" button in SegmentDetail.
 * Fires a "profile this segment" message at the agent; the orchestrator
 * routes to `analytics_expert` (per the SEGMENT EDA vs. SEGMENT LIFECYCLE
 * rule) which issues Athena queries against the segment's filter SQL and
 * emits `render_chart` calls onto the Analytics tab.
 *
 * Why a controller (not a direct call from SegmentList): the live
 * `agent` + `copilotkit` handles only exist inside the React tree
 * (the `useAgent` hook). HITLForms wires a runner once per
 * agent-change — same pattern as the campaign + customer form
 * controllers — and SegmentDetail just calls `dispatch()`.
 *
 * No per-id dedup: the trigger is now an explicit button click.
 * A repeat click is unambiguous user intent ("re-run the analysis"),
 * not a focus-effect re-fire to swallow. The button is disabled while
 * the agent is mid-run, which is the actual concurrency guard.
 */

type EdaTarget = {
  segment_id: string;
  /** Display name surfaced in the visible chat line. Optional —
   *  segment_id is the substantive identifier the agent works against. */
  name?: string;
  /** Filter SQL the segment was defined with. Optional but strongly
   *  recommended — without it, the agent has to fetch the segment
   *  first via customer_segmentation_expert before it can profile. */
  sql_query?: string;
  /** Snapshot of segment.member_count, surfaced in the agent's prompt
   *  context so it can size breakdowns appropriately. */
  member_count?: number;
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

function buildPayload(target: EdaTarget): DispatchPayload {
  const label = target.name ? `${target.name} (${target.segment_id})` : target.segment_id;
  // Visible chat line stays short — the user clicked Analyze, they
  // don't need to read a paragraph back. The forwarded payload
  // carries the structured context the orchestrator scopes against.
  const visible = target.force_refresh
    ? `Re-analyze segment ${label}.`
    : `Analyze segment ${label}.`;
  return {
    visible,
    forwarded: {
      segment_eda_request: {
        segment_id: target.segment_id,
        name: target.name ?? null,
        sql_query: target.sql_query ?? null,
        force_refresh: !!target.force_refresh,
        member_count: target.member_count ?? null,
      },
    },
  };
}

export const segmentEdaController = {
  setRunner: (next: DispatchRunner | null): void => {
    runner = next;
  },

  /**
   * Fire an EDA prompt for a segment. Returns immediately; chart
   * results land on the Analytics tab via render_chart tool calls.
   * No-ops if a runner isn't wired yet (e.g. dispatched before
   * HITLForms mounted).
   */
  dispatch: async (target: EdaTarget): Promise<void> => {
    if (!target.segment_id) return;
    if (!runner) {
      // The controller was hit before HITLForms wired the runner.
      // Drop quietly — the user can click the button again once the
      // chat panel finishes mounting. Not worth a queue.
      return;
    }
    await runner(buildPayload(target));
  },
};
