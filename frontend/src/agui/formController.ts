/**
 * External store for the campaign edit-button entry path.
 *
 * The edit button on a campaign row (commit F) calls
 * `campaignFormController.openForEdit(campaign)`. The HITLForms component
 * subscribes via `useCampaignEditor()`, sees `open: true` + a prefill, and
 * mounts the lightbox immediately.
 *
 * On submit, we don't try to PATCH the campaign over REST — the orchestrator
 * is the source of truth for validation (SES sender, segment status,
 * template existence). Instead, we dispatch a structured chat message via
 * `agent.addMessage()` + `copilotkit.runAgent()`, and the orchestrator
 * routes through the campaign specialist's `update_campaign_tool`. If
 * something is wrong, the agent replies in chat — same UX as the user
 * having typed the edit by hand.
 *
 * The dispatch helpers are wired by HITLForms via setRunner() since they
 * depend on the active agent, which is only available inside the React
 * tree.
 */

import { useSyncExternalStore } from 'react';

export type CampaignFormValues = {
  name?: string;
  description?: string;
  segment_id?: string;
  template_id?: string;
  from_email?: string;
  scheduled_at?: string;
};

type EditorState =
  | { open: false }
  | {
      open: true;
      prefill: CampaignFormValues;
      contextLabel?: string;
      /** When set, the orchestrator should update this campaign instead of
       *  creating a new one. Surfaced in the dispatched chat message. */
      campaignId?: string;
    };

type DispatchPayload = {
  /** Short, user-readable summary that lands as a visible chat message. */
  visible: string;
  /** Structured values passed via forwardedProps (NOT visible in chat).
   *  state_context_builder lifts them out and feeds them to the
   *  orchestrator on the next turn. */
  forwarded: Record<string, unknown>;
};

type DispatchRunner = (payload: DispatchPayload) => Promise<void> | void;

let snapshot: EditorState = { open: false };
const listeners = new Set<() => void>();
let runner: DispatchRunner | null = null;

function emit() {
  listeners.forEach((l) => l());
}

function buildEditPayload(
  values: CampaignFormValues,
  campaignId: string | undefined,
): DispatchPayload {
  const cleaned = Object.fromEntries(
    Object.entries(values).filter(([, v]) => v !== undefined && v !== ''),
  );

  // Visible message stays terse — users don't want to read their own form
  // dump back at them. Detailed values travel via forwarded props
  // (invisible to chat, read by state_context_builder server-side).
  const subject = values.name?.trim() || 'campaign';
  const visible = campaignId
    ? `Submitted edits to campaign ${campaignId}.`
    : `Submitted new campaign details for "${subject}".`;

  return {
    visible,
    forwarded: {
      campaign_form_submission: {
        action: campaignId ? 'update' : 'create',
        campaign_id: campaignId ?? null,
        values: cleaned,
      },
    },
  };
}

export const campaignFormController = {
  getSnapshot: (): EditorState => snapshot,

  subscribe: (l: () => void): (() => void) => {
    listeners.add(l);
    return () => listeners.delete(l) && undefined;
  },

  /** Wire the dispatcher. Called once from HITLForms with the live agent. */
  setRunner: (next: DispatchRunner | null): void => {
    runner = next;
  },

  openForEdit: (
    prefill: CampaignFormValues,
    opts?: { campaignId?: string; contextLabel?: string },
  ): void => {
    snapshot = {
      open: true,
      prefill,
      campaignId: opts?.campaignId,
      contextLabel: opts?.contextLabel ?? (opts?.campaignId ? `Editing ${opts.campaignId}` : 'New campaign'),
    };
    emit();
  },

  cancel: (): void => {
    if (!snapshot.open) return;
    snapshot = { open: false };
    emit();
  },

  /** Submit from the edit-button entry path (not from the chat HITL path —
   *  that goes through respond() directly). Dispatches a structured chat
   *  message; orchestrator validates + updates. */
  submitFromEditor: async (values: CampaignFormValues): Promise<void> => {
    const previous = snapshot;
    snapshot = { open: false };
    emit();
    if (!previous.open) return;
    if (!runner) {
      console.warn('campaignFormController: no dispatch runner attached');
      return;
    }
    await runner(buildEditPayload(values, previous.campaignId));
  },
};

export function useCampaignEditor():
  | { open: false; prefill: CampaignFormValues; contextLabel?: string }
  | { open: true; prefill: CampaignFormValues; contextLabel?: string } {
  const s = useSyncExternalStore(campaignFormController.subscribe, campaignFormController.getSnapshot);
  if (s.open) return s;
  return { open: false, prefill: {} };
}
