/**
 * HITL forms registered via useHumanInTheLoop.
 *
 * Two forms ship in step 2.5/E:
 *   - collect_campaign_fields: create/edit campaign metadata
 *   - confirm_campaign_launch: replaces the V1 "type 'confirm'" hack
 *
 * Both render inline-in-chat (via the useHumanInTheLoop render prop) AND
 * support an Expand button that opens the same form in a modal Lightbox.
 * Submit/Cancel from either surface fires `respond()` once and freezes
 * both surfaces.
 *
 * Step 6 carries this pattern to segment + template forms (see
 * docs/v2/05-hitl-and-state.md).
 *
 * `confirm_delete` is the generic delete-confirmation dialog the
 * orchestrator must call before routing any delete request to a
 * specialist. Same shape as confirm_campaign_launch — Yes/No buttons,
 * returns `{confirmed: true|false}`.
 */

import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { useAgent, useCopilotKit, useHumanInTheLoop } from '@copilotkit/react-core/v2';
import { z } from 'zod';

import {
  FormCard,
  hintStyle,
  inputStyle,
  labelStyle,
  primaryBtn,
  secondaryBtn,
  successBtn,
  dangerBtn,
} from './FormCard';
import { Lightbox } from './Lightbox';
import {
  campaignFormController,
  useCampaignEditor,
  type CampaignFormValues,
} from '../formController';
import {
  customerFormController,
  useCustomerEditor,
  type CustomerFormValues,
} from '../customerFormController';
import { segmentEdaController } from '../segmentEdaController';
import { campaignAnalyticsController } from '../campaignAnalyticsController';
import { dashboardController } from '../dashboardController';
import { useHitlPendingMark } from '../hitlGate';
import { SelectOptionForm, type SelectOptionArgs } from './SelectOption';
import { SenderPicker } from './SenderPicker';
import { ResourcePicker } from './ResourcePicker';

// ── collect_campaign_fields ───────────────────────────────────────────

type CampaignFieldsArgs = {
  // Prefill emitted by the agent. Each is optional — partial drafts are valid.
  name?: string;
  description?: string;
  segment_id?: string;
  template_id?: string;
  from_email?: string;
  scheduled_at?: string;
  // The agent passes a hint about why it's asking, e.g. "creating a new
  // campaign" vs "filling in missing fields for campaign X". Surfaced as
  // the form subtitle.
  context?: string;
};

