/**
 * Sender-identity picker. Replaces the free-text sender field on the
 * campaign form.
 *
 * Behavior:
 *   - Fetches verified emails + verified domains from /identities on mount.
 *   - Renders a <select> with all verified emails as the primary picks.
 *   - Adds one "Custom address @<domain>" entry per verified domain.
 *     Choosing one of these reveals a text input where the user types the
 *     local-part (e.g. "marketing"); we concat to "marketing@<domain>"
 *     so the submitted value is a fully verified-by-domain address.
 *   - Falls back to a plain text input if /identities returns nothing or
 *     errors out (e.g. local dev with REST not deployed).
 *
 * Validation runs client-side against the fetched identity set so the
 * agent never sees an unverified sender — the round-trip back to chat
 * for "your sender isn't verified" doesn't happen.
 */

import { useEffect, useMemo, useState } from 'react';
import { getResourceManager } from '../../services/resourceManager';
import { hintStyle, inputStyle, labelStyle } from './FormCard';

const CUSTOM_PREFIX = '__custom__:';

type Props = {
  value?: string;
  onChange: (next: string) => void;
  disabled?: boolean;
  /** When true, the field shows an asterisk and reports invalidity. */
  required?: boolean;
};

export function SenderPicker({ value, onChange, disabled, required }: Props) {
  const [emails, setEmails] = useState<string[]>([]);
  const [domains, setDomains] = useState<string[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState(false);

  // Local-part typed by the user when picking "Custom @domain". Stored
  // separately so picking a different domain mid-edit doesn't lose it.
  const [customDomain, setCustomDomain] = useState<string | null>(null);
  const [customLocalPart, setCustomLocalPart] = useState('');

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const result = await getResourceManager().listIdentities();
        if (cancelled) return;
        setEmails(result.emails);
        setDomains(result.domains);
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
  }, []);

  // Determine the current select option. If `value` matches a verified
  // email, that's the selection. Otherwise, look for a verified domain
  // whose suffix matches → "Custom @domain". Otherwise treat as no
  // selection (or the user typed something invalid via prefill).
  const selection = useMemo(() => {
    if (!value) return '';
    if (emails.includes(value)) return value;
    const domain = domains.find((d) => value.endsWith(`@${d}`));
    if (domain) return `${CUSTOM_PREFIX}${domain}`;
    return '';
  }, [value, emails, domains]);

  // Pre-populate the custom local-part when prefilled value uses a domain.
  useEffect(() => {
    if (!value) return;
    const domain = domains.find((d) => value.endsWith(`@${d}`));
    if (domain && !emails.includes(value)) {
      setCustomDomain(domain);
      setCustomLocalPart(value.slice(0, value.length - domain.length - 1));
    }
  }, [value, emails, domains]);

  const handleSelect = (next: string) => {
    if (next === '') {
      onChange('');
      setCustomDomain(null);
      return;
    }
    if (next.startsWith(CUSTOM_PREFIX)) {
      const domain = next.slice(CUSTOM_PREFIX.length);
      setCustomDomain(domain);
      // Push the partial value up so submit-blocking sees it as empty
      // until the user types a local-part.
      const local = customLocalPart.trim();
      onChange(local ? `${local}@${domain}` : '');
      return;
    }
    setCustomDomain(null);
    onChange(next);
  };

  const handleLocalPartChange = (text: string) => {
    setCustomLocalPart(text);
    if (!customDomain) return;
    const trimmed = text.trim();
    onChange(trimmed ? `${trimmed}@${customDomain}` : '');
  };

  // Fallback: REST didn't load — render a plain text input so the user
  // can still proceed (e.g. local dev without the deployed API).
  if (loadError || (loaded && emails.length === 0 && domains.length === 0)) {
    return (
      <label style={{ display: 'block' }}>
        <span style={labelStyle}>
          Sender (verified SES identity){required && <span style={{ color: '#dc2626', marginLeft: 4 }}>*</span>}
        </span>
        <input
          style={inputStyle}
          type="email"
          value={value ?? ''}
          onChange={(e) => onChange(e.target.value)}
          placeholder="marketing@yourdomain.com"
          disabled={disabled}
        />
        <div style={hintStyle}>
          {loadError
            ? "Couldn't load verified senders — type the address manually."
            : 'No verified senders found. Type any verified address.'}
        </div>
      </label>
    );
  }

  return (
    <label style={{ display: 'block' }}>
      <span style={labelStyle}>
        Sender (verified SES identity){required && <span style={{ color: '#dc2626', marginLeft: 4 }}>*</span>}
      </span>
      <select
        style={inputStyle}
        value={selection}
        onChange={(e) => handleSelect(e.target.value)}
        disabled={disabled || !loaded}
      >
        <option value="">{loaded ? 'Select a verified sender…' : 'Loading…'}</option>
        {emails.length > 0 && (
          <optgroup label="Verified emails">
            {emails.map((email) => (
              <option key={email} value={email}>
                {email}
              </option>
            ))}
          </optgroup>
        )}
        {domains.length > 0 && (
          <optgroup label="Verified domains (use any address)">
            {domains.map((d) => (
              <option key={d} value={`${CUSTOM_PREFIX}${d}`}>
                Custom address @{d}
              </option>
            ))}
          </optgroup>
        )}
      </select>
      {customDomain && (
        <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 6 }}>
          <input
            style={{ ...inputStyle, flex: 1 }}
            type="text"
            value={customLocalPart}
            onChange={(e) => handleLocalPartChange(e.target.value)}
            placeholder="local-part"
            disabled={disabled}
          />
          <span style={{ color: '#64748b', fontSize: '0.85rem' }}>@{customDomain}</span>
        </div>
      )}
      <div style={hintStyle}>
        Pick a verified address or build one under a verified domain — both work.
      </div>
    </label>
  );
}
