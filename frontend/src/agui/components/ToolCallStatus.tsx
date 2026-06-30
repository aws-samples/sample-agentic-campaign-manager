/**
 * Inline tool-call card rendered for every tool the agent calls.
 *
 * Replaces CopilotKit's default tool-call rendering (raw JSON dump) with a
 * tight pill that shows: tool label, status icon, and a short summary of
 * what the tool is doing. One wildcard renderer covers all tools — both
 * frontend (open_resource, set_filter) and backend (campaign_management_expert,
 * etc.) — so future tools get the same treatment automatically.
 *
 * Styling intentionally minimal: matches the chat bubble surface, doesn't
 * compete with content. AWSPricingAgent's `display_pricing_results` render
 * is the spiritual ancestor.
 */

import { useState } from 'react';
import type { CSSProperties } from 'react';
import { ToolCallStatus } from '@copilotkit/core';
import { useInnerTools, useVerboseTools, type InnerToolCall } from '../innerToolStore';

// Names of orchestrator-level expert tools — only these get a nested
// timeline below their pill. Inner tools rendered via the timeline,
// not via their own ToolCallStatusCard.
const EXPERT_NAMES = new Set([
  'campaign_management_expert',
  'customer_segmentation_expert',
  'email_template_expert',
  'campaign_scheduling_expert',
  'analytics_expert',
]);

type RenderProps = {
  name: string;
  toolCallId: string;
} & (
  | { status: ToolCallStatus.InProgress; args: Record<string, unknown> | undefined; result: undefined }
  | { status: ToolCallStatus.Executing; args: Record<string, unknown>; result: undefined }
  | { status: ToolCallStatus.Complete; args: Record<string, unknown>; result: string }
);

const card: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'flex-start',
  gap: 8,
  padding: '6px 12px',
  // Borderless square corners give the wrapped pill room without the
  // pill-shape clipping. We keep a soft radius so it still reads as a
  // chip rather than a box.
  borderRadius: 12,
  fontSize: 13,
  lineHeight: 1.3,
  background: '#f1f5f9',
  border: '1px solid #e2e8f0',
  color: '#334155',
  margin: '4px 0',
  maxWidth: '100%',
};

const cardComplete: CSSProperties = {
  ...card,
  background: '#f0faf0',
  borderColor: '#a5d6a7',
  color: '#2e7d32',
};

const cardError: CSSProperties = {
  ...card,
  background: '#fef0f0',
  borderColor: '#ef5350',
  color: '#c62828',
};

const dot: CSSProperties = {
  width: 8,
  height: 8,
  borderRadius: '50%',
  background: '#94a3b8',
  flexShrink: 0,
  animation: 'tool-pulse 1.2s ease-in-out infinite',
};

const summary: CSSProperties = {
  // Wrap the pill text + break long unbroken tokens (URLs, IDs) the
  // same way the inner-tool rows do. Without this a long expert query
  // gets ellipsis-truncated and the user can't see what was sent.
  whiteSpace: 'normal',
  wordBreak: 'break-word',
  overflowWrap: 'anywhere',
  flex: '1 1 auto',
  minWidth: 0,
};

/**
 * Human-readable label per tool. Anything not listed falls through to the
 * tool's own name with underscores replaced — that covers backend specialist
 * tools (`campaign_management_expert` → `campaign management expert`)
 * without us listing every one.
 */
const TOOL_LABELS: Record<string, string> = {
  open_resource: 'Switching view',
  set_filter: 'Filtering',
  campaign_management_expert: 'Campaign manager',
  customer_segmentation_expert: 'Segmentation',
  email_template_expert: 'Templates',
  analytics_expert: 'Analytics',
  campaign_scheduling_expert: 'Scheduling',
};

function labelFor(name: string): string {
  return TOOL_LABELS[name] ?? name.replace(/_/g, ' ');
}

/**
 * One-line description of what a tool call is *doing* based on its args.
 * Tools we don't have a custom formatter for fall back to a JSON arg dump
 * trimmed to one line.
 */
function summarize(name: string, args: Record<string, unknown> | undefined): string {
  if (!args || Object.keys(args).length === 0) return '';
  if (name === 'open_resource') {
    const type = args.type as string | undefined;
    const id = args.id as string | undefined;
    if (!type) return '';
    return id ? `→ ${type} ${id}` : `→ ${type}s`;
  }
  if (name === 'set_filter') {
    const field = args.field as string | undefined;
    const value = args.value as string | undefined;
    if (!field) return '';
    if (!value) return `clear ${field}`;
    return `${field} = ${value}`;
  }
  // Generic backend tool — show the first scalar arg if there is one.
  // No length cap: the chat panel wraps long pill text via the `summary`
  // style below, so a full query/description shows instead of getting
  // ellipsised mid-sentence.
  const firstScalar = Object.entries(args).find(
    ([, v]) => typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean',
  );
  if (firstScalar) {
    const [k, v] = firstScalar;
    return `${k}: ${String(v)}`;
  }
  return '';
}