function CampaignFieldsBody({
  values,
  setField,
  isFinalState,
}: {
  values: CampaignFormValues;
  setField: <K extends keyof CampaignFormValues>(k: K, v: CampaignFormValues[K]) => void;
  isFinalState: boolean;
}) {
  const disabled = isFinalState;
  return (
    <>
      <Field label="Campaign name" required>
        <input
          style={inputStyle}
          type="text"
          value={values.name ?? ''}
          onChange={(e) => setField('name', e.target.value)}
          placeholder="e.g. Spring 2026 Promo"
          disabled={disabled}
        />
      </Field>

      <Field label="Description">
        <textarea
          style={{ ...inputStyle, minHeight: 64, resize: 'vertical' }}
          value={values.description ?? ''}
          onChange={(e) => setField('description', e.target.value)}
          placeholder="What is this campaign for?"
          disabled={disabled}
        />
      </Field>

      <SenderPicker
        value={values.from_email}
        onChange={(next) => setField('from_email', next)}
        disabled={disabled}
        required
      />

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <ResourcePicker
          kind="segment"
          value={values.segment_id}
          onChange={(next) => setField('segment_id', next)}
          disabled={disabled}
        />
        <ResourcePicker
          kind="template"
          value={values.template_id}
          onChange={(next) => setField('template_id', next)}
          disabled={disabled}
        />
      </div>

      <Field label="Launch timing">
        <div style={{ display: 'flex', gap: 16, alignItems: 'center', marginBottom: values.scheduled_at ? 8 : 0 }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.85rem', cursor: disabled ? 'not-allowed' : 'pointer' }}>
            <input
              type="radio"
              checked={!values.scheduled_at}
              onChange={() => setField('scheduled_at', undefined)}
              disabled={disabled}
            />
            <span>Now</span>
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.85rem', cursor: disabled ? 'not-allowed' : 'pointer' }}>
            <input
              type="radio"
              checked={!!values.scheduled_at}
              onChange={() => {
                if (values.scheduled_at) return;
                const d = new Date(Date.now() + 5 * 60 * 1000);
                const pad = (n: number) => String(n).padStart(2, '0');
                setField(
                  'scheduled_at',
                  `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`,
                );
              }}
              disabled={disabled}
            />
            <span>Schedule for later</span>
          </label>
        </div>
        {values.scheduled_at && (
          <input
            style={inputStyle}
            type="datetime-local"
            value={values.scheduled_at}
            onChange={(e) => setField('scheduled_at', e.target.value)}
            disabled={disabled}
          />
        )}
      </Field>
    </>
  );
}

function Field({
  label,
  hint,
  required,
  children,
}: {
  label: string;
  hint?: string;
  required?: boolean;
  children: React.ReactNode;
}) {
  return (
    <label style={{ display: 'block' }}>
      <span style={labelStyle}>
        {label}
        {required && <span style={{ color: '#dc2626', marginLeft: 4 }}>*</span>}
      </span>
      {children}
      {hint && <div style={hintStyle}>{hint}</div>}
    </label>
  );
}

type Source = 'chat' | 'edit-button';

function CampaignFieldsForm({
  prefill,
  contextLabel,
  source,
  onSubmit,
  onCancel,
  status,
}: {
  prefill: CampaignFormValues;
  contextLabel?: string;
  source: Source;
  onSubmit: (values: CampaignFormValues) => void;
  onCancel: () => void;
  status: 'idle' | 'submitted' | 'cancelled';
}) {
  // Edit-button entry opens the lightbox immediately. Chat entry starts
  // inline; user clicks Expand to open the lightbox.
  const [expanded, setExpanded] = useState(source === 'edit-button');
  const [values, setValues] = useState<CampaignFormValues>(prefill);
  const isFinalState = status !== 'idle';

  // Re-sync when the agent re-emits prefill values (partial-update round 2).
  // CopilotKit calls our render fn on every parent re-render with a NEW
  // prefill object literal — depending on object identity here would fire
  // the effect on every keystroke and overwrite the user's edits. Compare
  // a stable signature (JSON of the prefill values) so we only re-sync
  // when the agent actually emitted different prefill data.
  const prefillSignature = JSON.stringify(prefill);
  const lastPrefillSignature = useRef(prefillSignature);
  useEffect(() => {
    if (lastPrefillSignature.current === prefillSignature) return;
    lastPrefillSignature.current = prefillSignature;
    setValues((prev) => {
      const merged: CampaignFormValues = { ...prev };
      for (const [k, v] of Object.entries(prefill)) {
        if (v && !merged[k as keyof CampaignFormValues]) {
          (merged as Record<string, unknown>)[k] = v;
        }
      }
      return merged;
    });
  }, [prefillSignature, prefill]);

  const setField = <K extends keyof CampaignFormValues>(k: K, v: CampaignFormValues[K]) => {
    setValues((prev) => ({ ...prev, [k]: v }));
  };

  const canSubmit = !!values.name?.trim() && !!values.from_email?.trim();

  const submit = () => {
    if (!canSubmit || isFinalState) return;
    onSubmit(values);
    setExpanded(false);
  };

  const cancel = () => {
    if (isFinalState) return;
    onCancel();
    setExpanded(false);
  };

  const footer = isFinalState ? null : (
    <>
      <button type="button" onClick={cancel} style={secondaryBtn}>
        Cancel
      </button>
      <button
        type="button"
        onClick={submit}
        style={{
          ...primaryBtn,
          opacity: canSubmit ? 1 : 0.55,
          cursor: canSubmit ? 'pointer' : 'not-allowed',
        }}
        disabled={!canSubmit}
      >
        Submit
      </button>
    </>
  );

  // Only ONE CampaignFieldsBody is mounted at a time. When the lightbox is
  // open, the inline card hides its body (replaced by a small "Editing in
  // expanded view…" placeholder so the chat doesn't show a giant blank).
  // Otherwise React would have two input trees with the same controlled
  // values fighting over focus on every keystroke.
  const inline = source === 'chat';
  const lightboxOpen = expanded && !isFinalState;

  const cardEl = inline ? (
    <FormCard
      title="Campaign details"
      subtitle={contextLabel}
      emoji="📊"
      onExpand={isFinalState ? undefined : () => setExpanded(true)}
      status={status}
      finishedLine={
        status === 'submitted'
          ? `Campaign details submitted${values.name ? `: ${values.name}` : ''}`
          : 'Campaign form cancelled'
      }
      footer={lightboxOpen ? null : footer}
    >
      {lightboxOpen ? (
        <div style={{ fontSize: '0.85rem', color: '#64748b' }}>
          Editing in expanded view…
        </div>
      ) : (
        <CampaignFieldsBody values={values} setField={setField} isFinalState={isFinalState} />
      )}
    </FormCard>
  ) : null;

  return (
    <>
      {cardEl}
      <Lightbox open={lightboxOpen} onClose={cancel} ariaLabel="Edit campaign">
        <FormCard
          title="Campaign details"
          subtitle={contextLabel}
          emoji="📊"
          inline={false}
          status="idle"
          footer={footer}
        >
          <CampaignFieldsBody values={values} setField={setField} isFinalState={isFinalState} />
        </FormCard>
      </Lightbox>
    </>
  );
}

// ── confirm_campaign_launch ───────────────────────────────────────────

type ConfirmLaunchArgs = {
  campaign_id: string;
  campaign_name?: string;
  summary?: string;
  recipient_count?: number;
  schedule_time?: string;
};

function ConfirmLaunchDialog({
  args,
  onConfirm,
  onReject,
  status,
}: {
  args: ConfirmLaunchArgs;
  onConfirm: () => void;
  onReject: () => void;
  status: 'idle' | 'submitted' | 'cancelled';
}) {
  const isFinalState = status !== 'idle';
  const subject = args.campaign_name ?? args.campaign_id;

  const summaryRow: CSSProperties = {
    display: 'flex',
    gap: 12,
    fontSize: '0.85rem',
    color: '#475569',
  };

  return (
    <FormCard
      title={`Launch ${subject}?`}
      subtitle="This will execute the campaign and send emails to all recipients."
      emoji="🚀"
      status={status}
      finishedLine={
        status === 'submitted' ? `Launch confirmed for ${subject}` : `Launch rejected for ${subject}`
      }
      footer={
        isFinalState ? null : (
          <>
            <button type="button" onClick={onReject} style={dangerBtn}>
              Reject
            </button>
            <button type="button" onClick={onConfirm} style={successBtn}>
              Confirm launch
            </button>
          </>
        )
      }
    >
      {args.summary && (
        <div
          style={{
            background: '#f8fafc',
            border: '1px solid #e2e8f0',
            borderRadius: 8,
            padding: 12,
            fontSize: '0.85rem',
            color: '#334155',
            whiteSpace: 'pre-wrap',
          }}
        >
          {args.summary}
        </div>
      )}
      <div style={summaryRow}>
        {args.recipient_count !== undefined && (
          <span>
            <strong>{args.recipient_count.toLocaleString()}</strong> recipients
          </span>
        )}
        {args.schedule_time && (
          <span>
            Scheduled for <strong>{args.schedule_time}</strong>
          </span>
        )}
      </div>
    </FormCard>
  );
}

// ── Stable render components ──────────────────────────────────────────
// CopilotKit's useHumanInTheLoop holds onto the `render` function by
// identity. If we pass an inline arrow on every render of HITLForms,
// every parent re-render produces a new component type → React unmounts
// the form (losing focus) and remounts it. Module-scoped components
// keep the identity stable across renders.

type HITLRenderProps<Args> = {
  args: Partial<Args>;
  status: 'inProgress' | 'executing' | 'complete';
  respond?: (result: unknown) => Promise<void>;
};

function CollectCampaignFieldsRender(
  props: HITLRenderProps<CampaignFieldsArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as CampaignFieldsArgs;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  return (
    <CampaignFieldsForm
      source="chat"
      prefill={{
        name: a.name,
        description: a.description,
        segment_id: a.segment_id,
        template_id: a.template_id,
        from_email: a.from_email,
        scheduled_at: a.scheduled_at,
      }}
      contextLabel={a.context}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onSubmit={(values) => respond?.(values)}
      onCancel={() => respond?.({ cancelled: true })}
    />
  );
}

function ConfirmCampaignLaunchRender(
  props: HITLRenderProps<ConfirmLaunchArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as ConfirmLaunchArgs;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  return (
    <ConfirmLaunchDialog
      args={a}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onConfirm={() => respond?.({ confirmed: true })}
      onReject={() => respond?.({ confirmed: false })}
    />
  );
}

// ── confirm_delete ────────────────────────────────────────────────────

type ResourceKind = 'customer' | 'segment' | 'campaign' | 'template';

type ConfirmDeleteArgs = {
  resource_type: ResourceKind;
  resource_id: string;
  resource_name?: string;
  summary?: string;
};

const RESOURCE_LABEL: Record<ResourceKind, string> = {
  customer: 'customer',
  segment: 'segment',
  campaign: 'campaign',
  template: 'template',
};

const RESOURCE_EMOJI: Record<ResourceKind, string> = {
  customer: '👤',
  segment: '🎯',
  campaign: '📊',
  template: '✉️',
};

function ConfirmDeleteDialog({
  args,
  onConfirm,
  onReject,
  status,
}: {
  args: ConfirmDeleteArgs;
  onConfirm: () => void;
  onReject: () => void;
  status: 'idle' | 'submitted' | 'cancelled';
}) {
  const isFinalState = status !== 'idle';
  const kind = (RESOURCE_LABEL[args.resource_type] ?? 'resource') as string;
  const subject = args.resource_name?.trim() || args.resource_id;
  const emoji = RESOURCE_EMOJI[args.resource_type] ?? '🗑️';

  return (
    <FormCard
      title={`Delete ${kind} "${subject}"?`}
      subtitle={`This will permanently delete the ${kind}.`}
      emoji={emoji}
      status={status}
      finishedLine={
        status === 'submitted'
          ? `Delete confirmed for ${kind} ${subject}`
          : `Delete cancelled for ${kind} ${subject}`
      }
      footer={
        isFinalState ? null : (
          <>
            <button type="button" onClick={onReject} style={secondaryBtn}>
              No, cancel
            </button>
            <button type="button" onClick={onConfirm} style={dangerBtn}>
              Yes, delete
            </button>
          </>
        )
      }
    >
      {args.summary && (
        <div
          style={{
            background: '#fef2f2',
            border: '1px solid #fecaca',
            borderRadius: 8,
            padding: 12,
            fontSize: '0.85rem',
            color: '#7f1d1d',
            whiteSpace: 'pre-wrap',
          }}
        >
          {args.summary}
        </div>
      )}
    </FormCard>
  );
}

// ── confirm_view_or_refresh_analytics ─────────────────────────────────
//
// Two-button (+ Cancel) dialog for the cached-analytics view-vs-refresh
// gate. Returns a discrete `action` ∈ {'view', 'refresh', 'cancel'} so
// the orchestrator never has to interpret free-form input. Used for both
// segment EDA and campaign analytics.

type ViewOrRefreshKind = 'segment' | 'campaign';

type ConfirmViewOrRefreshArgs = {
  resource_type: ViewOrRefreshKind;
  resource_id: string;
  resource_name?: string;
  generated_at?: string;
  is_stale?: boolean;
  chart_count?: number;
  member_count?: number;
};

function formatRelativeTimeLabel(iso?: string): string | null {
  if (!iso) return null;
  const ts = Date.parse(iso);
  if (isNaN(ts)) return null;
  const diffSec = Math.round((ts - Date.now()) / 1000);
  const abs = Math.abs(diffSec);
  const fmt = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
  if (abs < 60) return fmt.format(diffSec, 'second');
  if (abs < 3600) return fmt.format(Math.round(diffSec / 60), 'minute');
  if (abs < 86400) return fmt.format(Math.round(diffSec / 3600), 'hour');
  if (abs < 86400 * 30) return fmt.format(Math.round(diffSec / 86400), 'day');
  if (abs < 86400 * 365) return fmt.format(Math.round(diffSec / (86400 * 30)), 'month');
  return fmt.format(Math.round(diffSec / (86400 * 365)), 'year');
}

function ConfirmViewOrRefreshDialog({
  args,
  onView,
  onRefresh,
  onCancel,
  status,
}: {
  args: ConfirmViewOrRefreshArgs;
  onView: () => void;
  onRefresh: () => void;
  onCancel: () => void;
  status: 'idle' | 'submitted' | 'cancelled';
}) {
  const isFinalState = status !== 'idle';
  const kind = args.resource_type === 'campaign' ? 'campaign' : 'segment';
  const subject = args.resource_name?.trim() || args.resource_id;
  const emoji = kind === 'campaign' ? '📊' : '🎯';
  const generatedLabel = formatRelativeTimeLabel(args.generated_at);

  const subtitleParts: string[] = [];
  if (generatedLabel) subtitleParts.push(`Last analyzed ${generatedLabel}`);
  if (typeof args.chart_count === 'number') {
    subtitleParts.push(`${args.chart_count} chart${args.chart_count === 1 ? '' : 's'}`);
  }
  if (typeof args.member_count === 'number' && kind === 'segment') {
    subtitleParts.push(`${args.member_count.toLocaleString()} customers`);
  }
  const subtitle = subtitleParts.join(' · ');

  return (
    <FormCard
      title={`Analytics for "${subject}"`}
      subtitle={subtitle}
      emoji={emoji}
      status={status}
      finishedLine={
        status === 'submitted'
          ? `Showing analytics for ${subject}`
          : `No action taken for ${subject}`
      }
      footer={
        isFinalState ? null : (
          // Stack-as-list: vertical column overrides FormCard's default
          // horizontal footer, matching the "list" feel the user asked
          // for. Width:100% so each button fills the row.
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              width: '100%',
            }}
          >
            <button
              type="button"
              onClick={onView}
              style={{ ...successBtn, width: '100%' }}
            >
              View existing
            </button>
            <button
              type="button"
              onClick={onRefresh}
              style={{ ...dangerBtn, width: '100%' }}
            >
              Run a fresh analysis
            </button>
            <button
              type="button"
              onClick={onCancel}
              style={{ ...secondaryBtn, width: '100%' }}
            >
              Cancel
            </button>
          </div>
        )
      }
    >
      {args.is_stale && (
        <div
          style={{
            background: '#fef3c7',
            border: '1px solid #fbbf24',
            borderRadius: 8,
            padding: 12,
            fontSize: '0.85rem',
            color: '#92400e',
          }}
        >
          The {kind} was refreshed since the last analysis. The cached
          charts may be out of date — run a fresh analysis to pick up
          the latest data.
        </div>
      )}
    </FormCard>
  );
}

