/**
 * Generic option-picker HITL tool.
 *
 * The agent calls `select_option` with a prompt + a list of options it
 * has already fetched (typically by calling a backend tool first, e.g.
 * `list_ses_identities_tool` for sender pickers, list_segments_tool for
 * segments, list_email_templates_tool for templates). Renders a clean
 * checklist or radio list in chat — no typing, click-and-submit.
 *
 * Single tool covers every "pick one of these" need. Sub-categories
 * (sender/segment/template) are encoded in `source` for the UI to render
 * a contextual icon + label, NOT for the tool implementation to fetch
 * its own list (we want the agent in charge of which options exist).
 */

import { useState } from 'react';
import {
  FormCard,
  hintStyle,
  inputStyle,
  primaryBtn,
  secondaryBtn,
} from './FormCard';
import { Lightbox } from './Lightbox';

const OTHER_ID = 'other';

export type SelectOptionItem = {
  id: string;
  label: string;
  description?: string;
};

export type SelectOptionArgs = {
  prompt: string;
  options: SelectOptionItem[];
  multi_select?: boolean;
  source?: 'ses_identities' | 'segments' | 'templates' | 'other';
};

const SOURCE_META: Record<NonNullable<SelectOptionArgs['source']>, { emoji: string; label: string }> = {
  ses_identities: { emoji: '✉️', label: 'Sender identity' },
  segments: { emoji: '🎯', label: 'Segment' },
  templates: { emoji: '📧', label: 'Template' },
  other: { emoji: '☑️', label: 'Pick one' },
};

export function SelectOptionForm({
  args,
  status,
  onSubmit,
  onCancel,
}: {
  args: SelectOptionArgs;
  status: 'idle' | 'submitted' | 'cancelled';
  onSubmit: (selected: string[], otherText?: string) => void;
  onCancel: () => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [otherText, setOtherText] = useState('');
  const [expanded, setExpanded] = useState(false);
  const isFinalState = status !== 'idle';
  const meta = args.source ? SOURCE_META[args.source] : SOURCE_META.other;
  const multi = args.multi_select === true;
  const otherChecked = selected.includes(OTHER_ID);
  const otherTextRequired = otherChecked && otherText.trim().length === 0;
  const canSubmit = selected.length > 0 && !otherTextRequired;

  const toggle = (id: string) => {
    if (isFinalState) return;
    setSelected((prev) => {
      if (multi) {
        return prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id];
      }
      return prev[0] === id ? [] : [id];
    });
  };

  const submit = () => {
    if (isFinalState || !canSubmit) return;
    const text = otherChecked ? otherText.trim() : undefined;
    onSubmit(selected, text);
    setExpanded(false);
  };

  const cancel = () => {
    if (isFinalState) return;
    onCancel();
    setExpanded(false);
  };

  const lightboxOpen = expanded && !isFinalState;

  const renderRow = (id: string, label: string, description?: string, key?: string) => {
    const on = selected.includes(id);
    return (
      <button
        key={key ?? id}
        type="button"
        onClick={() => toggle(id)}
        disabled={isFinalState}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          textAlign: 'left',
          padding: '0.55rem 0.7rem',
          borderRadius: 8,
          border: `1px solid ${on ? '#1976D2' : '#e2e8f0'}`,
          background: on ? '#e3f2fd' : '#fff',
          color: '#0f172a',
          cursor: isFinalState ? 'default' : 'pointer',
          fontSize: '0.85rem',
          transition: 'background 0.12s, border-color 0.12s',
        }}
      >
        <input
          type={multi ? 'checkbox' : 'radio'}
          checked={on}
          readOnly
          style={{ accentColor: '#1976D2' }}
          tabIndex={-1}
        />
        <span style={{ flex: 1 }}>
          <div style={{ fontWeight: 500 }}>{label}</div>
          {description && (
            <div style={{ fontSize: '0.72rem', color: '#64748b', marginTop: 1 }}>
              {description}
            </div>
          )}
        </span>
      </button>
    );
  };

  const list = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {/* Index-suffixed keys — the agent occasionally emits duplicate
          option ids and React's "unique key" warning fires otherwise. */}
      {(args.options ?? []).map((opt, idx) =>
        renderRow(opt.id, opt.label, opt.description, `${opt.id}__${idx}`),
      )}
      {renderRow(OTHER_ID, 'Other', 'Type your own answer', OTHER_ID)}
      {otherChecked && (
        <input
          type="text"
          autoFocus
          value={otherText}
          onChange={(e) => setOtherText(e.target.value)}
          disabled={isFinalState}
          placeholder="Type your answer…"
          style={{
            ...inputStyle,
            marginTop: 4,
            borderColor: otherTextRequired ? '#dc2626' : inputStyle.borderColor,
          }}
        />
      )}
    </div>
  );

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
        {multi ? `Submit (${selected.length})` : 'Submit'}
      </button>
    </>
  );

  const finishedLine = (() => {
    if (status === 'cancelled') return 'Selection cancelled';
    const parts = selected.map((id) => (id === OTHER_ID ? `Other: ${otherText.trim()}` : id));
    return `Selected: ${parts.join(', ') || '(none)'}`;
  })();

  const cardEl = (
    <FormCard
      title={args.prompt}
      subtitle={multi ? `Pick one or more (${meta.label.toLowerCase()})` : meta.label}
      emoji={meta.emoji}
      onExpand={lightboxOpen || isFinalState ? undefined : () => setExpanded(true)}
      status={status}
      finishedLine={finishedLine}
      footer={lightboxOpen ? null : footer}
    >
      {lightboxOpen ? (
        <div style={hintStyle}>Selecting in expanded view…</div>
      ) : (
        list
      )}
    </FormCard>
  );

  return (
    <>
      {cardEl}
      <Lightbox open={lightboxOpen} onClose={cancel} ariaLabel={args.prompt}>
        <FormCard
          title={args.prompt}
          subtitle={multi ? `Pick one or more (${meta.label.toLowerCase()})` : meta.label}
          emoji={meta.emoji}
          inline={false}
          status="idle"
          footer={footer}
        >
          {list}
        </FormCard>
      </Lightbox>
    </>
  );
}
