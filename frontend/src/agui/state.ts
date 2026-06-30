/**
 * Single firewall over CopilotKit v2's state hooks.
 *
 * Mirrors the backend Pydantic schema in
 * agentcore-source/src/agents/state.py. v2 splits the contract:
 *
 *   - reading agent state    → useAgent().agent.state (one-way mirror,
 *                              populated by STATE_SNAPSHOT / STATE_DELTA
 *                              events from the agent)
 *   - pushing client context → useAgentContext({description, value})
 *                              (replaces v1's useCopilotReadable)
 *
 * Every other module in the app imports `useAppState` / `useDashboardContext`
 * from here — never `@copilotkit/react-core/v2` directly. That way a future
 * framework rename only touches this file.
 *
 * See docs/v2/02.5-ag-ui-components.md for the pinned hook surface.
 */

import { useAgent, useAgentContext } from '@copilotkit/react-core/v2';

// NOTE: shapes here mirror agentcore-source/src/agents/state.py — keep
// the two in sync manually when editing.

export type ResourceType = 'campaign' | 'segment' | 'template' | 'customer';

/**
 * One-shot navigation command emitted by a backend specialist tool.
 * The orchestrator never reads it; the FE consumes by `nonce`
 * (last-seen tracked in a ref) so a snapshot replay after reconnect
 * doesn't re-fire navigation.
 */
export type NavCommand = {
  type: ResourceType;
  id?: string;
  action: 'focus' | 'list' | 'deleted';
  refresh: boolean;
  nonce: string;
  /** Optional per-detail-view tab to land on (e.g. "analytics" on the
   *  campaign detail). Lists without tabs ignore it. */
  tab?: string;
};

export type CampaignDraft = {
  name?: string;
  description?: string;
  segment_id?: string;
  template_id?: string;
  from_email?: string;
  scheduled_at?: string;
  status: 'drafting' | 'ready' | 'scheduled' | 'launched' | 'cancelled';
};

export type BrandProfile = {
  // Reserved for step 3 — brand guidelines.
  tone?: string[];
};

export type AnalyticsContext = {
  // Reserved for step 7 — analytics charts.
};

/**
 * Snapshot of an agent-driven customer search. Mirrors
 * `CustomerResults` in backend state.py. Written by find_customers /
 * create_segment tool yields; read by CustomerList to flip from default
 * browse to "agent results" mode. `customers` is intentionally untyped
 * — the agent writes whatever the underlying find_customers skill
 * returns. Consumers cast at the read site.
 */
export type CustomerResults = {
  customers: Record<string, unknown>[];
  filters: Record<string, unknown>;
  count?: number | null;
  query_label?: string | null;
};

export type SharedState = {
  nav_command?: NavCommand | null;
  campaign_draft?: CampaignDraft | null;
  brand_profile?: BrandProfile | null;
  analytics_context?: AnalyticsContext | null;
  customer_results?: CustomerResults | null;
  last_error?: string | null;
};

const DEFAULT_AGENT_ID = 'default';

/**
 * Read-only mirror of agent state. Re-renders are throttled at the provider
 * (defaultThrottleMs={100}) — pass `throttleMs` to override per-consumer.
 */
export function useAppState(opts?: { throttleMs?: number }): {
  state: SharedState;
  isRunning: boolean;
} {
  const { agent } = useAgent({ agentId: DEFAULT_AGENT_ID, throttleMs: opts?.throttleMs });
  const state = (agent?.state ?? {}) as SharedState;
  return {
    state,
    isRunning: agent?.isRunning === true,
  };
}

/**
 * Push a JSON-serializable hint to the agent (visible to
 * `state_context_builder` as `input_data.context`). Use sparingly — context
 * is included on every turn, so prefer narrow values like the active tab,
 * visible filters, or the row the user just selected.
 *
 * Hooks must be called unconditionally, so callers pass `{enabled: false}`
 * to no-op a registration without breaking the rules of hooks.
 */
export function useDashboardContext(
  description: string,
  value: unknown,
  opts?: { enabled?: boolean },
): void {
  const enabled = opts?.enabled !== false;
  useAgentContext({
    description,
    value: enabled ? serialize(value) : '',
  });
}

function serialize(value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}
