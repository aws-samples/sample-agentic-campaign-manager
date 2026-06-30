/**
 * Tiny, dependency-free store for the dashboard surfaces the agent can
 * drive (tab + per-tab filter). Lives next to `useAppState` so the rest
 * of the app reads UI knobs from one place.
 *
 * Why not React context: the agent's frontend-tool handler needs to
 * mutate the tab from outside the React tree, and a plain external store
 * with `useSyncExternalStore` is the cleanest path. Same shape as zustand
 * without the dep.
 */

import { useSyncExternalStore } from 'react';

export type DashboardTab =
  | 'campaigns'
  | 'segments'
  | 'templates'
  | 'customers'
  | 'analytics';

export type FilterState = Record<string, string>;

export type DashboardSnapshot = {
  tab: DashboardTab;
  filters: FilterState;
  /** When set, the active tab's list should auto-open this resource's
   *  detail view. Cleared when the user backs out or changes tabs. */
  focusedId?: string;
  /** Optional sub-tab within the focused detail view (e.g. 'analytics'
   *  on the campaign detail). Detail components consume + clear it
   *  alongside `focusedId` via consumeFocus(). Lists without tabs
   *  ignore it. */
  focusedTab?: string;
  /** Monotonic counter that bumps on every refresh request (agent tool
   *  or refresh button). Lists subscribe to it and refetch on change. */
  refreshTick: number;
  /** Monotonic counter bumped when the agent explicitly asks to land
   *  on the LIST (not a detail). List components subscribe to this
   *  and close their `selected` state — needed so "list templates"
   *  while viewing a single template's detail backs out to the list. */
  backToListTick: number;
};

const VALID_TABS: ReadonlySet<DashboardTab> = new Set([
  'campaigns', 'segments', 'templates', 'customers', 'analytics',
]);

let snapshot: DashboardSnapshot = {
  tab: 'campaigns', filters: {}, refreshTick: 0, backToListTick: 0,
};
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((l) => l());
}

export const dashboardController = {
  getSnapshot: (): DashboardSnapshot => snapshot,

  subscribe: (l: () => void): (() => void) => {
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  },

  setTab: (tab: DashboardTab): void => {
    if (snapshot.tab === tab && !snapshot.focusedId) return;
    snapshot = {
      tab, filters: {},
      refreshTick: snapshot.refreshTick,
      backToListTick: snapshot.backToListTick,
    };
    emit();
  },

  /** Switch tab AND signal any open detail in that tab to close, so
   *  the user lands on the list. Used by NavigationConsumer for
   *  nav_command{action:'list'} — bumps backToListTick so list
   *  components subscribed to it drop their selected state even when
   *  the active tab didn't change. */
  showList: (tab: DashboardTab): void => {
    snapshot = {
      tab, filters: {},
      focusedId: undefined,
      refreshTick: snapshot.refreshTick,
      backToListTick: snapshot.backToListTick + 1,
    };
    emit();
  },

  setFilter: (field: string, value: string): void => {
    const next = { ...snapshot.filters, [field]: value };
    snapshot = { ...snapshot, filters: next };
    emit();
  },

  /** Bump backToListTick without switching tab — used when a list-style
   *  refresh should also close any currently-open detail (e.g. after
   *  a delete that the user confirmed inline). */
  bumpBackToList: (): void => {
    snapshot = { ...snapshot, backToListTick: snapshot.backToListTick + 1 };
    emit();
  },

  /** Bump the refresh counter so subscribed list/detail views re-fetch.
   *  Triggered by NavigationConsumer when `nav_command.refresh` is
   *  true, and by the manual refresh button each list renders. The
   *  components themselves decide whether to refetch a list or a
   *  single detail based on what they currently show. */
  requestRefresh: (): void => {
    snapshot = {
      ...snapshot,
      refreshTick: snapshot.refreshTick + 1,
    };
    emit();
  },

  /** Switch tab AND mark a resource id to auto-open. List components
   *  subscribe to this and navigate to the matching row's detail view.
   *  Optional `focusedTab` lands on a sub-tab inside that detail (e.g.
   *  'analytics' on the campaign detail). Detail components without
   *  tabs ignore it. */
  focusResource: (type: string, id: string, focusedTab?: string): void => {
    const tab = dashboardController.resourceTypeToTab(type);
    if (!tab) return;
    snapshot = {
      tab, filters: {}, focusedId: id, focusedTab,
      refreshTick: snapshot.refreshTick,
      backToListTick: snapshot.backToListTick,
    };
    emit();
  },

  /** Called by a list component once it has consumed `focusedId` and
   *  navigated to the detail view, so the focus signal isn't re-fired
   *  on subsequent renders. Also clears any pending sub-tab. */
  consumeFocus: (): void => {
    if (!snapshot.focusedId && !snapshot.focusedTab) return;
    snapshot = { ...snapshot, focusedId: undefined, focusedTab: undefined };
    emit();
  },

  resourceTypeToTab(type: string): DashboardTab | null {
    // Map AG-UI ResourceType (singular) onto the dashboard tab (plural).
    if (type === 'campaign' || type === 'campaigns') return 'campaigns';
    if (type === 'segment' || type === 'segments') return 'segments';
    if (type === 'template' || type === 'templates') return 'templates';
    if (type === 'customer' || type === 'customers') return 'customers';
    return null;
  },

  isValidTab(tab: string): tab is DashboardTab {
    return VALID_TABS.has(tab as DashboardTab);
  },
};

export function useDashboard(): DashboardSnapshot {
  return useSyncExternalStore(dashboardController.subscribe, dashboardController.getSnapshot);
}
