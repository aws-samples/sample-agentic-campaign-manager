/**
 * Generic resource picker (segments / templates) for the campaign form.
 * Same UX as SenderPicker but without the custom-domain branch:
 *   - fetches list on mount via REST
 *   - <select> with the verified resources
 *   - falls back to a plain text input when REST returns nothing or errors,
 *     so local dev / partial deploys stay usable
 *
 * Selection is optional at submit time (the campaign form only requires
 * name + sender). Hard-required validation happens at launch via the
 * campaign-management specialist.
 */

import { useEffect, useMemo, useState } from 'react';
import { getResourceManager } from '../../services/resourceManager';
import { hintStyle, inputStyle, labelStyle } from './FormCard';

export type PickerKind = 'segment' | 'template';

type Props = {
  kind: PickerKind;
  value?: string;
  onChange: (next: string) => void;
  disabled?: boolean;
};

type PickerOption = { id: string; label: string; sub?: string };

export function ResourcePicker({ kind, value, onChange, disabled }: Props) {
  const [options, setOptions] = useState<PickerOption[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const rm = getResourceManager();
        const rows: PickerOption[] = [];
        if (kind === 'segment') {
          const segments = await rm.listSegments(100);
          for (const s of segments) {
            const count =
              s.member_count ?? s.customer_count ?? null;
            rows.push({
              id: s.segment_id,
              label: s.name || s.segment_id,
              sub: count !== null ? `${count} members` : s.status ?? undefined,
            });
          }
        } else {
          const templates = await rm.listTemplates(100);
          for (const t of templates) {
            // After step 3, `template_id` is a stable ULID and is what
            // campaigns / KB / picker reference. The user-facing label
            // is `name`; we never surface the ULID in the dropdown.
            rows.push({
              id: t.template_id,
              label: t.name || t.template_id,
              sub: t.subject || undefined,
            });
          }
        }
        if (cancelled) return;
        setOptions(rows);
        setLoaded(true);
      } catch {
        if (cancelled) return;
        setLoadError(true);
        setLoaded(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [kind]);

  const selectionMatches = useMemo(
    () => (value ? options.some((o) => o.id === value) : true),
    [options, value],
  );

  const fieldLabel = kind === 'segment' ? 'Segment' : 'Email template';
  const placeholderHint =
    kind === 'segment' ? "Starts with 'seg…'." : 'Pick from the list — campaigns reference templates by id.';

  // Fallback path — REST didn't return anything (cold dev env, or the
  // user's tenant has no segments/templates yet). Plain text input lets
  // the user proceed; the agent will validate at launch time.
  if (loadError || (loaded && options.length === 0)) {
    return (
      <label style={{ display: 'block' }}>
        <span style={labelStyle}>{fieldLabel}</span>
        <input
          style={inputStyle}
          type="text"
          value={value ?? ''}
          onChange={(e) => onChange(e.target.value)}
          placeholder={kind === 'segment' ? 'seg_abc123' : 'welcome_email'}
          disabled={disabled}
        />
        <div style={hintStyle}>
          {loadError
            ? `Couldn't load ${fieldLabel.toLowerCase()}s — type the id manually.`
            : `No ${fieldLabel.toLowerCase()}s found yet.`}
        </div>
      </label>
    );
  }

  // If we have a value the user typed (e.g. agent prefilled it from chat
  // memory) but it doesn't match anything we loaded, show it as a custom
  // entry so the user knows we kept their input.
  const showCustomOption = !!value && !selectionMatches;

  return (
    <label style={{ display: 'block' }}>
      <span style={labelStyle}>{fieldLabel}</span>
      <select
        style={inputStyle}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled || !loaded}
      >
        <option value="">{loaded ? `(none — pick a ${fieldLabel.toLowerCase()})` : 'Loading…'}</option>
        {options.map((o) => (
          <option key={o.id} value={o.id}>
            {o.label}
            {o.sub ? ` — ${o.sub}` : ''}
          </option>
        ))}
        {showCustomOption && (
          <option value={value}>(custom: {value})</option>
        )}
      </select>
      <div style={hintStyle}>{placeholderHint}</div>
    </label>
  );
}
