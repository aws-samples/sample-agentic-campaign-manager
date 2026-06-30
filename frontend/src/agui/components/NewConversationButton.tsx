/**
 * Top-bar action that wipes the persisted session id + message log and
 * reloads the page so the agent provider restarts cleanly.
 *
 * A reload is heavier than calling agent.setMessages([]) but cheaper to
 * reason about: AG-UI's HttpAgent caches request state, useHumanInTheLoop
 * registrations live in the provider — restarting the page resets them
 * all atomically.
 *
 * Styled to match the AuthGate header's transparent-on-dark idiom (next
 * to the Sign out button).
 */

import { useEffect, useState } from 'react';
import { Plus, X } from 'lucide-react';
import { clearSession } from '../sessionStore';

export function NewConversationButton() {
  const [open, setOpen] = useState(false);

  // Close on Escape so the modal feels native.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);

  return (
    <>
      <button
        type="button"
        title="Start a new conversation (clears chat history)"
        onClick={() => setOpen(true)}
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 6,
          padding: '3px 10px',
          borderRadius: 4,
          border: '1px solid rgba(255,255,255,0.3)',
          background: 'transparent',
          color: '#fff',
          cursor: 'pointer',
          fontSize: 12,
        }}
      >
        <Plus size={12} /> New conversation
      </button>
      {open && <ConfirmModal onCancel={() => setOpen(false)} onConfirm={() => {
        clearSession();
        window.location.reload();
      }} />}
    </>
  );
}

function ConfirmModal({
  onCancel,
  onConfirm,
}: {
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="new-conversation-title"
      onClick={onCancel}
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 1000,
        animation: 'newconv-fade 120ms ease-out',
      }}
    >
      <style>{`@keyframes newconv-fade { from { opacity: 0 } to { opacity: 1 } }`}</style>
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          width: 'min(92vw, 420px)',
          background: '#fff',
          color: '#0f172a',
          borderRadius: 10,
          padding: '20px 22px 18px',
          boxShadow: '0 20px 40px -12px rgba(15,23,42,0.35)',
          border: '1px solid #e2e8f0',
        }}
      >
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'flex-start',
            gap: 12,
          }}
        >
          <h2
            id="new-conversation-title"
            style={{ margin: 0, fontSize: 16, fontWeight: 600 }}
          >
            Start a new conversation?
          </h2>
          <button
            type="button"
            aria-label="Cancel"
            onClick={onCancel}
            style={{
              border: 'none',
              background: 'transparent',
              cursor: 'pointer',
              color: '#64748b',
              padding: 4,
              marginRight: -4,
              marginTop: -4,
              display: 'inline-flex',
            }}
          >
            <X size={16} />
          </button>
        </div>
        <p style={{ margin: '8px 0 18px', fontSize: 13, color: '#475569', lineHeight: 1.45 }}>
          The current chat history will be cleared. Open resources stay; only the conversation resets.
        </p>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button
            type="button"
            onClick={onCancel}
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              border: '1px solid #cbd5e1',
              background: '#fff',
              color: '#334155',
              fontSize: 13,
              cursor: 'pointer',
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            autoFocus
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              border: '1px solid #1976D2',
              background: '#1976D2',
              color: '#fff',
              fontSize: 13,
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            Start new
          </button>
        </div>
      </div>
    </div>
  );
}
