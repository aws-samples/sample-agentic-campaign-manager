/**
 * Tiny floating button (bottom-right) that flips on verbose tool
 * timelines. Persists in localStorage so the choice carries across
 * reloads. Dev-only; no auth gate, but also not advertised in chat
 * UI — the entry point is intentionally subtle.
 *
 * Verbose mode adds:
 *   - Per-tool timestamp (HH:MM:SS.mmm) on each inner row.
 *   - Per-tool elapsed (ms between this call and the next, or the
 *     parent expert finishing).
 *   - Full JSON args (truncated to 200 chars) instead of "first scalar".
 */

import type { CSSProperties } from 'react';
import { setVerboseTools, useVerboseTools } from '../innerToolStore';

const button: CSSProperties = {
  position: 'fixed',
  bottom: 12,
  left: 12,
  zIndex: 1000,
  background: '#0f172a',
  color: '#e2e8f0',
  border: '1px solid #1e293b',
  borderRadius: 999,
  padding: '4px 10px',
  fontSize: 11,
  fontFamily:
    'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace',
  cursor: 'pointer',
  opacity: 0.65,
};

const buttonOn: CSSProperties = {
  ...button,
  background: '#1e40af',
  borderColor: '#1d4ed8',
  color: '#dbeafe',
  opacity: 1,
};

export function VerboseToolToggle(): React.ReactElement {
  const on = useVerboseTools();
  return (
    <button
      type="button"
      style={on ? buttonOn : button}
      onClick={() => setVerboseTools(!on)}
      title="Toggle verbose tool timeline (timestamps, elapsed, full args)"
    >
      verbose tools: {on ? 'on' : 'off'}
    </button>
  );
}
