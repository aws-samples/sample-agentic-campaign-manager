import { useEffect, useRef, useState } from 'react';
import { BarChart3, X } from 'lucide-react';

import { chartStore, useDashboardCharts, type ChartEntry } from '../agui/chartStore';
import { ChartCard } from '../agui/components/ChartCard';
import './ResourceList.css';

const GRID_GAP = 16;
const MIN_CARD_WIDTH = 420;

export function AnalyticsList() {
  // Only untagged charts — campaign analytics, dashboard overviews,
  // ad-hoc questions. Segment-EDA charts (source_kind='segment_eda')
  // render inside the segment's detail panel, not here.
  const charts = useDashboardCharts();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [cardWidth, setCardWidth] = useState(MIN_CARD_WIDTH);

  // Pick a card width that fits a 2-column grid when there's room,
  // 1-column otherwise. Recompute on resize so charts re-render at
  // sensible sizes when the chat panel is collapsed/widened.
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const compute = () => {
      const w = el.clientWidth;
      if (w <= 0) return;
      const cols = w >= MIN_CARD_WIDTH * 2 + GRID_GAP ? 2 : 1;
      const totalGap = (cols - 1) * GRID_GAP;
      const next = Math.floor((w - totalGap) / cols);
      setCardWidth(next > 0 ? next : MIN_CARD_WIDTH);
    };
    compute();
    const ro = new ResizeObserver(compute);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  if (charts.length === 0) {
    return (
      <div className="resource-list">
        <div
          className="empty-state"
          style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: 12,
            padding: '3rem 1rem',
            color: '#64748b',
            textAlign: 'center',
          }}
        >
          <BarChart3 size={36} />
          <div style={{ maxWidth: 560 }}>
            <strong>No analytics yet</strong>
            <p style={{ margin: '6px 0 0', fontSize: '0.85rem' }}>
              This tab is for <strong>cross-campaign</strong> and dashboard-style
              questions — e.g.{' '}
              <em>“pie chart of all campaigns by volume”</em>,{' '}
              <em>“bar chart of delivery rates desc”</em>, or{' '}
              <em>“breakdown of bounce types last 10 days”</em>. Charts appear here
              automatically.
            </p>
            <p style={{ margin: '8px 0 0', fontSize: '0.85rem' }}>
              For a single campaign, open it from the <strong>Campaigns</strong> tab
              and click <strong>Analyze campaign</strong> — those charts cache on
              the campaign's Analytics tab so they survive page reloads.
            </p>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="resource-list">
      <AnalyticsTabNotice />
      <div className="resource-filters" style={{ flexWrap: 'wrap' }}>
        <span className="result-count">
          {charts.length} chart{charts.length === 1 ? '' : 's'}
        </span>
        <button
          type="button"
          onClick={() => chartStore.clear()}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 4,
            border: '1px solid #cbd5e1',
            background: '#fff',
            color: '#475569',
            borderRadius: 6,
            padding: '4px 10px',
            fontSize: '0.78rem',
            cursor: 'pointer',
          }}
        >
          Clear all
        </button>
      </div>

      <div
        ref={containerRef}
        style={{
          display: 'grid',
          gridTemplateColumns: `repeat(auto-fill, minmax(${MIN_CARD_WIDTH}px, 1fr))`,
          gap: GRID_GAP,
          padding: '0.75rem 1rem 1.5rem',
          alignItems: 'start',
        }}
      >
        {charts.map((entry) => (
          <ChartCardWithDismiss key={entry.id} entry={entry} width={cardWidth} />
        ))}
      </div>
    </div>
  );
}

/** One-line reminder above the chart grid: this tab is the
 *  cross-campaign / dashboard surface, per-campaign analytics live on
 *  the campaign detail. Dismissable per session via localStorage so the
 *  hint stops showing once the user has read it once. */
function AnalyticsTabNotice() {
  const STORAGE_KEY = 'analyticsTabNoticeDismissed';
  const [dismissed, setDismissed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(STORAGE_KEY) === '1';
    } catch {
      return false;
    }
  });
  if (dismissed) return null;
  const dismiss = () => {
    try {
      localStorage.setItem(STORAGE_KEY, '1');
    } catch {
      // localStorage blocked — keep it dismissed for the session anyway.
    }
    setDismissed(true);
  };
  return (
    <div
      style={{
        margin: '0.75rem 1rem',
        padding: '8px 12px',
        background: '#eff6ff',
        border: '1px solid #bfdbfe',
        borderRadius: 6,
        color: '#1e3a8a',
        fontSize: '0.82rem',
        display: 'flex',
        alignItems: 'flex-start',
        gap: 8,
      }}
    >
      <BarChart3 size={16} style={{ flexShrink: 0, marginTop: 2 }} />
      <div style={{ flex: 1 }}>
        <strong>Cross-campaign analytics.</strong> Ask the agent things like{' '}
        <em>“pie chart of all campaigns by volume”</em> or{' '}
        <em>“delivery rates across campaigns”</em>. For a single campaign,
        open it on the <strong>Campaigns</strong> tab and click{' '}
        <strong>Analyze campaign</strong> — those charts persist there.
      </div>
      <button
        type="button"
        onClick={dismiss}
        title="Dismiss"
        style={{
          flexShrink: 0,
          background: 'transparent',
          border: 'none',
          color: '#1e3a8a',
          cursor: 'pointer',
          padding: 2,
          lineHeight: 0,
        }}
      >
        <X size={14} />
      </button>
    </div>
  );
}

function ChartCardWithDismiss({
  entry,
  width,
}: {
  entry: ChartEntry;
  width: number;
}) {
  // The ChartCard owns its internal padding; we wrap to add a remove
  // button without touching ChartCard's API.
  return (
    <div style={{ position: 'relative' }}>
      <button
        type="button"
        title="Remove chart"
        onClick={() => chartStore.remove(entry.id)}
        style={{
          position: 'absolute',
          top: 6,
          right: 6,
          zIndex: 1,
          border: '1px solid #e2e8f0',
          background: '#fff',
          borderRadius: 999,
          width: 22,
          height: 22,
          padding: 0,
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          cursor: 'pointer',
          color: '#64748b',
        }}
      >
        <X size={12} />
      </button>
      <ChartCard args={entry.args} width={width} height={280} />
    </div>
  );
}
