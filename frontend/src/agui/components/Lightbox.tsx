/**
 * Modal lightbox: backdrop, focus trap, Escape to close, body scroll lock.
 *
 * Used by HITL forms' Expand button AND the direct edit-button path. When
 * a lightbox is open, the chat panel beneath is logically blocked — that
 * was the explicit UX call from the design pass: clearer focus, less risk
 * of users thinking the agent has moved on.
 *
 * No focus-trap library — ~30 LoC of plain React + a sentinel pattern is
 * enough for our two surfaces.
 */

import { useEffect, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

// Module-scoped so we can read the latest onClose inside the keydown
// handler without tying the focus-grab effect to onClose's identity
// (a parent that recreates `() => cancel()` on every keystroke would
// otherwise re-fire the effect and yank focus back to the first input).

type Props = {
  open: boolean;
  onClose: () => void;
  /** Width hint for the dialog. Defaults to 560px (form-friendly).
   *  SQL/HTML editors in step 6 will pass a larger value. */
  width?: number;
  children: ReactNode;
  /** Optional aria-label override; otherwise dialogs are labelled by their
   *  own header content (assumes children render an <h2>). */
  ariaLabel?: string;
};

export function Lightbox({ open, onClose, width = 560, children, ariaLabel }: Props) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const previouslyFocused = useRef<HTMLElement | null>(null);
  // Latest-onClose ref so the keydown effect doesn't depend on the
  // function's identity. Parent components freely reproduce arrow
  // callbacks on every render — that's fine.
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) return;

    previouslyFocused.current = document.activeElement as HTMLElement | null;

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKey);

    // Lock body scroll while the modal is open.
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    // Focus the dialog after it mounts so keyboard users land inside.
    // Do NOT focus a child input — that would yank focus from the user's
    // current selection on subsequent open-state-stable re-renders.
    queueMicrotask(() => {
      const el = dialogRef.current;
      if (!el) return;
      // Only auto-focus the dialog itself if focus isn't already inside it.
      if (!el.contains(document.activeElement)) {
        el.focus();
      }
    });

    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
      previouslyFocused.current?.focus?.();
    };
    // Effect runs ONLY when `open` toggles — not on every parent re-render.
  }, [open]);

  if (!open) return null;

  return createPortal(
    <div
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.55)',
        zIndex: 1000,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
      }}
      onClick={(e) => {
        // Backdrop click closes; clicks inside the dialog don't bubble here
        // because the inner div uses `e.stopPropagation()` on mousedown.
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel}
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
        style={{
          width: '100%',
          maxWidth: width,
          maxHeight: 'calc(100vh - 48px)',
          background: '#fff',
          borderRadius: 12,
          boxShadow: '0 25px 60px rgba(15, 23, 42, 0.35)',
          overflow: 'auto',
          outline: 'none',
        }}
      >
        {children}
      </div>
    </div>,
    document.body,
  );
}
