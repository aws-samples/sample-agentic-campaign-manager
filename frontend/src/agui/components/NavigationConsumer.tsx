/**
 * Consumes nav_command from shared agent state and drives the dashboard.
 *
 * Specialist tools yield {state: {nav_command: {type, id?, action,
 * refresh, nonce}}} mid-stream; ag_ui_strands forwards that as a
 * STATE_SNAPSHOT (merged with current state by the vendored bridge);
 * `useAppState()` mirrors it on the client. This component fires
 * dashboardController side effects exactly once per nonce.
 *
 * Why nonce-keyed and not message-stream-driven (the previous
 * ResourceNavigator approach): ag_ui_strands' tool-result content is a
 * JSON string parsed via `json.loads + naive single-→-double-quote
 * replace`, which breaks on apostrophes. Driving from shared state
 * sidesteps that entirely — the FE just reads structured JSON the
 * AG-UI client already deserialized.
 *
 * Why a ref for last-consumed nonce: useAppState() throttles updates,
 * so the same snapshot may render multiple times. We must fire only
 * on a genuine nonce change, regardless of render count or throttling.
 *
 * Mounted once inside <CopilotKitProvider>, alongside SessionPersistence.
 * Renders nothing.
 */

import { useEffect, useRef } from 'react';

import { dashboardController } from '../dashboardController';
import { useAppState } from '../state';

export function NavigationConsumer(): null {
  const { state } = useAppState();
  const nav = state.nav_command ?? null;
  const lastNonceRef = useRef<string | null>(null);

  useEffect(() => {
    if (!nav?.nonce) return;
    if (lastNonceRef.current === nav.nonce) return;
    lastNonceRef.current = nav.nonce;

    if (nav.action === 'list' || nav.action === 'deleted' || !nav.id) {
      const tab = dashboardController.resourceTypeToTab(nav.type);
      // showList (vs setTab) bumps backToListTick so any list whose
      // detail view is open closes it — needed for "list templates"
      // while viewing one specific template's detail.
      if (tab) dashboardController.showList(tab);
    } else {
      // `nav.tab` lets a focus command land on a sub-tab inside the
      // detail view (e.g. 'analytics' on the campaign detail). Detail
      // components without tabs ignore it.
      dashboardController.focusResource(nav.type, nav.id, nav.tab);
    }

    if (nav.refresh) {
      dashboardController.requestRefresh();
    }
  }, [nav]);

  return null;
}
