/**
 * Session + chat-history persistence in localStorage.
 *
 * Two keys are persisted per browser:
 *   - `ses.session-id`             — opaque AgentCore runtimeSessionId
 *   - `ses.messages.<sessionId>`   — last-N AG-UI messages for that session
 *
 * Capped at 50 messages per session (≈ 5MB localStorage budget across the
 * whole app); older entries are trimmed at write time. The agent only
 * REPLAYS the last 20 on rehydrate to keep token cost bounded — the rest
 * stay visible in the chat UI but aren't sent on the next turn.
 *
 * `clearSession()` removes both keys and returns a fresh session id.
 */

import type { Message } from '@ag-ui/client';

const SESSION_KEY = 'ses.session-id';
const MESSAGES_KEY_PREFIX = 'ses.messages.';
const MAX_PERSISTED = 50;
export const MAX_REPLAYED = 20;

function newSessionId(): string {
  // AgentCore requires runtimeSessionId >= 33 chars. Two stripped UUIDs.
  return (crypto.randomUUID() + crypto.randomUUID()).replace(/-/g, '');
}

export function getOrCreateSessionId(): string {
  try {
    const cached = localStorage.getItem(SESSION_KEY);
    if (cached) return cached;
    const id = newSessionId();
    localStorage.setItem(SESSION_KEY, id);
    return id;
  } catch {
    // Some privacy modes block localStorage; degrade to in-memory only.
    // The id will be regenerated on every page load — no continuity, but
    // the app still functions.
    return newSessionId();
  }
}

function messagesKey(sessionId: string): string {
  return `${MESSAGES_KEY_PREFIX}${sessionId}`;
}

export function loadMessages(sessionId: string): Message[] {
  try {
    const raw = localStorage.getItem(messagesKey(sessionId));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    // Defensive: drop entries that don't look like AG-UI messages.
    return parsed.filter(
      (m): m is Message =>
        m && typeof m === 'object' && typeof m.id === 'string' && typeof m.role === 'string',
    );
  } catch {
    return [];
  }
}

export function saveMessages(sessionId: string, messages: ReadonlyArray<Readonly<Message>>): void {
  try {
    // Trim from the front (oldest) when over cap.
    const trimmed =
      messages.length > MAX_PERSISTED ? messages.slice(messages.length - MAX_PERSISTED) : messages;
    localStorage.setItem(messagesKey(sessionId), JSON.stringify(trimmed));
  } catch (err) {
    // QuotaExceeded or storage disabled — log once and stop fighting it.
    console.warn('[sessionStore] failed to persist messages:', err);
  }
}

/**
 * Wipe the current session + its persisted messages. Returns the fresh
 * session id callers should rotate to. The caller is responsible for
 * propagating the new id to the agent (typically via a page reload).
 */
export function clearSession(): string {
  try {
    const oldId = localStorage.getItem(SESSION_KEY);
    if (oldId) {
      localStorage.removeItem(messagesKey(oldId));
    }
    localStorage.removeItem(SESSION_KEY);
  } catch {
    // ignored
  }
  return getOrCreateSessionId();
}

/**
 * Slice the persisted history down to the last N messages safe to replay
 * on agent input. Tool-result messages must always travel with the
 * tool-call message that produced them, so we walk the cap backwards
 * and extend the window if it would split a tool-call/tool-result pair.
 */
export function replayWindow(messages: Message[], cap = MAX_REPLAYED): Message[] {
  if (messages.length <= cap) return messages;
  let start = messages.length - cap;
  // If the entry at `start` is a tool result without a preceding tool call
  // in the window, walk backward until we include the tool call too.
  while (start > 0 && messages[start]?.role === 'tool') {
    start--;
  }
  return messages.slice(start);
}

/**
 * Inject a synthetic tool_result for any assistant tool_call that has no
 * matching `role:'tool'` follow-up.
 *
 * Why this exists. Bedrock + Anthropic require every tool_use to be
 * followed by a tool_result with the same id. If the FE handler never
 * runs (page locked, refresh during stream, browser tab killed), the
 * conversation persists with an orphan tool_use, and the next turn
 * fails with `ValidationException: tool_use ids were found without
 * tool_result blocks`. The whole session becomes unrecoverable from
 * the user's POV — every send 400s.
 *
 * Repair strategy: walk forward through messages; on every assistant
 * tool_call id, scan ahead until the next user/system/assistant
 * boundary for a matching tool result. If none is found, splice in a
 * synthetic `{role:'tool', toolCallId, content:<error JSON>}` right
 * after the assistant message. The agent sees an error result and can
 * surface it; the model contract holds; the session keeps going.
 *
 * Idempotent — running it twice is a no-op.
 */
export function repairOrphanToolCalls(messages: Message[]): Message[] {
  // Collect every toolCallId already paired with a tool-role message.
  const fulfilled = new Set<string>();
  for (const m of messages) {
    if (m.role === 'tool' && typeof (m as { toolCallId?: string }).toolCallId === 'string') {
      fulfilled.add((m as { toolCallId: string }).toolCallId);
    }
  }

  // Walk forward; for each assistant message with toolCalls, find any
  // missing fulfilment and splice in a synthetic result.
  const out: Message[] = [];
  for (const m of messages) {
    out.push(m);
    if (m.role !== 'assistant') continue;
    const tc = (m as { toolCalls?: Array<{ id: string; function?: { name?: string } }> }).toolCalls;
    if (!Array.isArray(tc) || tc.length === 0) continue;
    for (const call of tc) {
      if (!call?.id || fulfilled.has(call.id)) continue;
      const synthetic: Message = {
        id: `repair-${call.id}`,
        role: 'tool',
        toolCallId: call.id,
        content: JSON.stringify({
          error: 'frontend_tool_did_not_complete',
          message:
            "The frontend tool handler never reported a result " +
            "(likely because the browser tab was suspended or " +
            "navigated away during the previous run). Continuing " +
            "with this synthetic result so the conversation stays " +
            "valid.",
          tool_name: call.function?.name,
        }),
      } as unknown as Message;
      out.push(synthetic);
      fulfilled.add(call.id);
    }
  }
  return out;
}
