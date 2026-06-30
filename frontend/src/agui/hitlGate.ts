/**
 * Tracks how many HITL forms are currently waiting on the user.
 *
 * CopilotKit's `useHumanInTheLoop` renders the form mid-stream and pauses
 * the agent until `respond()` resolves. While that's happening, the chat
 * input is still active — the user can type and Send, and that message
 * gets queued behind the still-pending HITL response, which deadlocks
 * the agent until the form is dealt with.
 *
 * Each HITL render component bumps the counter on mount of the
 * `inProgress`/`executing` state and decrements on `complete`. The chat
 * input subscribes via `useHitlPending()` and disables its textarea +
 * send button when the count is non-zero.
 */

import { useEffect, useState } from 'react';
import { useSyncExternalStore } from 'react';
import { useAgent } from '@copilotkit/react-core/v2';

let pending = 0;
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((l) => l());
}

export const hitlGate = {
  getSnapshot: (): number => pending,

  subscribe: (l: () => void): (() => void) => {
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  },

  acquire: (): void => {
    pending += 1;
    emit();
  },

  release: (): void => {
    pending = Math.max(0, pending - 1);
    emit();
  },
};

export function useHitlPending(): boolean {
  const count = useSyncExternalStore(hitlGate.subscribe, hitlGate.getSnapshot);
  return count > 0;
}

/** Hook each HITL render uses to register its pending state. */
export function useHitlPendingMark(active: boolean): void {
  useEffect(() => {
    if (!active) return;
    hitlGate.acquire();
    return () => hitlGate.release();
  }, [active]);
}

/**
 * "Is the agent currently running?" hook.
 *
 * Subscribes to the run-lifecycle callbacks on the AG-UI agent so the
 * chat input can disable itself while a turn is mid-flight. Without
 * this gate, fast typists send a follow-up before the previous turn
 * finishes; the AG-UI client queues the message and the agent's
 * thinking ends up replying to the wrong prompt (or, with mid-turn
 * frontend tools, deadlocks waiting for a tool_result).
 *
 * Lives next to useHitlPending because they're the sibling concept —
 * both gate the input because something else is talking. The textarea
 * combines them with `||` in App.tsx.
 */
export function useAgentRunning(): boolean {
  const { agent } = useAgent({ agentId: 'default' });
  const [running, setRunning] = useState<boolean>(false);

  useEffect(() => {
    if (!agent) return;
    // Sync once on mount in case a run was already in flight when the
    // hook attached (StrictMode double-mount, fast remount, etc.).
    setRunning(Boolean((agent as { isRunning?: boolean }).isRunning));
    const sub = agent.subscribe({
      onRunInitialized: () => setRunning(true),
      onRunFinalized: () => setRunning(false),
      onRunFailed: () => setRunning(false),
    });
    return () => sub.unsubscribe();
  }, [agent]);

  return running;
}
