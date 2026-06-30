import { useState, useEffect, useRef, type CSSProperties } from 'react';
import { Users, Calendar, Database, RefreshCw, BarChart3, X, Activity } from 'lucide-react';
import { getResourceManager, type SegmentEdaCache } from '../services/resourceManager';
import { dashboardController, useDashboard } from '../agui/dashboardController';
import { segmentEdaController } from '../agui/segmentEdaController';
import { useAppState } from '../agui/state';
import { chartStore, useChartsFor } from '../agui/chartStore';
import { ChartCard } from '../agui/components/ChartCard';
import { RefreshButton } from './RefreshButton';
import type { Segment } from '../types';
import './ResourceList.css';
import { formatInt } from '../utils/format';
import type { ChartArgs } from '../agui/components/chartTypes';

type SegmentDetailTab = 'info' | 'analytics';

/** End-of-EDA-turn cache write. Only fires when the chart store grew
 *  during this turn — otherwise the agent ran for some other intent
 *  and we shouldn't overwrite the existing cache.
 *
 *  Why this lives in the FE: the agent already streamed every
 *  chart_args.values payload via render_chart, so the chart store
 *  has the complete cache content by the time the run ends. Asking
 *  the LLM to re-emit those same values at end-of-turn for a backend
 *  cache_segment_eda tool call costs ~10-15s of pure output-token
 *  latency on the user's hot path. The agent only writes summary_text
 *  (via set_eda_summary) — the FE's PUT preserves it. */
async function writeCacheIfNeeded(
  segment: Segment,
  chartCountAtRunStart: number,
): Promise<void> {
  const segmentId = segment.segment_id;
  const liveCharts = chartStore
    .getSnapshot()
    .filter(
      (e) => e.args.source_kind === 'segment_eda' && e.args.source_id === segmentId,
    )
    // Stable order by emit sequence so the cached chart_args render
    // in the same order on a subsequent open.
    .slice()
    .sort((a, b) => a.seq - b.seq)
    .map((e) => e.args);

  if (liveCharts.length === 0 || liveCharts.length === chartCountAtRunStart) {
    return;
  }

  // breakdowns: rows keyed by x_field (or chart title fallback) so the
  // cached payload is portable — a future renderer that wants the raw
  // dimension rows doesn't have to dig back through chart_args.
  const breakdowns: Record<string, Array<Record<string, unknown>>> = {};
  for (const args of liveCharts) {
    const key = args.x_field || args.title;
    if (!key) continue;
    breakdowns[key] = (args.values as Array<Record<string, unknown>>) ?? [];
  }

  await getResourceManager().putSegmentEda(segmentId, {
    breakdowns,
    chart_args: liveCharts,
    last_membership_change_at_eda: segment.last_membership_change ?? null,
    member_count_at_eda: segment.member_count ?? segment.customer_count ?? null,
  });
}