function ConfirmViewOrRefreshRender(
  props: HITLRenderProps<ConfirmViewOrRefreshArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as ConfirmViewOrRefreshArgs;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  const safeArgs: ConfirmViewOrRefreshArgs = {
    resource_type: (a.resource_type ?? 'segment') as ViewOrRefreshKind,
    resource_id: a.resource_id ?? '',
    resource_name: a.resource_name,
    generated_at: a.generated_at,
    is_stale: a.is_stale,
    chart_count: a.chart_count,
    member_count: a.member_count,
  };
  // FE-side navigation on 'view' so the user always lands on the
  // Analytics tab regardless of whether the orchestrator emits a
  // nav_command in its follow-up turn. Belt-and-suspenders: the
  // backend prompt also asks for a nav_command, but model compliance
  // can't be load-bearing for navigation.
  const onView = () => {
    if (safeArgs.resource_id) {
      dashboardController.focusResource(
        safeArgs.resource_type,
        safeArgs.resource_id,
        'analytics',
      );
    }
    respond?.({ action: 'view' });
  };
  return (
    <ConfirmViewOrRefreshDialog
      args={safeArgs}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onView={onView}
      onRefresh={() => respond?.({ action: 'refresh' })}
      onCancel={() => respond?.({ action: 'cancel' })}
    />
  );
}