export function ToolCallStatusCard(props: RenderProps): React.ReactElement {
  const { name, status, args, toolCallId } = props;
  const label = labelFor(name);
  const detail = summarize(name, args);
  const isExpert = EXPERT_NAMES.has(name);
  const verbose = useVerboseTools();
  // useInnerTools is keyed on the parent expert's tool_use_id. For
  // non-expert tools it returns []; the timeline never renders.
  const inner = useInnerTools(isExpert ? toolCallId : undefined);
  const [expanded, setExpanded] = useState(false);

  // Auto-expand while the tool is still running so the user sees the
  // sequence form in real time. Once Complete, collapse to a summary
  // unless they manually expanded.
  const isRunning = status !== ToolCallStatus.Complete;
  const showTimeline = inner.length > 0 && (isRunning || expanded || verbose);

  let card_: CSSProperties = card;
  let icon: React.ReactNode = (
    <>
      <style>{`@keyframes tool-pulse { 0%,100% { opacity: 0.35; transform: scale(1); } 50% { opacity: 1; transform: scale(1.25); } }`}</style>
      <span style={dot} aria-hidden />
    </>
  );
  let isError = false;
  if (status === ToolCallStatus.Complete) {
    // Heuristic: tool handlers we ship return JSON like `{"ok":false,...}`
    // on failure; treat that as an error pill so the user notices.
    const result = (props as { result: string }).result;
    isError = typeof result === 'string' && /"ok"\s*:\s*false/.test(result);
    card_ = isError ? cardError : cardComplete;
    icon = <span aria-hidden>{isError ? '✗' : '✓'}</span>;
  }

  const pill = (
    <div style={card_}>
      {icon}
      <span style={summary}>
        <strong>{label}</strong>
        {detail ? `  ${detail}` : ''}
        {status === ToolCallStatus.InProgress && !detail ? '…' : ''}
      </span>
      {/*
        Click-to-expand chevron — only shown on completed expert pills
        with a recorded inner timeline. While the tool is still running
        the timeline is auto-expanded so we hide the chevron.
      */}
      {isExpert && status === ToolCallStatus.Complete && inner.length > 0 ? (
        <button
          type="button"
          onClick={() => setExpanded((e) => !e)}
          aria-label={expanded ? 'Hide tool timeline' : 'Show tool timeline'}
          style={chevronButton}
        >
          {expanded ? '▾' : `▸ ${inner.length}`}
        </button>
      ) : null}
    </div>
  );

  if (!showTimeline) return pill;

  return (
    <div style={withChildren}>
      {pill}
      <ul style={timeline} aria-label="Tools called by this expert">
        {inner.map((c) => (
          <InnerToolRow key={c.tool_use_id} call={c} verbose={verbose} />
        ))}
      </ul>
    </div>
  );
}

const chevronButton: CSSProperties = {
  background: 'transparent',
  border: 'none',
  color: 'inherit',
  cursor: 'pointer',
  padding: '0 4px',
  fontSize: 12,
  marginLeft: 'auto',
};

const withChildren: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  alignItems: 'flex-start',
  gap: 2,
};

const timeline: CSSProperties = {
  listStyle: 'none',
  padding: '4px 0 4px 14px',
  margin: 0,
  borderLeft: '2px solid #e2e8f0',
  marginLeft: 12,
  fontSize: 12,
  color: '#475569',
  lineHeight: 1.5,
};

const innerRow: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 6,
  alignItems: 'baseline',
};

const innerName: CSSProperties = {
  fontFamily:
    'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace',
  color: '#0f172a',
  flexShrink: 0,
};

const innerArgs: CSSProperties = {
  color: '#64748b',
  // Wrap long content + break inside long unbroken tokens (URLs, JSON
  // blobs in verbose mode) so a single arg can't push the row's
  // overflow past the chat panel.
  whiteSpace: 'normal',
  wordBreak: 'break-word',
  overflowWrap: 'anywhere',
  flex: '1 1 auto',
  minWidth: 0,
};

const innerMeta: CSSProperties = {
  color: '#94a3b8',
  fontSize: 11,
  flexShrink: 0,
};

// Verbose-mode args. Pre block so multi-line JSON / SQL keep
// indentation; soft-wrap so a long line wraps inside the chat panel
// instead of horizontally scrolling.
const innerArgsBlock: CSSProperties = {
  flex: '1 0 100%',
  margin: '4px 0 0',
  padding: '6px 8px',
  background: '#f8fafc',
  border: '1px solid #e2e8f0',
  borderRadius: 4,
  fontFamily:
    'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace',
  fontSize: 11,
  lineHeight: 1.4,
  color: '#0f172a',
  whiteSpace: 'pre-wrap',
  wordBreak: 'break-word',
  overflowWrap: 'anywhere',
  maxHeight: 280,
  overflow: 'auto',
};

function InnerToolRow({ call, verbose }: { call: InnerToolCall; verbose: boolean }) {
  // Default: first scalar input, hard-capped short so the row stays
  // tight. Verbose: full pretty-printed JSON in a <pre> so SQL queries
  // and other big args read like code. Cap at 32 KB just to keep a
  // runaway agent payload from blowing up the layout — well past any
  // realistic tool input.
  const elapsedMs = call.endedAt !== undefined ? call.endedAt - call.startedAt : undefined;
  if (verbose) {
    const json = JSON.stringify(call.input, null, 2).slice(0, 32_000);
    return (
      <li style={innerRow}>
        <span style={innerName}>{call.name}</span>
        <span style={innerMeta}>
          {fmtClock(call.startedAt)}
          {elapsedMs !== undefined ? `  ${elapsedMs}ms` : ''}
        </span>
        <pre style={innerArgsBlock}>{json}</pre>
      </li>
    );
  }
  const argsLabel = firstScalarSummary(call.input);
  return (
    <li style={innerRow}>
      <span style={innerName}>{call.name}</span>
      {argsLabel ? <span style={innerArgs}>{argsLabel}</span> : null}
    </li>
  );
}

function firstScalarSummary(input: Record<string, unknown> | undefined): string {
  if (!input) return '';
  const entry = Object.entries(input).find(
    ([, v]) => typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean',
  );
  if (!entry) return '';
  const [k, v] = entry;
  return `${k}: ${String(v).slice(0, 60)}`;
}

function fmtClock(ts: number): string {
  const d = new Date(ts);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${String(
    d.getMilliseconds(),
  ).padStart(3, '0')}`;
}
