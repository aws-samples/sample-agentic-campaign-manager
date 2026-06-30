/**
 * Subscribes to the agent's stream and routes `InnerToolCall` custom
 * events into the inner-tool store, attributed to whichever
 * orchestrator-level expert tool is currently in-flight.
 *
 * Why this association works without a stable id from the backend:
 * orchestrator-level tool calls are serialized — the orchestrator never
 * has two `*_expert` tool calls in flight at the same time, because
 * the LLM can't issue another tool call until it sees the previous
 * tool's result. We track the most-recent in-flight expert tool_use_id
 * by inspecting `messages` and bind incoming inner-tool events to it.
 *
 * If the in-flight expert id can't be identified yet (race window
 * between tool start and the first inner call), the event is parked
 * under the store's CURRENT_PARENT_KEY and the timeline component
 * falls back to that.
 */

import { useEffect } from 'react';
import { useAgent } from '@copilotkit/react-core/v2';
import { innerToolStore } from '../innerToolStore';

const EXPERT_NAMES = new Set([
  'campaign_management_expert',
  'customer_segmentation_expert',
  'email_template_expert',
  'campaign_scheduling_expert',
  'analytics_expert',
]);

type CustomEventValue = {
  expert?: string;
  tool_use_id?: string;
  name?: string;
  input?: Record<string, unknown>;
};

export function InnerToolConsumer(): null {
  const { agent } = useAgent({ agentId: 'default' });

  useEffect(() => {
    if (!agent) return;

    // Track the latest in-flight expert tool_use_id by scanning agent
    // messages. messagesChanged fires often during streaming; we
    // recompute on each event but only on the assistant tool_calls
    // shape so it stays cheap.
    let currentExpertId: string | undefined;

    const refreshCurrentExpert = () => {
      // Walk messages tail-first; the most recent assistant message
      // with a tool_call to an expert (and no tool_result yet) is "in
      // flight". Once a tool_result arrives the orchestrator may chain
      // another expert call, so we keep walking until we find an
      // unmatched expert tool_use.
      const messages = agent.messages ?? [];
      const completedIds = new Set<string>();
      for (const m of messages as unknown as Array<{ role?: string; toolCallId?: string }>) {
        if (m && m.role === 'tool' && m.toolCallId) completedIds.add(m.toolCallId);
      }
      let latest: string | undefined;
      for (let i = messages.length - 1; i >= 0; i--) {
        const m = messages[i] as unknown as {
          role?: string;
          toolCalls?: Array<{ id?: string; function?: { name?: string } }>;
        };
        if (m?.role !== 'assistant' || !m.toolCalls) continue;
        for (const tc of m.toolCalls) {
          const fname = tc?.function?.name;
          const id = tc?.id;
          if (!fname || !id || !EXPERT_NAMES.has(fname)) continue;
          if (completedIds.has(id)) continue;
          latest = id;
          break;
        }
        if (latest) break;
      }
      currentExpertId = latest;
    };

    const sub = agent.subscribe({
      onMessagesChanged: () => {
        refreshCurrentExpert();
      },
      // The actual signal for an inner tool call. The vendored bridge
      // emits CustomEvent { name: "InnerToolCall", value: { ... } }.
      onCustomEvent: ({ event }: { event: { name?: string; value?: unknown } }) => {
        if (event?.name !== 'InnerToolCall') return;
        const v = (event.value ?? {}) as CustomEventValue;
        if (!v.tool_use_id || !v.name) return;
        // Re-check parent — onMessagesChanged might lag a tick.
        if (!currentExpertId) refreshCurrentExpert();
        const parent = currentExpertId ?? innerToolStore.CURRENT_PARENT_KEY;
        innerToolStore.recordCall(parent, {
          expert: v.expert ?? 'unknown',
          tool_use_id: v.tool_use_id,
          name: v.name,
          input: v.input ?? {},
        });
      },
      // When the parent expert tool finishes, stamp endedAt on its
      // last inner call so verbose mode has elapsed values.
      onRunFinalized: () => {
        if (currentExpertId) innerToolStore.closeParent(currentExpertId);
        innerToolStore.closeParent(innerToolStore.CURRENT_PARENT_KEY);
      },
    });

    return () => {
      sub.unsubscribe();
    };
  }, [agent]);

  return null;
}
