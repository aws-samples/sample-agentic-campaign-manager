/**
 * External store for the customer create/edit entry path.
 *
 * Mirrors `campaignFormController`. The dashboard's customer list calls
 * `customerFormController.openForCreate()` or `.openForEdit(customer)`;
 * <HITLForms> subscribes via `useCustomerEditor()`, sees `open: true` +
 * a prefill, and mounts the lightbox immediately.
 *
 * Submit dispatches a structured chat message via `agent.addMessage()` +
 * `copilotkit.runAgent()`. The orchestrator owns validation (email
 * uniqueness, plan allow-list, etc.) and routes to the segmentation
 * sub-agent's create_customer_tool / update_customer_tool. If something
 * is wrong the agent replies in chat — same UX as the user typing the
 * edit by hand.
 *
 * Edit submissions carry `customer_id` so the agent can update by id
 * and the user can change the email field (which is the unique
 * identifier from the user's perspective but no longer the lookup key).
 */

import { useSyncExternalStore } from 'react';

export type CustomerFormValues = {
  email?: string;
  first_name?: string;
  last_name?: string;
  gender?: string;
  city?: string;
  age?: number | string;
  plan?: string;
  total_spent?: number | string;
};

type EditorState =
  | { open: false }
  | {
      open: true;
      prefill: CustomerFormValues;
      contextLabel?: string;
      /** Set when editing an existing customer; carried through the
       *  forwardedProps so the orchestrator updates by id. */
      customerId?: string;
    };

type DispatchPayload = {
  visible: string;
  forwarded: Record<string, unknown>;
};

type DispatchRunner = (payload: DispatchPayload) => Promise<void> | void;

let snapshot: EditorState = { open: false };
const listeners = new Set<() => void>();
let runner: DispatchRunner | null = null;

function emit() {
  listeners.forEach((l) => l());
}

function buildPayload(
  values: CustomerFormValues,
  customerId: string | undefined,
): DispatchPayload {
  // Strip empty/undefined so we don't overwrite real fields with "" on edit.
  const cleaned: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(values)) {
    if (v === undefined || v === null || v === '') continue;
    cleaned[k] = v;
  }

  const subject =
    (typeof values.email === 'string' && values.email.trim()) ||
    [values.first_name, values.last_name].filter(Boolean).join(' ').trim() ||
    'customer';

  const visible = customerId
    ? `Submitted edits to customer ${subject}.`
    : `Submitted new customer details for "${subject}".`;

  return {
    visible,
    forwarded: {
      customer_form_submission: {
        action: customerId ? 'update' : 'create',
        customer_id: customerId ?? null,
        values: cleaned,
      },
    },
  };
}

export const customerFormController = {
  getSnapshot: (): EditorState => snapshot,

  subscribe: (l: () => void): (() => void) => {
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  },

  setRunner: (next: DispatchRunner | null): void => {
    runner = next;
  },

  openForCreate: (
    prefill: CustomerFormValues = {},
    opts?: { contextLabel?: string },
  ): void => {
    snapshot = {
      open: true,
      prefill,
      contextLabel: opts?.contextLabel ?? 'New customer',
    };
    emit();
  },

  openForEdit: (
    prefill: CustomerFormValues,
    opts: { customerId: string; contextLabel?: string },
  ): void => {
    snapshot = {
      open: true,
      prefill,
      customerId: opts.customerId,
      contextLabel:
        opts.contextLabel ??
        `Editing ${prefill.email ?? opts.customerId}`,
    };
    emit();
  },

  cancel: (): void => {
    if (!snapshot.open) return;
    snapshot = { open: false };
    emit();
  },

  submitFromEditor: async (values: CustomerFormValues): Promise<void> => {
    const previous = snapshot;
    snapshot = { open: false };
    emit();
    if (!previous.open) return;
    if (!runner) {
      console.warn('customerFormController: no dispatch runner attached');
      return;
    }
    await runner(buildPayload(values, previous.customerId));
  },
};

export function useCustomerEditor():
  | { open: false; prefill: CustomerFormValues; contextLabel?: string; customerId?: string }
  | { open: true; prefill: CustomerFormValues; contextLabel?: string; customerId?: string } {
  const s = useSyncExternalStore(customerFormController.subscribe, customerFormController.getSnapshot);
  if (s.open) return s;
  return { open: false, prefill: {} };
}