function ConfirmDeleteRender(
  props: HITLRenderProps<ConfirmDeleteArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as ConfirmDeleteArgs;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  // Defensive defaults: agent might emit a partial schema during streaming.
  const safeArgs: ConfirmDeleteArgs = {
    resource_type: (a.resource_type ?? 'segment') as ResourceKind,
    resource_id: a.resource_id ?? '',
    resource_name: a.resource_name,
    summary: a.summary,
  };
  return (
    <ConfirmDeleteDialog
      args={safeArgs}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onConfirm={() => respond?.({ confirmed: true })}
      onReject={() => respond?.({ confirmed: false })}
    />
  );
}

// ── confirm_segment_create ────────────────────────────────────────────

type SampleCustomer = {
  customer_id?: string;
  email?: string;
  first_name?: string;
  last_name?: string;
  city?: string;
  plan?: string;
  total_spent?: string | number;
};

type ConfirmSegmentCreateArgs = {
  segment_name: string;
  description?: string;
  sql_query: string;
  member_count: number;
  sample_customers?: SampleCustomer[];
};

function ConfirmSegmentCreateDialog({
  args,
  onConfirm,
  onReject,
  status,
}: {
  args: ConfirmSegmentCreateArgs;
  onConfirm: () => void;
  onReject: () => void;
  status: 'idle' | 'submitted' | 'cancelled';
}) {
  const isFinalState = status !== 'idle';
  const subject = args.segment_name || '(unnamed)';
  const samples = Array.isArray(args.sample_customers) ? args.sample_customers : [];

  const codeBlock: CSSProperties = {
    background: '#0f172a',
    color: '#e2e8f0',
    borderRadius: 8,
    padding: 12,
    fontSize: '0.78rem',
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
    whiteSpace: 'pre-wrap',
    wordBreak: 'break-word',
    maxHeight: 180,
    overflow: 'auto',
  };
  const tableWrap: CSSProperties = {
    border: '1px solid #e2e8f0',
    borderRadius: 8,
    overflow: 'hidden',
    maxHeight: 280,
    overflowY: 'auto',
  };
  const tableStyle: CSSProperties = {
    width: '100%',
    borderCollapse: 'collapse',
    fontSize: '0.78rem',
  };
  const thStyle: CSSProperties = {
    textAlign: 'left',
    padding: '6px 10px',
    background: '#f8fafc',
    color: '#475569',
    fontWeight: 600,
    borderBottom: '1px solid #e2e8f0',
    position: 'sticky',
    top: 0,
  };
  const tdStyle: CSSProperties = {
    padding: '6px 10px',
    borderBottom: '1px solid #f1f5f9',
    color: '#334155',
  };
  const sectionLabel: CSSProperties = {
    fontSize: '0.72rem',
    textTransform: 'uppercase',
    letterSpacing: 0.4,
    color: '#64748b',
    marginBottom: 6,
  };

  return (
    <FormCard
      title={`Save segment "${subject}"?`}
      subtitle={
        args.member_count === 0
          ? 'No customers match this query — review the SQL before saving.'
          : `${args.member_count.toLocaleString()} customer${args.member_count === 1 ? '' : 's'} match — review and confirm before saving.`
      }
      emoji="🎯"
      status={status}
      finishedLine={
        status === 'submitted'
          ? `Segment "${subject}" saved`
          : `Segment "${subject}" not saved`
      }
      footer={
        isFinalState ? null : (
          <>
            <button type="button" onClick={onReject} style={secondaryBtn}>
              Cancel
            </button>
            <button
              type="button"
              onClick={onConfirm}
              style={successBtn}
              disabled={args.member_count === 0}
              title={args.member_count === 0 ? 'No customers match — fix the SQL first' : undefined}
            >
              Save segment
            </button>
          </>
        )
      }
    >
      {args.description && (
        <div style={{ fontSize: '0.85rem', color: '#475569' }}>{args.description}</div>
      )}

      <div>
        <div style={sectionLabel}>SQL</div>
        <div style={codeBlock}>{args.sql_query || '(no SQL provided)'}</div>
      </div>

      {samples.length > 0 && (
        <div>
          <div style={sectionLabel}>
            Sample · {samples.length} of {args.member_count.toLocaleString()}
          </div>
          <div style={tableWrap}>
            <table style={tableStyle}>
              <thead>
                <tr>
                  <th style={thStyle}>Email</th>
                  <th style={thStyle}>Name</th>
                  <th style={thStyle}>City</th>
                  <th style={thStyle}>Plan</th>
                  <th style={thStyle}>Total spent</th>
                </tr>
              </thead>
              <tbody>
                {samples.map((c, i) => (
                  <tr key={c.customer_id ?? c.email ?? i}>
                    <td style={tdStyle}>{c.email ?? '—'}</td>
                    <td style={tdStyle}>
                      {[c.first_name, c.last_name].filter(Boolean).join(' ') || '—'}
                    </td>
                    <td style={tdStyle}>{c.city ?? '—'}</td>
                    <td style={tdStyle}>{c.plan ?? '—'}</td>
                    <td style={tdStyle}>{c.total_spent != null ? String(c.total_spent) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </FormCard>
  );
}

function ConfirmSegmentCreateRender(
  props: HITLRenderProps<ConfirmSegmentCreateArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as Partial<ConfirmSegmentCreateArgs>;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  // Defensive defaults: agent might emit a partial schema during streaming.
  const safeArgs: ConfirmSegmentCreateArgs = {
    segment_name: a.segment_name ?? '',
    description: a.description,
    sql_query: a.sql_query ?? '',
    member_count: typeof a.member_count === 'number' ? a.member_count : 0,
    sample_customers: Array.isArray(a.sample_customers) ? a.sample_customers : [],
  };
  return (
    <ConfirmSegmentCreateDialog
      args={safeArgs}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onConfirm={() => respond?.({ confirmed: true })}
      onReject={() => respond?.({ confirmed: false })}
    />
  );
}

function SelectOptionRender(
  props: HITLRenderProps<SelectOptionArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as SelectOptionArgs;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  // Defensive defaults: agent might emit a partial schema during streaming.
  const safeArgs: SelectOptionArgs = {
    prompt: a.prompt ?? 'Pick an option',
    options: Array.isArray(a.options) ? a.options : [],
    multi_select: a.multi_select === true,
    source: a.source,
  };
  return (
    <SelectOptionForm
      args={safeArgs}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onSubmit={(selected, otherText) =>
        respond?.(
          otherText !== undefined ? { selected, other_text: otherText } : { selected },
        )
      }
      onCancel={() => respond?.({ cancelled: true })}
    />
  );
}

// ── collect_customer_fields ───────────────────────────────────────────

type CustomerFieldsArgs = {
  email?: string;
  first_name?: string;
  last_name?: string;
  gender?: string;
  city?: string;
  age?: number;
  plan?: string;
  total_spent?: number;
  context?: string;
};

const PLAN_OPTIONS = ['Free', 'Basic', 'Premium', 'Enterprise'] as const;
const GENDER_OPTIONS = ['M', 'F', 'Other'] as const;

function CustomerFieldsBody({
  values,
  setField,
  isFinalState,
}: {
  values: CustomerFormValues;
  setField: <K extends keyof CustomerFormValues>(k: K, v: CustomerFormValues[K]) => void;
  isFinalState: boolean;
}) {
  const disabled = isFinalState;
  return (
    <>
      <Field label="Email" required>
        <input
          style={inputStyle}
          type="email"
          value={values.email ?? ''}
          onChange={(e) => setField('email', e.target.value)}
          placeholder="customer@example.com"
          disabled={disabled}
        />
      </Field>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <Field label="First name">
          <input
            style={inputStyle}
            type="text"
            value={values.first_name ?? ''}
            onChange={(e) => setField('first_name', e.target.value)}
            disabled={disabled}
          />
        </Field>
        <Field label="Last name">
          <input
            style={inputStyle}
            type="text"
            value={values.last_name ?? ''}
            onChange={(e) => setField('last_name', e.target.value)}
            disabled={disabled}
          />
        </Field>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
        <Field label="Plan">
          <select
            style={inputStyle}
            value={values.plan ?? ''}
            onChange={(e) => setField('plan', e.target.value)}
            disabled={disabled}
          >
            <option value="">—</option>
            {PLAN_OPTIONS.map((p) => (
              <option key={p} value={p}>{p}</option>
            ))}
          </select>
        </Field>
        <Field label="Gender">
          <select
            style={inputStyle}
            value={values.gender ?? ''}
            onChange={(e) => setField('gender', e.target.value)}
            disabled={disabled}
          >
            <option value="">—</option>
            {GENDER_OPTIONS.map((g) => (
              <option key={g} value={g}>{g}</option>
            ))}
            {/* If the existing row has a value outside the canonical
                list (case mismatch, future-added enum), surface it as
                its own option so the select prefills correctly
                instead of silently falling back to '—'. */}
            {values.gender &&
              !GENDER_OPTIONS.includes(values.gender as (typeof GENDER_OPTIONS)[number]) && (
                <option key={values.gender} value={values.gender}>
                  {values.gender}
                </option>
              )}
          </select>
        </Field>
        <Field label="Age">
          <input
            style={inputStyle}
            type="number"
            min={0}
            max={120}
            value={values.age ?? ''}
            onChange={(e) => {
              const v = e.target.value;
              setField('age', v === '' ? '' : Number(v));
            }}
            disabled={disabled}
          />
        </Field>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: 12 }}>
        <Field label="City">
          <input
            style={inputStyle}
            type="text"
            value={values.city ?? ''}
            onChange={(e) => setField('city', e.target.value)}
            disabled={disabled}
          />
        </Field>
        <Field label="Total spent ($)">
          <input
            style={inputStyle}
            type="number"
            min={0}
            step="0.01"
            value={values.total_spent ?? ''}
            onChange={(e) => {
              const v = e.target.value;
              setField('total_spent', v === '' ? '' : Number(v));
            }}
            disabled={disabled}
          />
        </Field>
      </div>
    </>
  );
}

function CustomerFieldsForm({
  prefill,
  contextLabel,
  source,
  onSubmit,
  onCancel,
  status,
}: {
  prefill: CustomerFormValues;
  contextLabel?: string;
  source: Source;
  onSubmit: (values: CustomerFormValues) => void;
  onCancel: () => void;
  status: 'idle' | 'submitted' | 'cancelled';
}) {
  const [expanded, setExpanded] = useState(source === 'edit-button');
  const [values, setValues] = useState<CustomerFormValues>(prefill);
  const isFinalState = status !== 'idle';

  // Re-sync prefill on agent re-emit (matches the campaign form's pattern).
  const prefillSignature = JSON.stringify(prefill);
  const lastPrefillSignature = useRef(prefillSignature);
  useEffect(() => {
    if (lastPrefillSignature.current === prefillSignature) return;
    lastPrefillSignature.current = prefillSignature;
    setValues((prev) => {
      const merged: CustomerFormValues = { ...prev };
      for (const [k, v] of Object.entries(prefill)) {
        if (v !== undefined && v !== '' && !merged[k as keyof CustomerFormValues]) {
          (merged as Record<string, unknown>)[k] = v;
        }
      }
      return merged;
    });
  }, [prefillSignature, prefill]);

  const setField = <K extends keyof CustomerFormValues>(k: K, v: CustomerFormValues[K]) => {
    setValues((prev) => ({ ...prev, [k]: v }));
  };

  const canSubmit = !!(values.email && String(values.email).trim());

  const submit = () => {
    if (!canSubmit || isFinalState) return;
    onSubmit(values);
    setExpanded(false);
  };

  const cancel = () => {
    if (isFinalState) return;
    onCancel();
    setExpanded(false);
  };

  const footer = isFinalState ? null : (
    <>
      <button type="button" onClick={cancel} style={secondaryBtn}>
        Cancel
      </button>
      <button
        type="button"
        onClick={submit}
        style={{
          ...primaryBtn,
          opacity: canSubmit ? 1 : 0.55,
          cursor: canSubmit ? 'pointer' : 'not-allowed',
        }}
        disabled={!canSubmit}
      >
        Submit
      </button>
    </>
  );

  const inline = source === 'chat';
  const lightboxOpen = expanded && !isFinalState;

  const cardEl = inline ? (
    <FormCard
      title="Customer details"
      subtitle={contextLabel}
      emoji="👤"
      onExpand={isFinalState ? undefined : () => setExpanded(true)}
      status={status}
      finishedLine={
        status === 'submitted'
          ? `Customer submitted${values.email ? `: ${values.email}` : ''}`
          : 'Customer form cancelled'
      }
      footer={lightboxOpen ? null : footer}
    >
      {lightboxOpen ? (
        <div style={{ fontSize: '0.85rem', color: '#64748b' }}>
          Editing in expanded view…
        </div>
      ) : (
        <CustomerFieldsBody values={values} setField={setField} isFinalState={isFinalState} />
      )}
    </FormCard>
  ) : null;

  return (
    <>
      {cardEl}
      <Lightbox open={lightboxOpen} onClose={cancel} ariaLabel="Edit customer">
        <FormCard
          title="Customer details"
          subtitle={contextLabel}
          emoji="👤"
          inline={false}
          status="idle"
          footer={footer}
        >
          <CustomerFieldsBody values={values} setField={setField} isFinalState={isFinalState} />
        </FormCard>
      </Lightbox>
    </>
  );
}

function CollectCustomerFieldsRender(
  props: HITLRenderProps<CustomerFieldsArgs>,
): React.ReactElement {
  const { args, status, respond } = props;
  const a = (args ?? {}) as CustomerFieldsArgs;
  const formStatus = status === 'complete' ? 'submitted' : 'idle';
  useHitlPendingMark(status !== 'complete');
  return (
    <CustomerFieldsForm
      source="chat"
      prefill={{
        email: a.email,
        first_name: a.first_name,
        last_name: a.last_name,
        gender: a.gender,
        city: a.city,
        age: a.age,
        plan: a.plan,
        total_spent: a.total_spent,
      }}
      contextLabel={a.context}
      status={formStatus as 'idle' | 'submitted' | 'cancelled'}
      onSubmit={(values) => respond?.(values)}
      onCancel={() => respond?.({ cancelled: true })}
    />
  );
}

// ── Hook registrations ────────────────────────────────────────────────

const collectCustomerFieldsSchema = z.object({
  email: z.string().optional(),
  first_name: z.string().optional(),
  last_name: z.string().optional(),
  gender: z.string().optional(),
  city: z.string().optional(),
  age: z.number().optional(),
  plan: z.string().optional(),
  total_spent: z.number().optional(),
  context: z
    .string()
    .optional()
    .describe(
      'One short sentence telling the form what the user is doing, e.g. ' +
        '"Creating a new customer" or "Editing customer alice@example.com". ' +
        'Shown as the form subtitle.',
    ),
});

const collectCampaignFieldsSchema = z.object({
  name: z.string().optional(),
  description: z.string().optional(),
  segment_id: z.string().optional(),
  template_id: z.string().optional(),
  from_email: z.string().optional(),
  scheduled_at: z.string().optional(),
  context: z
    .string()
    .optional()
    .describe(
      'One short sentence telling the form what the user is doing, e.g. ' +
        '"Creating a new campaign" or "Editing campaign Spring Promo". Shown as the form subtitle.',
    ),
});

const confirmCampaignLaunchSchema = z.object({
  campaign_id: z.string(),
  campaign_name: z.string().optional(),
  summary: z
    .string()
    .optional()
    .describe('Multi-line plain-text summary shown above the action buttons.'),
  recipient_count: z.number().optional(),
  schedule_time: z.string().optional(),
});

const sampleCustomerSchema = z
  .object({
    customer_id: z.string().optional(),
    email: z.string().optional(),
    first_name: z.string().optional(),
    last_name: z.string().optional(),
    city: z.string().optional(),
    plan: z.string().optional(),
    total_spent: z.union([z.string(), z.number()]).optional(),
  })
  .passthrough();

const confirmSegmentCreateSchema = z.object({
  segment_name: z.string().describe('The segment name the user asked for.'),
  description: z.string().optional(),
  sql_query: z
    .string()
    .describe('Verbatim SQL the agent generated. Shown to the user read-only.'),
  member_count: z
    .number()
    .describe('Total number of customers matching the query (preview_count).'),
  sample_customers: z
    .array(sampleCustomerSchema)
    .optional()
    .describe(
      'Up to 5 sample matching customers (preview_customers). Pass straight through.',
    ),
});

const confirmDeleteSchema = z.object({
  resource_type: z
    .enum(['customer', 'segment', 'campaign', 'template'])
    .describe('Which kind of resource is being deleted.'),
  resource_id: z
    .string()
    .describe(
      'Stable identifier of the row being deleted (e.g. customer email, ' +
        'segment_id, campaign_id, template_id). Echoed back to the agent ' +
        'in the response so it knows which row the user just confirmed.',
    ),
  resource_name: z
    .string()
    .optional()
    .describe(
      'Human-readable display name for the dialog title. Falls back to ' +
        'resource_id if omitted.',
    ),
  summary: z
    .string()
    .optional()
    .describe(
      'Optional multi-line warning / context shown above the buttons ' +
        '(e.g. "This segment is referenced by 3 campaigns").',
    ),
});

const confirmViewOrRefreshAnalyticsSchema = z.object({
  resource_type: z
    .enum(['segment', 'campaign'])
    .describe('Whether the cached analytics belong to a segment or a campaign.'),
  resource_id: z
    .string()
    .describe('Stable identifier of the resource (segment_id or campaign_id).'),
  resource_name: z
    .string()
    .optional()
    .describe('Human-readable display name. Falls back to resource_id.'),
  generated_at: z
    .string()
    .optional()
    .describe('ISO 8601 timestamp of the cached analysis (from cache.generated_at).'),
  is_stale: z
    .boolean()
    .optional()
    .describe(
      'True when the underlying data has changed since the cache was ' +
        'generated (segment-only signal). Surfaces a warning banner.',
    ),
  chart_count: z
    .number()
    .optional()
    .describe('Number of cached charts. Surfaced in the dialog subtitle.'),
  member_count: z
    .number()
    .optional()
    .describe('Customer count at the time of the cached EDA (segment-only).'),
});

const selectOptionSchema = z.object({
  prompt: z.string().describe('Question shown above the options, e.g. "Which sender identity?"'),
  options: z
    .array(
      z.object({
        id: z.string().describe('Stable id returned in the response.'),
        label: z.string().describe('Short user-readable label.'),
        description: z
          .string()
          .optional()
          .describe('Optional sub-text under the label.'),
      }),
    )
    .describe(
      'Options the user can pick from. Fetch these from a backend tool (e.g. ' +
        'list_ses_identities_tool, list_segments_tool, list_email_templates_tool) ' +
        'before calling select_option.',
    ),
  multi_select: z
    .boolean()
    .optional()
    .describe('When true, the user can pick multiple options. Defaults to single-select.'),
  source: z
    .enum(['ses_identities', 'segments', 'templates', 'other'])
    .optional()
    .describe(
      'Hint for the UI to render a contextual icon and label. Use the ' +
        'matching value when the picker is for that resource type.',
    ),
});

export function HITLForms(): React.ReactElement {
  // Standalone editor entries: openForEdit() opens the lightbox without
  // going through the agent. Submit dispatches a structured chat message
  // so the orchestrator routes through the relevant specialist
  // (campaign management, customer segmentation).
  const editor = useCampaignEditor();
  const customerEditor = useCustomerEditor();

  // Wire the controllers' dispatch runners. Both effects run once per
  // agent change and share a single dispatch shape (visible message +
  // forwardedProps).
  const { agent } = useAgent({ agentId: 'default' });
  const { copilotkit } = useCopilotKit();
  useEffect(() => {
    campaignFormController.setRunner(async ({ visible, forwarded }) => {
      // Visible message lands in the chat thread (one short line). The
      // structured values travel via forwardedProps — invisible to the
      // user but read by state_context_builder on the server.
      agent.addMessage({
        id: crypto.randomUUID(),
        role: 'user',
        content: visible,
      });
      await copilotkit.runAgent({ agent, forwardedProps: forwarded });
    });
    return () => campaignFormController.setRunner(null);
  }, [agent, copilotkit]);

  useEffect(() => {
    customerFormController.setRunner(async ({ visible, forwarded }) => {
      agent.addMessage({
        id: crypto.randomUUID(),
        role: 'user',
        content: visible,
      });
      await copilotkit.runAgent({ agent, forwardedProps: forwarded });
    });
    return () => customerFormController.setRunner(null);
  }, [agent, copilotkit]);

  // Segment EDA: SegmentList opens detail → controller fires a
  // "Profile segment X" message at the agent. Same dispatch shape as
  // the form controllers above — visible chat line + structured
  // forwardedProps payload (segment_id + sql_query) the orchestrator
  // hands to analytics_expert.
  useEffect(() => {
    segmentEdaController.setRunner(async ({ visible, forwarded }) => {
      agent.addMessage({
        id: crypto.randomUUID(),
        role: 'user',
        content: visible,
      });
      await copilotkit.runAgent({ agent, forwardedProps: forwarded });
    });
    return () => segmentEdaController.setRunner(null);
  }, [agent, copilotkit]);

  // Per-campaign analytics: CampaignDetail's Analyze button →
  // controller fires "Analyze campaign X" at the agent. Same dispatch
  // shape as segmentEdaController.
  useEffect(() => {
    campaignAnalyticsController.setRunner(async ({ visible, forwarded }) => {
      agent.addMessage({
        id: crypto.randomUUID(),
        role: 'user',
        content: visible,
      });
      await copilotkit.runAgent({ agent, forwardedProps: forwarded });
    });
    return () => campaignAnalyticsController.setRunner(null);
  }, [agent, copilotkit]);

  useHumanInTheLoop({
    name: 'collect_customer_fields',
    description:
      'Collect or confirm customer profile fields via a structured form ' +
      'rendered inline in the chat. Use INSTEAD of asking field-by-field ' +
      'questions when creating or editing a customer. Pre-fill any values ' +
      "you already know. Returns a JSON object with the user's submitted " +
      'values; on cancel returns {cancelled: true}. The user may edit any ' +
      "field, so don't assume your prefill survives. Pass a one-sentence " +
      '`context` describing why you are asking.',
    parameters: collectCustomerFieldsSchema,
    render: CollectCustomerFieldsRender as never,
  });

  useHumanInTheLoop({
    name: 'collect_campaign_fields',
    description:
      'Collect or confirm campaign fields via a structured form rendered ' +
      'inline in the chat. Use INSTEAD of asking field-by-field questions. ' +
      'Pre-fill any values you already know. The form returns a JSON object ' +
      'with the submitted values; on cancel returns {cancelled: true}. The ' +
      "user may edit any field before submitting, so don't assume your prefill " +
      'survives unchanged. Pass a one-sentence `context` describing why ' +
      'you are asking (creating new vs editing existing).',
    parameters: collectCampaignFieldsSchema,
    render: CollectCampaignFieldsRender as never,
  });

  useHumanInTheLoop({
    name: 'confirm_campaign_launch',
    description:
      'Show the user a launch-confirmation dialog with optional summary, ' +
      'recipient count, and scheduled time. The user clicks Confirm or Reject. ' +
      'Returns {confirmed: true/false}. Use this INSTEAD of asking the user ' +
      "to type 'confirm' in chat — the dialog enforces an explicit click and " +
      'is the surface paired with the DynamoDB confirmation_status flag.',
    parameters: confirmCampaignLaunchSchema,
    render: ConfirmCampaignLaunchRender as never,
  });

  useHumanInTheLoop({
    name: 'confirm_segment_create',
    description:
      'Show the user a preview-and-confirm dialog before saving a new ' +
      'customer segment. Pass segment_name, sql_query (verbatim), ' +
      'member_count from the preview_count returned by the segmentation ' +
      'expert, and sample_customers (the preview_customers array, up to ' +
      '25 rows). The user clicks Save or Cancel; returns ' +
      '{confirmed: true|false}. REQUIRED before any segment commit — see ' +
      'SEGMENT CREATION FLOW. Do NOT enumerate the rows in chat; the ' +
      'dialog shows them.',
    parameters: confirmSegmentCreateSchema,
    render: ConfirmSegmentCreateRender as never,
  });

  useHumanInTheLoop({
    name: 'confirm_delete',
    description:
      'Show the user a Yes / No delete-confirmation dialog. MUST be called ' +
      'BEFORE routing any delete request to a specialist (delete customer / ' +
      'segment / campaign / template). The user clicks "Yes, delete" or ' +
      '"No, cancel". Returns {confirmed: true/false}. On confirmed=true, ' +
      'route to the matching specialist with the delete request; on ' +
      'confirmed=false, reply with one short sentence that the deletion ' +
      'was cancelled and stop. Pass resource_type, resource_id, and a ' +
      'resource_name when you have one so the dialog title reads naturally.',
    parameters: confirmDeleteSchema,
    render: ConfirmDeleteRender as never,
  });

  useHumanInTheLoop({
    name: 'confirm_view_or_refresh_analytics',
    description:
      'Show a 3-button dialog asking the user whether to view the cached ' +
      'analytics for a segment or campaign, run a fresh analysis, or ' +
      'cancel. Returns one of {action: "view"}, {action: "refresh"}, or ' +
      '{action: "cancel"} — there is NO free-text escape hatch. Call this ' +
      'when a get_*/find_*/list_* tool returned a row whose ' +
      '`eda_cache.has_cache=true` (segment) or ' +
      '`analytics_cache.has_cache=true` (campaign) AND the user intent is ' +
      'to view / show / open analytics. Skip when the cache is missing ' +
      '(go straight to analytics_expert) or when the user explicitly ' +
      'asked to "regenerate / refresh / re-run" (also straight to ' +
      'analytics_expert). On {action: "view"}: emit a nav_command with ' +
      "type=resource_type, action='focus', tab='analytics' and STOP — " +
      'the FE serves the cached charts. On {action: "refresh"}: route to ' +
      'analytics_expert as if there were no cache. On {action: "cancel"}: ' +
      'reply with one short sentence and stop.',
    parameters: confirmViewOrRefreshAnalyticsSchema,
    render: ConfirmViewOrRefreshRender as never,
  });

  useHumanInTheLoop({
    name: 'select_option',
    description:
      'Render a clickable list of options the user can pick from. Call ' +
      'this whenever you would ask the user a question AND have plausible ' +
      'answers to suggest — yes/no, this-or-that, "would you like me to…?", ' +
      'sender / segment / template picks, status filters. Generate the ' +
      'options yourself (typically 2-4) covering the likeliest answers; ' +
      'the form ALWAYS appends an "Other" free-text input so the user can ' +
      'answer differently. Skip this tool only when the question is truly ' +
      'open-ended with no recommendations possible (e.g. "What name should ' +
      'this campaign have?") or for pure pleasantries ("any other questions?"). ' +
      'For backend-fetched lists (verified senders, existing segments, ' +
      'templates) call the appropriate list_*_tool first, then pass the ' +
      'rows in `options`. Returns {selected: [string, ...]} on a normal ' +
      'pick, OR {selected: ["other"], other_text: "<typed value>"} when the ' +
      'user picked Other and typed a free-form answer (treat the free-form ' +
      'value as the user\'s authoritative answer). Returns {cancelled: true} ' +
      'on Cancel.',
    parameters: selectOptionSchema,
    render: SelectOptionRender as never,
  });

  // Render the standalone edit-button lightboxes at the root so they
  // overlay chat AND the dashboard. Closes by submitting (dispatches
  // chat message) or cancelling (no-op).
  return (
    <>
      {editor.open && (
        <CampaignFieldsForm
          source="edit-button"
          prefill={editor.prefill}
          contextLabel={editor.contextLabel}
          status="idle"
          onSubmit={(values) => {
            campaignFormController.submitFromEditor(values);
          }}
          onCancel={() => {
            campaignFormController.cancel();
          }}
        />
      )}
      {customerEditor.open && (
        <CustomerFieldsForm
          source="edit-button"
          prefill={customerEditor.prefill}
          contextLabel={customerEditor.contextLabel}
          status="idle"
          onSubmit={(values) => {
            customerFormController.submitFromEditor(values);
          }}
          onCancel={() => {
            customerFormController.cancel();
          }}
        />
      )}
    </>
  );
}
