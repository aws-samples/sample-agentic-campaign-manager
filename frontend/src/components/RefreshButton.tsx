import { RefreshCw } from 'lucide-react';
import { dashboardController } from '../agui/dashboardController';

/**
 * Inline refresh control for resource lists and detail views.
 *
 * Bumps `dashboardController.requestRefresh()` — the same signal that
 * `nav_command.refresh` from a specialist tool fires. Lists subscribe via
 * `useDashboard().refreshTick` and re-fetch when it changes; detail
 * views do the same and re-pull their single record.
 */
export function RefreshButton({
  title = 'Refresh',
  inline = true,
  onClick,
}: {
  title?: string;
  inline?: boolean;
  onClick?: () => void;
}) {
  const handle = () => {
    onClick?.();
    dashboardController.requestRefresh();
  };
  return (
    <button
      type="button"
      onClick={handle}
      title={title}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
        padding: '0.35rem 0.6rem',
        border: '1px solid #d1d5db',
        background: '#fff',
        color: '#0f172a',
        borderRadius: 6,
        fontSize: '0.78rem',
        cursor: 'pointer',
        marginLeft: inline ? 'auto' : 0,
      }}
    >
      <RefreshCw size={13} /> Refresh
    </button>
  );
}
