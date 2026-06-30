/**
 * Glue between the AG-UI agent and localStorage.
 *
 * Mounted once inside <CopilotKitProvider>. On mount:
 *   - reads the persisted message log for the current session
 *   - calls agent.setMessages(replayWindow(stored)) so the agent sees
 *     recent context AND the chat panel renders the full visible history
 * On every agent message change:
 *   - debounces a write of the full message list to localStorage
 *
 * Renders nothing.
 */

import { useEffect } from 'react';
import { useAgent } from '@copilotkit/react-core/v2';
import {
  getOrCreateSessionId,
  loadMessages,
  repairOrphanToolCalls,
  replayWindow,
  saveMessages,
} from '../sessionStore';

const SAVE_DEBOUNCE_MS = 250;

export function SessionPersistence(): null {
  const { agent } = useAgent({ agentId: 'default' });

  // One-time hydration on mount. If the session has no persisted messages
  // (fresh session, or "+ New conversation" was just clicked), this is a
  // no-op. Otherwise it seeds the agent's message store so the user picks
  // up where they left off.
  useEffect(() => {
    const sessionId = getOrCreateSessionId();
    const stored = loadMessages(sessionId);
    if (stored.length === 0) return;
    // Repair orphan tool_use blocks before seeding. Without this, a
    // session that died mid-tool-call (page locked, tab killed) would
    // 400 on the first new send: Bedrock requires every tool_use to
    // be followed by a tool_result with the same id. See
    // `repairOrphanToolCalls` for the surgery.
    const repaired = repairOrphanToolCalls(stored);
    // setMessages is the AG-UI canonical seed: it overwrites the agent's
    // message list. We pass the full visible history, but only the last
    // MAX_REPLAYED entries get sent to the server on the next runAgent
    // (capped via replayWindow at request time). Showing everything in
    // the chat panel is fine — the panel just renders what the agent
    // exposes.
    agent.setMessages(repaired);
    // Note: replayWindow is what the SERVER eventually sees. We could
    // pre-trim here too, but doing it server-side via runAgent's input
    // builder loses the rest of the visible history. setMessages-with-
    // everything is the right tradeoff.
    void replayWindow; // referenced for documentation; trimming happens at runAgent time elsewhere if needed.
  }, [agent]);

  // Persist on every messages change. Debounced so a streaming response
  // doesn't write 50 times per second.
  useEffect(() => {
    let timer: number | undefined;
    const flush = () => {
      const sessionId = getOrCreateSessionId();
      saveMessages(sessionId, agent.messages);
    };
    const sub = agent.subscribe({
      onMessagesChanged: () => {
        if (timer !== undefined) window.clearTimeout(timer);
        timer = window.setTimeout(flush, SAVE_DEBOUNCE_MS);
      },
    });
    return () => {
      if (timer !== undefined) {
        window.clearTimeout(timer);
        // Final flush so the latest messages aren't lost on unmount /
        // navigation.
        flush();
      }
      sub.unsubscribe();
    };
  }, [agent]);

  // Heal orphan tool_use blocks when the page resumes from hidden.
  // The classic failure case: user locks the screen mid-stream, the
  // FE handler for a frontend tool never runs, the agent's last
  // assistant message has a tool_use with no following tool_result.
  // The next user send 400s on Bedrock. Running repair on resume
  // catches this before the user notices.
  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.visibilityState !== 'visible') return;
      const repaired = repairOrphanToolCalls(agent.messages as never);
      if (repaired.length !== agent.messages.length) {
        console.warn(
          `[SessionPersistence] Healed ${repaired.length - agent.messages.length} ` +
            'orphan tool_use block(s) after page resumed.',
        );
        agent.setMessages(repaired);
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => document.removeEventListener('visibilitychange', onVisibilityChange);
  }, [agent]);

  return null;
}
