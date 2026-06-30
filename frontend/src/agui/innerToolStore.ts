/**
 * Store of inner specialist-tool calls, keyed by parent tool_use_id.
 *
 * The orchestrator routes user intents to specialist tools (the
 * `*_expert` family). Each specialist runs an inner agent that itself
 * makes tool calls. By default those inner calls don't surface in the
 * chat — the FE only sees the orchestrator-level expert pill.
 *
 * Backend wiring: `specialist_stream.stream_specialist` yields
 * `{"inner_tool": {...}}` slices as the inner agent calls each tool;
 * the vendored ag_ui_strands bridge re-emits those as AG-UI
 * `CustomEvent { name: "InnerToolCall" }` events. This store collects
 * them and lets `ToolCallStatusCard` render a nested timeline under
 * the parent expert pill.
 *
 * Keying by parent tool_use_id is intentional — that's the only stable
 * id the FE has from the orchestrator's perspective. We do NOT key on
 * the inner tool's own id because conversation transcripts can include
 * many calls to the same expert across turns; we want a fresh timeline
 * per outer call.
 *
 * Verbose mode (localStorage `agui.verboseTools=1`) flips the per-pill
 * UI to render timestamps + per-tool elapsed times + full args. The
 * store records timestamps + elapsed unconditionally so the toggle is
 * pure presentational.
 */

import { useSyncExternalStore } from 'react';

export type InnerToolCall = {
  expert: string;
  tool_use_id: string;
  name: string;
  input: Record<string, unknown>;
  // Timestamps in ms since epoch. `endedAt` is set when the next inner
  // tool fires (best approximation we have — Strands doesn't emit a
  // standalone end event for inner tools) OR when the parent expert pill
  // transitions to Complete.
  startedAt: number;
  endedAt?: number;
};

type Snapshot = {
  // parent tool_use_id (the orchestrator-level expert call) → ordered list.
  byParent: Record<string, InnerToolCall[]>;
};

let state: Snapshot = { byParent: {} };
const listeners = new Set<() => void>();

function emit() {
  for (const l of listeners) l();
}

export const innerToolStore = {
  subscribe(l: () => void) {
    listeners.add(l);
    return () => listeners.delete(l);
  },
  getSnapshot(): Snapshot {
    return state;
  },

  /** Record a new inner tool call. Closes the previous one for the same parent. */
  recordCall(parentId: string, call: Omit<InnerToolCall, 'startedAt' | 'endedAt'>) {
    const now = Date.now();
    const existing = state.byParent[parentId] ?? [];
    // Stamp endedAt on the previous in-flight call (if any) so per-tool
    // elapsed has a value to display in verbose mode.
    const closed = existing.map((c, i) =>
      i === existing.length - 1 && c.endedAt === undefined ? { ...c, endedAt: now } : c,
    );
    // Dedup by tool_use_id (defense-in-depth — backend already dedups).
    if (closed.some((c) => c.tool_use_id === call.tool_use_id)) return;
    state = {
      byParent: {
        ...state.byParent,
        [parentId]: [...closed, { ...call, startedAt: now }],
      },
    };
    emit();
  },

  /** Stamp endedAt on any open inner call for this parent. */
  closeParent(parentId: string) {
    const existing = state.byParent[parentId];
    if (!existing || existing.length === 0) return;
    const last = existing[existing.length - 1];
    if (last.endedAt !== undefined) return;
    const now = Date.now();
    state = {
      byParent: {
        ...state.byParent,
        [parentId]: existing.map((c, i) =>
          i === existing.length - 1 ? { ...c, endedAt: now } : c,
        ),
      },
    };
    emit();
  },

  /**
   * Many parents do NOT have a stable id (the orchestrator may not have
   * surfaced one yet when the inner call fires). When backend gives us
   * an inner call for an unknown parent, we tag it with a synthetic
   * "current" key — the consumer falls back to that for the most-recent
   * orchestrator pill that hasn't yet collected its first inner call.
   */
  CURRENT_PARENT_KEY: '__current__' as const,
};

export function useInnerTools(parentId: string | undefined): InnerToolCall[] {
  const snap = useSyncExternalStore(
    innerToolStore.subscribe,
    innerToolStore.getSnapshot,
    innerToolStore.getSnapshot,
  );
  if (!parentId) return [];
  return snap.byParent[parentId] ?? snap.byParent[innerToolStore.CURRENT_PARENT_KEY] ?? [];
}

/** Verbose mode: read once per render. Setter lives on `window.__verboseTools`. */
export function useVerboseTools(): boolean {
  // useSyncExternalStore so it can re-render when the toggle flips.
  return useSyncExternalStore(
    verboseSubscribe,
    () => (typeof window !== 'undefined' && localStorage.getItem('agui.verboseTools') === '1'),
    () => false,
  );
}

function verboseSubscribe(l: () => void) {
  const handler = (e: StorageEvent) => {
    if (e.key === 'agui.verboseTools') l();
  };
  window.addEventListener('storage', handler);
  // Custom event for same-tab toggling — `localStorage` events don't
  // fire in the tab that wrote them.
  const customHandler = () => l();
  window.addEventListener('agui:verbose-toggle', customHandler);
  return () => {
    window.removeEventListener('storage', handler);
    window.removeEventListener('agui:verbose-toggle', customHandler);
  };
}

export function setVerboseTools(on: boolean) {
  if (on) localStorage.setItem('agui.verboseTools', '1');
  else localStorage.removeItem('agui.verboseTools');
  window.dispatchEvent(new Event('agui:verbose-toggle'));
}
