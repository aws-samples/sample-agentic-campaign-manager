/**
 * Chart store — append-only list of agent-emitted analytics widgets.
 *
 * The `render_chart` frontend-tool handler pushes a chart spec here
 * and flips the dashboard to the Analytics tab; AnalyticsList reads
 * the list and renders a grid. Decoupling the agent's emit path from
 * the React tree lets the chart survive if the user navigates
 * elsewhere mid-stream and comes back.
 *
 * Same store shape as dashboardController — plain module state +
 * useSyncExternalStore, no React context, no zustand dep.
 */

import { useSyncExternalStore } from 'react';

import type { ChartArgs } from './components/chartTypes';

export type ChartEntry = {
  id: string;
  args: ChartArgs;
  /** Monotonic ordering — newer charts sort first. */
  seq: number;
};

/** Match an entry's provenance tag.
 *  - undefined source_id → "dashboard" / Analytics-tab charts (untagged)
 *  - "segment:<id>" → segment EDA charts for a specific segment */
function entryMatchesSource(
  entry: ChartEntry,
  sourceKind: string | undefined,
  sourceId: string | undefined,
): boolean {
  return entry.args.source_kind === sourceKind && entry.args.source_id === sourceId;
}

let nextSeq = 1;
let charts: ChartEntry[] = [];
const listeners = new Set<() => void>();

function emit(): void {
  listeners.forEach((l) => l());
}

export const chartStore = {
  getSnapshot: (): ChartEntry[] => charts,

  subscribe: (l: () => void): (() => void) => {
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  },

  add: (args: ChartArgs): ChartEntry => {
    // Deterministic id without Date.now()/Math.random() so the
    // resulting React key is stable across re-renders. seq is enough
    // — the store is the only writer, and we never reuse seq values
    // even after a clear (which resets the array, not the counter).
    const seq = nextSeq++;
    const entry: ChartEntry = { id: `chart-${seq}`, seq, args };
    charts = [entry, ...charts];
    emit();
    return entry;
  },

  remove: (id: string): void => {
    const next = charts.filter((c) => c.id !== id);
    if (next.length === charts.length) return;
    charts = next;
    emit();
  },

  /** Clear charts whose provenance matches. With no args, clears
   *  ONLY untagged charts (the Analytics-tab "dashboard" set) so the
   *  user's "Clear all" on Analytics doesn't nuke segment-EDA charts
   *  that live inside segment detail panels. Pass an explicit
   *  source_kind+source_id to clear a specific segment's charts. */
  clear: (sourceKind?: string, sourceId?: string): void => {
    const next = charts.filter((c) => !entryMatchesSource(c, sourceKind, sourceId));
    if (next.length === charts.length) return;
    charts = next;
    emit();
  },
};

/** All charts, untagged + tagged. Rarely what you want — prefer
 *  useDashboardCharts() or useChartsFor(sourceKind, sourceId). */
export function useCharts(): ChartEntry[] {
  return useSyncExternalStore(chartStore.subscribe, chartStore.getSnapshot, chartStore.getSnapshot);
}

/** Charts with NO provenance tag — campaign analytics, dashboard
 *  overviews, ad-hoc questions. Rendered on the Analytics tab. */
export function useDashboardCharts(): ChartEntry[] {
  const all = useCharts();
  return all.filter((c) => !c.args.source_kind);
}

/** Charts tagged with a specific (source_kind, source_id) — used by
 *  the segment detail panel to show its own EDA pass. */
export function useChartsFor(sourceKind: string, sourceId: string): ChartEntry[] {
  const all = useCharts();
  return all.filter((c) => entryMatchesSource(c, sourceKind, sourceId));
}