export function SegmentList() {
  const [segments, setSegments] = useState<Segment[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedSegment, setSelectedSegment] = useState<Segment | null>(null);
  // Pending tab to land on once the detail opens. Set when a focus
  // nav_command carries `tab='analytics'`; consumed by SegmentDetail
  // on mount and cleared by dashboardController.consumeFocus().
  const [pendingTab, setPendingTab] = useState<SegmentDetailTab | null>(null);
  const [showDeleted, setShowDeleted] = useState(false);
  const { focusedId, focusedTab, refreshTick, backToListTick } = useDashboard();

  // nav_command{action:'list'} closes any open segment detail.
  useEffect(() => {
    if (backToListTick === 0) return;
    setSelectedSegment(null);
  }, [backToListTick]);

  useEffect(() => {
    loadSegments();
  }, [refreshTick]);

  // Detail-view refresh: refetch the selected segment by id.
  useEffect(() => {
    if (!selectedSegment || refreshTick === 0) return;
    let cancelled = false;
    getResourceManager()
      .getSegment(selectedSegment.segment_id)
      .then((fresh) => {
        if (!cancelled && fresh) setSelectedSegment(fresh);
      });
    return () => { cancelled = true; };
  }, [refreshTick]);

  // Agent-driven focus: when nav_command{type:segment, action:focus, id}
  // fires. Re-targets even if a different segment's detail is already
  // open. Falls back to getSegment(id) when not in the loaded list.
  // If the command also carried `tab='analytics'`, stash it so
  // SegmentDetail mounts on the analytics tab.
  useEffect(() => {
    if (!focusedId) return;
    const tabIntent: SegmentDetailTab | null =
      focusedTab === 'analytics' ? 'analytics' : focusedTab === 'info' ? 'info' : null;
    if (
      selectedSegment &&
      (selectedSegment.segment_id === focusedId || selectedSegment.name === focusedId)
    ) {
      if (tabIntent) setPendingTab(tabIntent);
      dashboardController.consumeFocus();
      return;
    }
    const inList = segments.find(
      (s) => s.segment_id === focusedId || s.name === focusedId,
    );
    if (inList) {
      if (tabIntent) setPendingTab(tabIntent);
      dashboardController.consumeFocus();
      setSelectedSegment(inList);
      return;
    }
    let cancelled = false;
    getResourceManager()
      .getSegment(focusedId)
      .then((fetched) => {
        if (cancelled || !fetched) return;
        if (tabIntent) setPendingTab(tabIntent);
        dashboardController.consumeFocus();
        setSelectedSegment(fetched);
      });
    return () => {
      cancelled = true;
    };
  }, [focusedId, focusedTab, segments, selectedSegment]);

  const loadSegments = async () => {
    setLoading(true);
    try {
      const manager = getResourceManager();
      const data = await manager.listSegments(100);
      setSegments(data);
    } catch (error) {
      console.error('Failed to load segments:', error);
    } finally {
      setLoading(false);
    }
  };

  if (loading) {
    return <div className="loading">Loading segments...</div>;
  }

  if (selectedSegment) {
    return (
      <SegmentDetail
        segment={selectedSegment}
        initialTab={pendingTab ?? undefined}
        onBack={() => {
          setSelectedSegment(null);
          setPendingTab(null);
        }}
        onTabConsumed={() => setPendingTab(null)}
      />
    );
  }

  // Filter segments based on showDeleted toggle
  const filteredSegments = segments.filter(segment => 
    showDeleted ? true : segment.status !== 'deleted'
  );

  return (
    <div className="resource-list">
      <div className="resource-filters">
        <span className="result-count">{filteredSegments.length} segments</span>
        <label className="filter-toggle">
          <input
            type="checkbox"
            checked={showDeleted}
            onChange={(e) => setShowDeleted(e.target.checked)}
          />
          <span>Show deleted</span>
        </label>
        <RefreshButton title="Refresh segments" />
      </div>

      {filteredSegments.length === 0 ? (
        <div className="empty-state">No segments found</div>
      ) : (
        <div className="resource-grid">
          {filteredSegments.map((segment) => (
            <div
              key={segment.segment_id}
              className="resource-card"
              onClick={() => setSelectedSegment(segment)}
            >
              <div className="resource-card-header">
                <h3>{segment.name}</h3>
              </div>
              
              {segment.description && (
                <p className="resource-description">{segment.description}</p>
              )}

              <div className="resource-meta">
                {(segment.member_count !== undefined || segment.customer_count !== undefined) && (
                  <div className="meta-item">
                    <Users size={14} />
                    <span>{formatInt(segment.member_count ?? segment.customer_count ?? 0)} customers</span>
                  </div>
                )}
                <div className="meta-item">
                  <Calendar size={14} />
                  <span>{new Date(segment.created_date || segment.created_at || '').toLocaleDateString()}</span>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function SegmentDetail({
  segment,
  initialTab,
  onBack,
  onTabConsumed,
}: {
  segment: Segment;
  initialTab: SegmentDetailTab | undefined;
  onBack: () => void;
  onTabConsumed: () => void;
}) {
  const { isRunning } = useAppState();
  const [activeTab, setActiveTab] = useState<SegmentDetailTab>(initialTab ?? 'info');

  // Adopt a new initialTab (an agent-driven focus to a different tab
  // while the same segment is already open). The list clears the
  // pending tab via onTabConsumed once we adopt it. Guard against
  // undefined: when no tab is pending we leave activeTab alone instead
  // of forcing it back to 'info' — the same prop-loop fix as
  // CampaignDetail.
  useEffect(() => {
    if (!initialTab) return;
    setActiveTab(initialTab);
    onTabConsumed();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialTab]);

  // Cached EDA payload, if any. Loaded on mount and re-loaded each
  // time the agent finishes a turn (a successful run writes the cache;
  // re-fetching surfaces it without a manual refresh).
  const [cache, setCache] = useState<SegmentEdaCache | null>(null);
  const [cacheLoaded, setCacheLoaded] = useState(false);
  const wasRunningRef = useRef(false);
  // Snapshot of segment_eda chart count at run-start. We only PUT the
  // cache when the count grew during the run — otherwise the run was
  // for an unrelated intent (e.g. user typed "list campaigns" while
  // looking at a segment) and re-writing existing charts would just
  // bump generated_at for no reason.
  const chartCountAtRunStartRef = useRef(0);

  const segmentId = segment.segment_id;

  // Auto-flip to the Analytics tab when a segment_eda chart for THIS
  // segment arrives DURING a live run — covers chat-driven "analyze
  // this segment" intents where the user typed in chat instead of
  // clicking the button. Gated on `isRunning` so cache hydration on a
  // cold open (which adds charts to the store while !isRunning) doesn't
  // yank the user off the Info tab.
  const edaChartCount = useChartsFor('segment_eda', segmentId).length;
  const lastChartCountRef = useRef(edaChartCount);
  useEffect(() => {
    if (
      isRunning &&
      edaChartCount > lastChartCountRef.current &&
      activeTab !== 'analytics'
    ) {
      setActiveTab('analytics');
    }
    lastChartCountRef.current = edaChartCount;
  }, [edaChartCount, activeTab, isRunning]);

  const loadCache = async () => {
    const c = await getResourceManager().getSegmentEda(segmentId);
    setCache(c);
    setCacheLoaded(true);
  };

  // Initial load + segment switch.
  useEffect(() => {
    setCacheLoaded(false);
    setCache(null);
    void loadCache();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [segmentId]);

  // Run-lifecycle handler: track chart count at run start, then on
  // run-end, PUT the cache iff this turn emitted segment_eda charts
  // for this segment, then re-load the cache row so the view reflects
  // the agent's set_eda_summary write.
  useEffect(() => {
    if (isRunning && !wasRunningRef.current) {
      chartCountAtRunStartRef.current = chartStore
        .getSnapshot()
        .filter(
          (e) => e.args.source_kind === 'segment_eda' && e.args.source_id === segmentId,
        ).length;
    }
    if (wasRunningRef.current && !isRunning) {
      void writeCacheIfNeeded(segment, chartCountAtRunStartRef.current).then(loadCache);
    }
    wasRunningRef.current = isRunning;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRunning]);

  // Hydrate the chart store with the cached chart_args so the panel
  // shows the cached profile instantly. Cold-open only: if the live
  // store already has segment_eda charts for this id, leave it alone.
  // The live store is always the most-recent truth — either the agent
  // just emitted it (mid- or post-run) or the user explicitly cleared
  // it via Regenerate. Cache hydration fights both of those.
  //
  // Without this guard the post-run loadCache() race would clobber the
  // 4 charts the agent just emitted with whatever the (eventually-
  // consistent) DDB GET happened to return — which can be a stale prior
  // row with fewer charts.
  useEffect(() => {
    if (!cacheLoaded || isRunning) return;
    const cachedCharts = cache?.chart_args;
    if (!Array.isArray(cachedCharts) || cachedCharts.length === 0) return;
    const liveCount = chartStore
      .getSnapshot()
      .filter(
        (e) => e.args.source_kind === 'segment_eda' && e.args.source_id === segmentId,
      ).length;
    if (liveCount > 0) return;
    cachedCharts.forEach((args) => {
      chartStore.add({
        ...args,
        source_kind: 'segment_eda',
        source_id: segmentId,
      });
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cache, cacheLoaded, isRunning, segmentId]);

  const dispatchEda = (forceRefresh: boolean) => {
    if (isRunning) return;
    if (forceRefresh) {
      // Clear the store so the user sees the new run accumulate from
      // scratch instead of mixing with the prior cached charts. Also
      // drop the local cache so the cold-open hydration effect (which
      // re-fires on every render while liveCount==0) doesn't repopulate
      // the store from the stale cache between this clear and the
      // first new chart arriving.
      chartStore.clear('segment_eda', segmentId);
      setCache(null);
    }
    void segmentEdaController.dispatch({
      segment_id: segmentId,
      name: segment.name,
      sql_query: segment.sql_query,
      member_count: segment.member_count ?? segment.customer_count,
      force_refresh: forceRefresh,
    });
  };

  const onClearCache = async () => {
    if (isRunning) return;
    chartStore.clear('segment_eda', segmentId);
    setCache(null);
    await getResourceManager().clearSegmentEda(segmentId);
  };

  // Manual "Refresh now" — POSTs /segments/{id}/refresh which async-
  // invokes the same Lambda the hourly scheduler hits. The membership
  // diff lands in DDB ~5–30s later; the panel will reflect it on next
  // open via the last_membership_change staleness check. We debounce
  // the button locally so a user clicking spam doesn't enqueue 50
  // refreshes against the same segment.
  //
  // Also bumps dashboardController.requestRefresh() so the panel
  // re-fetches the segment row right away — this surfaces any
  // metadata edits the agent made in chat without forcing the user
  // to close + reopen the panel. The membership write lands a few
  // seconds later; refreshing again or waiting for the next agent
  // nav-command picks it up.
  const [refreshDisabledUntil, setRefreshDisabledUntil] = useState(0);
  const [refreshToast, setRefreshToast] = useState<string | null>(null);
  const refreshIsCoolingDown = Date.now() < refreshDisabledUntil;
  const onRefreshNow = async () => {
    if (refreshIsCoolingDown) return;
    setRefreshDisabledUntil(Date.now() + 30_000);
    dashboardController.requestRefresh();
    const ok = await getResourceManager().refreshSegment(segmentId);
    setRefreshToast(
      ok
        ? 'Refresh queued — this segment will update within ~30s.'
        : 'Failed to queue refresh. Try again in a moment.',
    );
    setTimeout(() => setRefreshToast(null), 6000);
  };

  const hasCache = !!cache;
  const isStale = !!cache?.is_stale;
  const generatedLabel = cache?.generated_at
    ? formatRelativeTime(cache.generated_at)
    : null;

  return (
    <div className="resource-detail">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.75rem' }}>
        <button onClick={onBack} className="back-button" style={{ marginBottom: 0 }}>← Back to list</button>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <button
            type="button"
            onClick={onRefreshNow}
            disabled={refreshIsCoolingDown}
            title={
              refreshIsCoolingDown
                ? 'Wait a moment before refreshing again'
                : 'Re-evaluate this segment against the latest customer data'
            }
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              border: '1px solid #cbd5e1',
              background: refreshIsCoolingDown ? '#f1f5f9' : '#fff',
              color: refreshIsCoolingDown ? '#94a3b8' : '#475569',
              borderRadius: 6,
              padding: '4px 10px',
              fontSize: '0.78rem',
              cursor: refreshIsCoolingDown ? 'not-allowed' : 'pointer',
            }}
          >
            <RefreshCw size={14} />
            Refresh now
          </button>
        </div>
      </div>

      {segment.refresh_error ? (
        <div
          style={{
            marginBottom: '0.75rem',
            padding: '0.5rem 0.75rem',
            border: '1px solid #fcd34d',
            background: '#fffbeb',
            borderRadius: 6,
            color: '#92400e',
            fontSize: '0.82rem',
          }}
        >
          <strong>This segment hasn't refreshed</strong>
          {segment.refresh_error_at ? ` since ${formatRelativeTime(segment.refresh_error_at)}` : ''}.
          {' '}Its query may reference removed columns. Edit the SQL and the next refresh will retry.
        </div>
      ) : null}

      {refreshToast ? (
        <div
          style={{
            marginBottom: '0.75rem',
            padding: '0.5rem 0.75rem',
            border: '1px solid #cbd5e1',
            background: '#f8fafc',
            borderRadius: 6,
            color: '#475569',
            fontSize: '0.82rem',
          }}
        >
          {refreshToast}
        </div>
      ) : null}

      <div className="detail-header">
        <h2>{segment.name}</h2>
      </div>

      <SegmentDetailTabs activeTab={activeTab} onChange={setActiveTab} />

      {activeTab === 'analytics' ? (
        <SegmentAnalyticsPanel
          segment={segment}
          cache={cache}
          cacheLoaded={cacheLoaded}
          isRunning={isRunning}
          isStale={isStale}
          hasCache={hasCache}
          generatedLabel={generatedLabel}
          onAnalyze={() => dispatchEda(false)}
          onRegenerate={() => dispatchEda(true)}
          onClearCache={onClearCache}
        />
      ) : (
        <SegmentInfoPanel segment={segment} />
      )}

    </div>
  );
}

function SegmentDetailTabs({
  activeTab,
  onChange,
}: {
  activeTab: SegmentDetailTab;
  onChange: (next: SegmentDetailTab) => void;
}) {
  // Same visual language as CampaignDetailTabs — keep them in sync.
  const tabs: { key: SegmentDetailTab; label: string; icon: JSX.Element }[] = [
    { key: 'info', label: 'Info', icon: <Activity size={14} /> },
    { key: 'analytics', label: 'Analytics', icon: <BarChart3 size={14} /> },
  ];
  return (
    <div
      role="tablist"
      style={{
        display: 'inline-flex',
        gap: 4,
        marginBottom: '0.75rem',
        borderBottom: '1px solid #e2e8f0',
      }}
    >
      {tabs.map((t) => {
        const active = activeTab === t.key;
        return (
          <button
            key={t.key}
            role="tab"
            aria-selected={active}
            type="button"
            onClick={() => onChange(t.key)}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              padding: '6px 14px',
              border: 'none',
              borderBottom: active ? '2px solid #1976D2' : '2px solid transparent',
              background: 'transparent',
              color: active ? '#1976D2' : '#475569',
              cursor: 'pointer',
              fontSize: '0.85rem',
              fontWeight: active ? 600 : 500,
            }}
          >
            {t.icon}
            {t.label}
          </button>
        );
      })}
    </div>
  );
}

function SegmentInfoPanel({ segment }: { segment: Segment }) {
  return (
    <>
      <div className="detail-section">
        <h3>Basic Information</h3>
        <div className="detail-grid">
          <div className="detail-item">
            <label>Segment ID</label>
            <span>{segment.segment_id}</span>
          </div>
          <div className="detail-item">
            <label>Customer Count</label>
            <span>{formatInt(segment.member_count ?? segment.customer_count ?? 0)}</span>
          </div>
          <div className="detail-item">
            <label>Created</label>
            <span>{new Date(segment.created_date || segment.created_at || '').toLocaleString()}</span>
          </div>
          <div className="detail-item">
            <label>Updated</label>
            <span>{new Date(segment.updated_date || segment.updated_at || '').toLocaleString()}</span>
          </div>
          {segment.last_refresh_date && segment.last_refresh_date !== segment.updated_date && (
            <div className="detail-item">
              <label><RefreshCw size={14} style={{ display: 'inline', marginRight: '4px' }} />Last Refreshed</label>
              <span>{new Date(segment.last_refresh_date).toLocaleString()}</span>
            </div>
          )}
        </div>
        {segment.description && (
          <div className="detail-item full-width">
            <label>Description</label>
            <p>{segment.description}</p>
          </div>
        )}
        {segment.status && (
          <div className="detail-item full-width">
            <label>Status</label>
            <span className={`status-badge status-${segment.status}`}>{segment.status}</span>
          </div>
        )}
      </div>

      {segment.sql_query && (
        <div className="detail-section">
          <h3><Database size={20} /> SQL Query</h3>
          <div className="code-block">
            <pre>{segment.sql_query}</pre>
          </div>
        </div>
      )}

      {segment.criteria && Object.keys(segment.criteria).length > 0 && (
        <div className="detail-section">
          <h3><Database size={20} /> Criteria</h3>
          <div className="code-block">
            <pre>{JSON.stringify(segment.criteria, null, 2)}</pre>
          </div>
        </div>
      )}

      {segment.metadata && Object.keys(segment.metadata).length > 0 && (
        <div className="detail-section">
          <h3>Metadata</h3>
          <div className="code-block">
            <pre>{JSON.stringify(segment.metadata, null, 2)}</pre>
          </div>
        </div>
      )}
    </>
  );
}

function segmentAnalyticsButtonStyle(isRunning: boolean, isPrimary: boolean): CSSProperties {
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    border: '1px solid #cbd5e1',
    background: isRunning ? '#f1f5f9' : isPrimary ? '#2563eb' : '#fff',
    color: isRunning ? '#94a3b8' : isPrimary ? '#fff' : '#475569',
    borderRadius: 6,
    padding: '4px 10px',
    fontSize: '0.78rem',
    cursor: isRunning ? 'not-allowed' : 'pointer',
  };
}

function SegmentAnalyticsPanel({
  segment,
  cache,
  cacheLoaded,
  isRunning,
  isStale,
  hasCache,
  generatedLabel,
  onAnalyze,
  onRegenerate,
  onClearCache,
}: {
  segment: Segment;
  cache: SegmentEdaCache | null;
  cacheLoaded: boolean;
  isRunning: boolean;
  isStale: boolean;
  hasCache: boolean;
  generatedLabel: string | null;
  onAnalyze: () => void;
  onRegenerate: () => void;
  onClearCache: () => void;
}) {
  const segmentId = segment.segment_id;
  const charts = useChartsFor('segment_eda', segmentId);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [cardWidth, setCardWidth] = useState(SEGMENT_CHART_MIN_WIDTH);

  // Mirror AnalyticsList's sizing pattern: 2 columns when room, 1
  // column otherwise. Recompute on container resize so charts re-fit
  // when the user collapses/expands the chat panel.
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const compute = () => {
      const w = el.clientWidth;
      if (w <= 0) return;
      const cols = w >= SEGMENT_CHART_MIN_WIDTH * 2 + SEGMENT_CHART_GAP ? 2 : 1;
      const totalGap = (cols - 1) * SEGMENT_CHART_GAP;
      const next = Math.floor((w - totalGap) / cols);
      setCardWidth(next > 0 ? next : SEGMENT_CHART_MIN_WIDTH);
    };
    compute();
    const ro = new ResizeObserver(compute);
    ro.observe(el);
    return () => ro.disconnect();
  }, [charts.length]);

  const memberCount = cache?.member_count_at_eda;

  return (
    <div className="detail-section">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: '0.5rem',
          gap: 8,
          flexWrap: 'wrap',
        }}
      >
        <h3 style={{ display: 'inline-flex', alignItems: 'center', gap: 6, margin: 0 }}>
          <BarChart3 size={20} /> Segment Analytics
          {charts.length > 0 && (
            <span style={{ fontSize: '0.75rem', fontWeight: 'normal', color: '#64748b' }}>
              ({charts.length})
            </span>
          )}
        </h3>
        <div style={{ display: 'inline-flex', gap: 8 }}>
          {hasCache ? (
            <>
              <button
                type="button"
                onClick={onRegenerate}
                disabled={isRunning}
                title={isRunning ? 'Agent is busy' : 'Re-run the analysis against the latest data'}
                style={segmentAnalyticsButtonStyle(isRunning, isStale)}
              >
                <RefreshCw size={14} />
                Regenerate
              </button>
              <button
                type="button"
                onClick={onClearCache}
                disabled={isRunning}
                title="Delete the cached profile"
                style={segmentAnalyticsButtonStyle(isRunning, false)}
              >
                Clear cache
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={onAnalyze}
              disabled={isRunning}
              title={isRunning ? 'Agent is busy' : 'Profile this segment via the analytics agent'}
              style={segmentAnalyticsButtonStyle(isRunning, false)}
            >
              <BarChart3 size={14} />
              Analyze segment
            </button>
          )}
        </div>
      </div>

      {!isRunning && cacheLoaded && !cache && charts.length === 0 && (
        <p style={{ color: '#64748b', fontSize: '0.85rem', margin: '0 0 0.75rem' }}>
          Click <strong>Analyze segment</strong> to profile this segment.
        </p>
      )}

      {/* Cache header — shown when we have a cached profile. Stale rows
          get a yellow callout so the user knows the segment has been
          refreshed since the EDA last ran. */}
      {cache && generatedLabel && (
        <div
          style={{
            background: isStale ? '#fef3c7' : '#f8fafc',
            border: `1px solid ${isStale ? '#fbbf24' : '#e2e8f0'}`,
            borderRadius: 6,
            padding: '6px 10px',
            marginBottom: '0.5rem',
            fontSize: '0.78rem',
            color: '#475569',
          }}
        >
          {isStale ? (
            <span>
              <strong>Refreshed since last analysis.</strong> The cached
              profile may not reflect current members — click Regenerate
              for a fresh pass. Generated {generatedLabel}
              {typeof memberCount === 'number' ? ` · ${formatInt(memberCount)} customers` : ''}
              .
            </span>
          ) : (
            <span>
              Generated {generatedLabel}
              {typeof memberCount === 'number' ? ` · ${formatInt(memberCount)} customers` : ''}
              .
            </span>
          )}
        </div>
      )}

      {cache?.summary_text && !isRunning && (
        <p style={{ color: '#334155', fontSize: '0.85rem', margin: '0 0 0.75rem 0' }}>
          {cache.summary_text}
        </p>
      )}

      {charts.length > 0 && (
        <div
          ref={containerRef}
          style={{
            display: 'grid',
            gridTemplateColumns: `repeat(auto-fill, minmax(${SEGMENT_CHART_MIN_WIDTH}px, 1fr))`,
            gap: SEGMENT_CHART_GAP,
            alignItems: 'start',
          }}
        >
          {charts.map((entry) => (
            <div key={entry.id} style={{ position: 'relative' }}>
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
              <ChartCard args={entry.args} width={cardWidth} height={260} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** Format a UTC timestamp as "<n> minutes ago" / "<n> hours ago" / etc.
 *  Uses Intl.RelativeTimeFormat — locale-aware, no extra deps. */
function formatRelativeTime(iso: string): string {
  const ts = Date.parse(iso);
  if (isNaN(ts)) return iso;
  const diffSec = Math.round((ts - Date.now()) / 1000);
  const abs = Math.abs(diffSec);
  const fmt = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
  if (abs < 60) return fmt.format(diffSec, 'second');
  if (abs < 3600) return fmt.format(Math.round(diffSec / 60), 'minute');
  if (abs < 86400) return fmt.format(Math.round(diffSec / 3600), 'hour');
  if (abs < 86400 * 30) return fmt.format(Math.round(diffSec / 86400), 'day');
  if (abs < 86400 * 365) return fmt.format(Math.round(diffSec / (86400 * 30)), 'month');
  return fmt.format(Math.round(diffSec / (86400 * 365)), 'year');
}

const SEGMENT_CHART_GAP = 16;
const SEGMENT_CHART_MIN_WIDTH = 360;

