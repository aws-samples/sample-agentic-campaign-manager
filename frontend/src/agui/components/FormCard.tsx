/**
 * Shared chrome for HITL forms: header (title + optional Expand), body
 * slot, footer (action row), and three frozen states (cancelled,
 * submitted, error). Same component renders inline-in-chat AND inside
 * the Lightbox — only the surrounding container changes.
 *
 * Style is intentionally close to AWSPricingAgent's HITL cards. Inline
 * styles (no CSS module) so the component is drop-in for ad-hoc renderers
 * the chat layer mounts.
 */

import type { CSSProperties, ReactNode } from 'react';

const card: CSSProperties = {
  background: '#fff',
  border: '1px solid #e2e8f0',
  borderRadius: 12,
  padding: '1rem 1.25rem',
  maxWidth: '100%',
  boxShadow: '0 1px 3px rgba(15, 23, 42, 0.06)',
  // Reset color/colorScheme inside the card so we're decoupled from the
  // chat panel's theme tokens (which set color: white in v2's default).
  color: '#0f172a',
  colorScheme: 'light',
};

const cardSubmitted: CSSProperties = {
  ...card,
  background: '#f0faf0',
  borderColor: '#a5d6a7',
};

const cardCancelled: CSSProperties = {
  ...card,
  background: '#fef2f2',
  borderColor: '#fecaca',
};

type Props = {
  title: string;
  subtitle?: string;
  emoji?: string;
  /** When provided, an Expand button appears next to the title. */
  onExpand?: () => void;
  /** Whether to render the inline border + background; pass `false` when
   *  the form already lives inside the Lightbox. */
  inline?: boolean;
  children: ReactNode;
  /** Action row (Submit / Cancel buttons). Rendered at the bottom. */
  footer?: ReactNode;
  status?: 'idle' | 'submitted' | 'cancelled';
  /** Frozen-state summary line; only used when status !== 'idle'. */
  finishedLine?: string;
};

export function FormCard({
  title,
  subtitle,
  emoji,
  onExpand,
  inline = true,
  children,
  footer,
  status = 'idle',
  finishedLine,
}: Props) {
  if (status === 'submitted') {
    return (
      <div style={cardSubmitted}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span aria-hidden style={{ color: '#2e7d32', fontWeight: 700 }}>✓</span>
          <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>{finishedLine ?? title}</span>
        </div>
      </div>
    );
  }
  if (status === 'cancelled') {
    return (
      <div style={cardCancelled}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span aria-hidden style={{ color: '#c62828', fontWeight: 700 }}>✗</span>
          <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>{finishedLine ?? `${title} cancelled`}</span>
        </div>
      </div>
    );
  }

  const containerStyle = inline ? card : { padding: '1rem 1.25rem' };

  return (
    <div style={containerStyle}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 12 }}>
        {emoji && <span style={{ fontSize: '1.4rem', lineHeight: 1 }}>{emoji}</span>}
        <div style={{ flex: 1 }}>
          <h2 style={{ margin: 0, fontSize: '1rem', fontWeight: 700 }}>{title}</h2>
          {subtitle && (
            <div style={{ fontSize: '0.78rem', color: '#64748b', marginTop: 2 }}>{subtitle}</div>
          )}
        </div>
        {onExpand && (
          <button
            type="button"
            onClick={onExpand}
            title="Expand to full screen"
            style={{
              padding: '4px 10px',
              borderRadius: 6,
              border: '1px solid #e2e8f0',
              background: '#f8fafc',
              cursor: 'pointer',
              fontSize: '0.78rem',
              color: '#475569',
              flexShrink: 0,
            }}
          >
            ⤢ Expand
          </button>
        )}
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>{children}</div>
      {footer && (
        <div
          style={{
            marginTop: 16,
            display: 'flex',
            justifyContent: 'flex-end',
            gap: '0.5rem',
            flexWrap: 'wrap',
          }}
        >
          {footer}
        </div>
      )}
    </div>
  );
}

// ── Shared field primitives ───────────────────────────────────────────

export const labelStyle: CSSProperties = {
  display: 'block',
  fontSize: '0.78rem',
  fontWeight: 600,
  color: '#475569',
  marginBottom: 4,
};

export const inputStyle: CSSProperties = {
  width: '100%',
  padding: '0.5rem 0.65rem',
  border: '1px solid #cbd5e1',
  borderRadius: 6,
  fontSize: '0.875rem',
  fontFamily: 'inherit',
  boxSizing: 'border-box',
  background: '#fff',
  // Explicit so we're not at the mercy of CopilotKit's parent theme tokens
  // (which set `color: white` for inputs and would render text invisible
  // against our white background).
  color: '#0f172a',
};

export const hintStyle: CSSProperties = {
  fontSize: '0.72rem',
  color: '#94a3b8',
  marginTop: 4,
};

export const primaryBtn: CSSProperties = {
  padding: '0.55rem 1.25rem',
  background: '#1976D2',
  color: '#fff',
  border: 'none',
  borderRadius: 8,
  cursor: 'pointer',
  fontSize: '0.85rem',
  fontWeight: 600,
};

export const secondaryBtn: CSSProperties = {
  padding: '0.55rem 1.25rem',
  background: '#e2e8f0',
  color: '#1e293b',
  border: 'none',
  borderRadius: 8,
  cursor: 'pointer',
  fontSize: '0.85rem',
  fontWeight: 500,
};

export const dangerBtn: CSSProperties = {
  ...primaryBtn,
  background: '#d32f2f',
};

export const successBtn: CSSProperties = {
  ...primaryBtn,
  background: '#2e7d32',
};
