import { useState, useEffect, useRef, type CSSProperties } from 'react';
import { Calendar, Mail, Users, Activity, Pencil, Plus, BarChart3, RefreshCw, X } from 'lucide-react';
import { getResourceManager, type CampaignAnalyticsCache } from '../services/resourceManager';
import { campaignFormController } from '../agui/formController';
import { campaignAnalyticsController } from '../agui/campaignAnalyticsController';
import { dashboardController, useDashboard } from '../agui/dashboardController';
import { useAppState } from '../agui/state';
import { chartStore, useChartsFor } from '../agui/chartStore';
import { ChartCard } from '../agui/components/ChartCard';
import type { ChartArgs } from '../agui/components/chartTypes';
import { RefreshButton } from './RefreshButton';
import type { Campaign } from '../types';
import './ResourceList.css';
import { formatInt } from '../utils/format';

type CampaignDetailTab = 'info' | 'analytics';

/** End-of-turn cache write, mirrored from SegmentList.writeCacheIfNeeded.
 *  Only fires when the chart store grew during the run — otherwise the
 *  agent ran for some other intent and we shouldn't overwrite the
 *  existing cache. */
async function writeCampaignCacheIfNeeded(
  campaignId: string,
  chartCountAtRunStart: number,
): Promise<void> {
  const liveCharts = chartStore
    .getSnapshot()
    .filter(
      (e) => e.args.source_kind === 'campaign_analytics' && e.args.source_id === campaignId,
    )
    .slice()
    .sort((a, b) => a.seq - b.seq)
    .map((e) => e.args);

  if (liveCharts.length === 0 || liveCharts.length === chartCountAtRunStart) {
    return;
  }

  const breakdowns: Record<string, Array<Record<string, unknown>>> = {};
  for (const args of liveCharts) {
    const key = args.x_field || args.title;
    if (!key) continue;
    breakdowns[key] = (args.values as Array<Record<string, unknown>>) ?? [];
  }

  await getResourceManager().putCampaignAnalytics(campaignId, {
    breakdowns,
    chart_args: liveCharts,
  });
}

type SegmentSummary = { name: string; size: number | null };

const segmentLinkStyle: CSSProperties = {
  background: 'none',
  border: 'none',
  padding: 0,
  font: 'inherit',
  color: '#1d4ed8',
  textDecoration: 'underline',
  cursor: 'pointer',
  textAlign: 'left',
};

export function CampaignList() {
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedCampaign, setSelectedCampaign] = useState<Campaign | null>(null);
  // Pending tab to land on once the detail opens. Set when a focus
  // nav_command carries `tab='analytics'`; consumed by CampaignDetail
  // on mount and cleared by dashboardController.consumeFocus().
  const [pendingTab, setPendingTab] = useState<CampaignDetailTab | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [showDeleted, setShowDeleted] = useState(false);
  // Lookup table built once per refresh — campaigns store segment_id
  // only, but the cards show name + size. Built from listSegments so
  // we don't fan out a fetch per card.
  const [segmentLookup, setSegmentLookup] = useState<Map<string, SegmentSummary>>(
    () => new Map(),
  );
  const { focusedId, focusedTab, refreshTick, backToListTick } = useDashboard();

  // nav_command{action:'list'} closes any open campaign detail.
  useEffect(() => {
    if (backToListTick === 0) return;
    setSelectedCampaign(null);
  }, [backToListTick]);

  // Initial load + re-fetch on every refresh signal (agent tool /
  // refresh button). Detail-view refresh is handled below.
  useEffect(() => {
    loadCampaigns();
  }, [refreshTick]);

  // When a detail view is open, refresh refetches that one record.
  useEffect(() => {
    if (!selectedCampaign || refreshTick === 0) return;
    let cancelled = false;
    getResourceManager()
      .getCampaign(selectedCampaign.campaign_id)
      .then((fresh) => {
        if (!cancelled && fresh) setSelectedCampaign(fresh);
      });
    return () => { cancelled = true; };
  }, [refreshTick]);

  // Agent-driven focus: when nav_command{action:'focus', type:campaign}
  // fires. Fallback to getCampaign(id) if the row isn't loaded. If the
  // command also carried `tab='analytics'`, stash it so CampaignDetail
  // mounts on the analytics tab.
  useEffect(() => {
    if (!focusedId) return;
    const tabIntent: CampaignDetailTab | null =
      focusedTab === 'analytics' ? 'analytics' : focusedTab === 'info' ? 'info' : null;
    if (
      selectedCampaign &&
      (selectedCampaign.campaign_id === focusedId || selectedCampaign.name === focusedId)
    ) {
      if (tabIntent) setPendingTab(tabIntent);
      dashboardController.consumeFocus();
      return;
    }
    const inList = campaigns.find(
      (c) => c.campaign_id === focusedId || c.name === focusedId,
    );
    if (inList) {
      if (tabIntent) setPendingTab(tabIntent);
      dashboardController.consumeFocus();
      setSelectedCampaign(inList);
      return;
    }
    let cancelled = false;
    getResourceManager()
      .getCampaign(focusedId)
      .then((fetched) => {
        if (cancelled || !fetched) return;
        if (tabIntent) setPendingTab(tabIntent);
        dashboardController.consumeFocus();
        setSelectedCampaign(fetched);
      });
    return () => {
      cancelled = true;
    };
  }, [focusedId, focusedTab, campaigns, selectedCampaign]);

  const loadCampaigns = async () => {
    setLoading(true);
    try {
      const manager = getResourceManager();
      // Pull campaigns + the segment lookup in parallel — same wait
      // as fetching campaigns alone, and the cards stop showing raw
      // segment ids.
      const [data, segments] = await Promise.all([
        manager.listCampaigns(100),
        manager.listSegments(100).catch(() => []),
      ]);
      console.log('Loaded campaigns:', data);
      setCampaigns(data);
      const map = new Map<string, SegmentSummary>();
      for (const s of segments) {
        const size = s.member_count ?? s.customer_count ?? null;
        map.set(s.segment_id, { name: s.name || s.segment_id, size });
      }
      setSegmentLookup(map);
    } catch (error) {
      console.error('Failed to load campaigns:', error);
    } finally {
      setLoading(false);
    }
  };

  const filteredCampaigns = campaigns.filter(c => {
    const statusMatch = statusFilter === 'all' || c.status === statusFilter;
    const deletedMatch = showDeleted ? true : c.status !== 'deleted';
    return statusMatch && deletedMatch;
  });

  if (loading) {
    return <div className="loading">Loading campaigns...</div>;
  }

  if (selectedCampaign) {
    return (
      <CampaignDetail
        campaign={selectedCampaign}
        initialTab={pendingTab ?? undefined}
        onBack={() => {
          setSelectedCampaign(null);
          setPendingTab(null);
        }}
        onTabConsumed={() => setPendingTab(null)}
      />
    );
  }

  return (
    <div className="resource-list">
      <div className="resource-filters">
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="filter-select"
        >
          <option value="all">All Status</option>
          <option value="draft">Draft</option>
          <option value="scheduled">Scheduled</option>
          <option value="active">Active</option>
          <option value="completed">Completed</option>
          <option value="paused">Paused</option>
        </select>
        <span className="result-count">{filteredCampaigns.length} campaigns</span>
        <label className="filter-toggle">
          <input
            type="checkbox"
            checked={showDeleted}
            onChange={(e) => setShowDeleted(e.target.checked)}
          />
          <span>Show deleted</span>
        </label>
        <RefreshButton title="Refresh campaigns" />
        <button
          type="button"
          className="resource-new-button"
          onClick={() =>
            campaignFormController.openForEdit({}, { contextLabel: 'New campaign' })
          }
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            padding: '0.4rem 0.85rem',
            border: '1px solid #1976D2',
            background: '#1976D2',
            color: '#fff',
            borderRadius: 6,
            fontSize: '0.82rem',
            cursor: 'pointer',
            fontWeight: 600,
          }}
        >
          <Plus size={14} /> New Campaign
        </button>
      </div>

      {filteredCampaigns.length === 0 ? (
        <div className="empty-state">No campaigns found</div>
      ) : (
        <div className="resource-grid">
          {filteredCampaigns.map((campaign) => (
            <div
              key={campaign.campaign_id}
              className="resource-card"
              onClick={() => setSelectedCampaign(campaign)}
            >
              <div className="resource-card-header">
                <h3>{campaign.name}</h3>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span className={`status-badge status-${campaign.status}`}>
                    {campaign.status}
                  </span>
                  <button
                    type="button"
                    title="Edit campaign"
                    onClick={(e) => {
                      e.stopPropagation();
                      campaignFormController.openForEdit(
                        {
                          name: campaign.name,
                          description: campaign.description,
                          segment_id: campaign.segment_id,
                          template_id:
                            campaign.email_template_name ?? campaign.template_id,
                          from_email: campaign.from_email,
                          scheduled_at: campaign.scheduling?.datetime,
                        },
                        {
                          campaignId: campaign.campaign_id,
                          contextLabel: `Editing ${campaign.name}`,
                        },
                      );
                    }}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 4,
                      padding: '4px 8px',
                      borderRadius: 6,
                      border: '1px solid #cbd5e1',
                      background: '#f8fafc',
                      color: '#475569',
                      cursor: 'pointer',
                      fontSize: '0.72rem',
                    }}
                  >
                    <Pencil size={12} /> Edit
                  </button>
                </div>
              </div>
              
              {campaign.description && (
                <p className="resource-description">{campaign.description}</p>
              )}

              <div className="resource-meta">
                {campaign.segment_id && (() => {
                  const seg = segmentLookup.get(campaign.segment_id);
                  // Fall back to the id if we haven't loaded segments
                  // yet or it was deleted. Size is appended in
                  // parentheses when known.
                  const label = seg
                    ? seg.size != null
                      ? `${seg.name} (${seg.size})`
                      : seg.name
                    : campaign.segment_id;
                  return (
                    <div className="meta-item">
                      <Users size={14} />
                      <span>Segment: {label}</span>
                    </div>
                  );
                })()}
                {campaign.template_id && (
                  <div className="meta-item">
                    <Mail size={14} />
                    <span>Template: {campaign.template_id}</span>
                  </div>
                )}
                <div className="meta-item">
                  <Calendar size={14} />
                  <span>{new Date(campaign.created_date || campaign.created_at || '').toLocaleDateString()}</span>
                </div>
              </div>

              {campaign.metrics && (
                <div className="resource-metrics">
                  <div className="metric">
                    <span className="metric-label">Sent</span>
                    <span className="metric-value">{formatInt(campaign.metrics.sent)}</span>
                  </div>
                  <div className="metric">
                    <span className="metric-label">Opened</span>
                    <span className="metric-value">{formatInt(campaign.metrics.opened)}</span>
                  </div>
                  <div className="metric">
                    <span className="metric-label">Clicked</span>
                    <span className="metric-value">{formatInt(campaign.metrics.clicked)}</span>
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function CampaignDetail({
  campaign,
  initialTab,
  onBack,
  onTabConsumed,
}: {
  campaign: Campaign;
  initialTab: CampaignDetailTab | undefined;
  onBack: () => void;
  onTabConsumed: () => void;
}) {
  // Resolve the human-readable segment name. The campaign row only
  // stores `segment_id`; one fetch on mount keeps the detail panel
  // self-contained without dragging segment data into the campaign
  // type globally.
  const [segmentName, setSegmentName] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<CampaignDetailTab>(initialTab ?? 'info');
  const { isRunning } = useAppState();
  useEffect(() => {
    const id = campaign.segment_id;
    if (!id) {
      setSegmentName(null);
      return;
    }
    let cancelled = false;
    setSegmentName(null);
    getResourceManager()
      .getSegment(id)
      .then((seg) => {
        if (!cancelled) setSegmentName(seg?.name ?? null);
      });
    return () => {
      cancelled = true;
    };
  }, [campaign.segment_id]);

  // Adopt a new initialTab (an agent-driven focus to a different tab
  // while the same campaign is already open). The list clears the
  // pending tab via onTabConsumed once we adopt it.
  // Guard against undefined: when no tab is pending we leave activeTab
  // alone instead of forcing it back to 'info' — that prop-loop was
  // resetting the tab right after focusResource targeted 'analytics'.
  useEffect(() => {
    if (!initialTab) return;
    setActiveTab(initialTab);
    onTabConsumed();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialTab]);

  // Auto-flip to the Analytics tab when a campaign_analytics chart for
  // THIS campaign arrives DURING a live run — covers chat-driven
  // "analyze this campaign" intents. Gated on isRunning so cache
  // hydration on a cold open doesn't yank the user off the Info tab.
  const analyticsChartCount = useChartsFor('campaign_analytics', campaign.campaign_id).length;
  const lastChartCountRef = useRef(analyticsChartCount);
  useEffect(() => {
    if (
      isRunning &&
      analyticsChartCount > lastChartCountRef.current &&
      activeTab !== 'analytics'
    ) {
      setActiveTab('analytics');
    }
    lastChartCountRef.current = analyticsChartCount;
  }, [analyticsChartCount, activeTab, isRunning]);

  const openEditor = () => {
    campaignFormController.openForEdit(
      {
        name: campaign.name,
        description: campaign.description,
        segment_id: campaign.segment_id,
        template_id: campaign.email_template_name ?? campaign.template_id,
        from_email: campaign.from_email,
        scheduled_at: campaign.scheduling?.datetime,
      },
      {
        campaignId: campaign.campaign_id,
        contextLabel: `Editing ${campaign.name}`,
      },
    );
  };

  return (
    <div className="resource-detail">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: '0.75rem',
          gap: '0.5rem',
          flexWrap: 'wrap',
        }}
      >
        <button onClick={onBack} className="back-button" style={{ marginBottom: 0 }}>
          ← Back to list
        </button>
        <div style={{ display: 'inline-flex', gap: 8, marginLeft: 'auto' }}>
          <RefreshButton title="Refresh campaign" inline={false} />
          <button
            type="button"
            onClick={openEditor}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              padding: '6px 12px',
              borderRadius: 6,
              border: '1px solid #1976D2',
              background: '#1976D2',
              color: '#fff',
              cursor: 'pointer',
              fontSize: '0.82rem',
              fontWeight: 600,
            }}
          >
            <Pencil size={14} /> Edit campaign
          </button>
        </div>
      </div>

      <div className="detail-header">
        <h2>{campaign.name}</h2>
        <span className={`status-badge status-${campaign.status}`}>{campaign.status}</span>
      </div>

      <CampaignDetailTabs activeTab={activeTab} onChange={setActiveTab} />

      {activeTab === 'analytics' ? (
        <CampaignAnalyticsPanel campaign={campaign} />
      ) : (
        <CampaignInfoPanel campaign={campaign} segmentName={segmentName} />
      )}
    </div>
  );
}

function CampaignDetailTabs({
  activeTab,
  onChange,
}: {
  activeTab: CampaignDetailTab;
  onChange: (next: CampaignDetailTab) => void;
}) {
  // Lightweight tablist — same visual language as the dashboard
  // sidebar buttons but inline above the detail body.
  const tabs: { key: CampaignDetailTab; label: string; icon: JSX.Element }[] = [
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

function CampaignInfoPanel({
  campaign,
  segmentName,
}: {
  campaign: Campaign;
  segmentName: string | null;
}) {
  return (
    <>
      <div className="detail-section">
        <h3>Basic Information</h3>
        <div className="detail-grid">
          <div className="detail-item">
            <label>Campaign ID</label>
            <span>{campaign.campaign_id}</span>
          </div>
          <div className="detail-item">
            <label>Status</label>
            <span>{campaign.status}</span>
          </div>
          <div className="detail-item">
            <label>Created</label>
            <span>{new Date(campaign.created_date || campaign.created_at || '').toLocaleString()}</span>
          </div>
          <div className="detail-item">
            <label>Updated</label>
            <span>{new Date(campaign.updated_date || campaign.updated_at || '').toLocaleString()}</span>
          </div>
        </div>
        {campaign.description && (
          <div className="detail-item full-width">
            <label>Description</label>
            <p>{campaign.description}</p>
          </div>
        )}
      </div>

      <div className="detail-section">
        <h3>Configuration</h3>
        <div className="detail-grid">
          {campaign.segment_id && (
            <>
              <div className="detail-item">
                <label>Segment</label>
                <button
                  type="button"
                  onClick={() => dashboardController.focusResource('segment', campaign.segment_id!)}
                  style={segmentLinkStyle}
                  title="Open segment detail"
                >
                  {segmentName ?? '…'}
                </button>
              </div>
              <div className="detail-item">
                <label>Segment ID</label>
                <button
                  type="button"
                  onClick={() => dashboardController.focusResource('segment', campaign.segment_id!)}
                  style={segmentLinkStyle}
                  title="Open segment detail"
                >
                  {campaign.segment_id}
                </button>
              </div>
            </>
          )}
          {(campaign.template_id || campaign.email_template_name) && (
            <div className="detail-item">
              <label>Email Template</label>
              <span>{campaign.email_template_name || campaign.template_id}</span>
            </div>
          )}
          {campaign.from_email && (
            <div className="detail-item">
              <label>From Email</label>
              <span>{campaign.from_email}</span>
            </div>
          )}
        </div>
      </div>

      {campaign.scheduling && (
        <div className="detail-section">
          <h3>Scheduling</h3>
          <div className="detail-grid">
            {campaign.scheduling.type && (
              <div className="detail-item">
                <label>Type</label>
                <span>{campaign.scheduling.type}</span>
              </div>
            )}
            {campaign.scheduling.datetime && (
              <div className="detail-item">
                <label>Scheduled Time</label>
                <span>{new Date(campaign.scheduling.datetime).toLocaleString()}</span>
              </div>
            )}
            {campaign.scheduling.timezone && (
              <div className="detail-item">
                <label>Timezone</label>
                <span>{campaign.scheduling.timezone}</span>
              </div>
            )}
            {campaign.scheduling.status && (
              <div className="detail-item">
                <label>Scheduling Status</label>
                <span>{campaign.scheduling.status}</span>
              </div>
            )}
          </div>
        </div>
      )}

      {campaign.schedule && (
        <div className="detail-section">
          <h3>Schedule</h3>
          <div className="detail-grid">
            {campaign.schedule.start_date && (
              <div className="detail-item">
                <label>Start Date</label>
                <span>{new Date(campaign.schedule.start_date).toLocaleString()}</span>
              </div>
            )}
            {campaign.schedule.end_date && (
              <div className="detail-item">
                <label>End Date</label>
                <span>{new Date(campaign.schedule.end_date).toLocaleString()}</span>
              </div>
            )}
            {campaign.schedule.frequency && (
              <div className="detail-item">
                <label>Frequency</label>
                <span>{campaign.schedule.frequency}</span>
              </div>
            )}
          </div>
        </div>
      )}

      {campaign.metrics && (
        <div className="detail-section">
          <h3><Activity size={20} /> Metrics</h3>
          <div className="metrics-grid">
            <div className="metric-card">
              <span className="metric-label">Sent</span>
              <span className="metric-value">{formatInt(campaign.metrics.sent)}</span>
            </div>
            <div className="metric-card">
              <span className="metric-label">Delivered</span>
              <span className="metric-value">{formatInt(campaign.metrics.delivered)}</span>
            </div>
            <div className="metric-card">
              <span className="metric-label">Opened</span>
              <span className="metric-value">{formatInt(campaign.metrics.opened)}</span>
            </div>
            <div className="metric-card">
              <span className="metric-label">Clicked</span>
              <span className="metric-value">{formatInt(campaign.metrics.clicked)}</span>
            </div>
            <div className="metric-card">
              <span className="metric-label">Bounced</span>
              <span className="metric-value">{formatInt(campaign.metrics.bounced)}</span>
            </div>
          </div>
        </div>
      )}

      {campaign.execution_result && (
        <div className="detail-section">
          <h3><Activity size={20} /> Execution Results</h3>
          <div className="metrics-grid">
            {campaign.execution_result.emails_sent !== undefined && (
              <div className="metric-card">
                <span className="metric-label">Emails Sent</span>
                <span className="metric-value">{formatInt(campaign.execution_result.emails_sent)}</span>
              </div>
            )}
            {campaign.execution_result.emails_failed !== undefined && (
              <div className="metric-card">
                <span className="metric-label">Failed</span>
                <span className="metric-value">{formatInt(campaign.execution_result.emails_failed)}</span>
              </div>
            )}
            {campaign.execution_result.success_rate !== undefined && (
              <div className="metric-card">
                <span className="metric-label">Success Rate</span>
                <span className="metric-value">{campaign.execution_result.success_rate}%</span>
              </div>
            )}
            {campaign.execution_result.total_customers !== undefined && (
              <div className="metric-card">
                <span className="metric-label">Total Customers</span>
                <span className="metric-value">{formatInt(campaign.execution_result.total_customers)}</span>
              </div>
            )}
            {campaign.execution_result.duration_seconds !== undefined && (
              <div className="metric-card">
                <span className="metric-label">Duration</span>
                <span className="metric-value">{campaign.execution_result.duration_seconds.toFixed(2)}s</span>
              </div>
            )}
          </div>
          {campaign.execution_result.execution_id && (
            <div className="detail-item" style={{ marginTop: '1rem' }}>
              <label>Execution ID</label>
              <span style={{ fontSize: '0.75rem' }}>{campaign.execution_result.execution_id}</span>
            </div>
          )}
        </div>
      )}
    </>
  );
}

const CAMPAIGN_CHART_GAP = 16;
const CAMPAIGN_CHART_MIN_WIDTH = 360;

function CampaignAnalyticsPanel({ campaign }: { campaign: Campaign }) {
  const { isRunning } = useAppState();
  const campaignId = campaign.campaign_id;

  const [cache, setCache] = useState<CampaignAnalyticsCache | null>(null);
  const [cacheLoaded, setCacheLoaded] = useState(false);
  const wasRunningRef = useRef(false);
  // Snapshot of campaign_analytics chart count at run-start. Only PUT
  // the cache when the count grew during the run — otherwise the run
  // was for an unrelated intent and re-writing existing charts would
  // bump generated_at for no reason.
  const chartCountAtRunStartRef = useRef(0);

  const loadCache = async () => {
    const c = await getResourceManager().getCampaignAnalytics(campaignId);
    setCache(c);
    setCacheLoaded(true);
  };

  // Initial load + campaign switch.
  useEffect(() => {
    setCacheLoaded(false);
    setCache(null);
    void loadCache();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [campaignId]);

  // Run-lifecycle: on run-end, write the cache iff this turn emitted
  // campaign_analytics charts for this campaign, then re-load to pick
  // up the agent's set_campaign_analytics_summary write.
  useEffect(() => {
    if (isRunning && !wasRunningRef.current) {
      chartCountAtRunStartRef.current = chartStore
        .getSnapshot()
        .filter(
          (e) =>
            e.args.source_kind === 'campaign_analytics' && e.args.source_id === campaignId,
        ).length;
    }
    if (wasRunningRef.current && !isRunning) {
      void writeCampaignCacheIfNeeded(campaignId, chartCountAtRunStartRef.current).then(
        loadCache,
      );
    }
    wasRunningRef.current = isRunning;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRunning]);

  // Cold-open hydration only — see the matching comment in SegmentList.
  // If the live store already has campaign_analytics charts for this
  // id, leave it alone. The live store is always the most-recent truth.
  useEffect(() => {
    if (!cacheLoaded || isRunning) return;
    const cachedCharts = cache?.chart_args;
    if (!Array.isArray(cachedCharts) || cachedCharts.length === 0) return;
    const liveCount = chartStore
      .getSnapshot()
      .filter(
        (e) =>
          e.args.source_kind === 'campaign_analytics' && e.args.source_id === campaignId,
      ).length;
    if (liveCount > 0) return;
    cachedCharts.forEach((args) => {
      chartStore.add({
        ...args,
        source_kind: 'campaign_analytics',
        source_id: campaignId,
      });
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cache, cacheLoaded, isRunning, campaignId]);

  const dispatchAnalytics = (forceRefresh: boolean) => {
    if (isRunning) return;
    if (forceRefresh) {
      // Same fix as SegmentList: also drop the cached row from React
      // state so the cold-open hydration effect doesn't reseed the
      // chart store from the stale cache between clear + first new
      // chart arrival.
      chartStore.clear('campaign_analytics', campaignId);
      setCache(null);
    }
    void campaignAnalyticsController.dispatch({
      campaign_id: campaignId,
      name: campaign.name,
      force_refresh: forceRefresh,
    });
  };

  const onClearCache = async () => {
    if (isRunning) return;
    chartStore.clear('campaign_analytics', campaignId);
    setCache(null);
    await getResourceManager().clearCampaignAnalytics(campaignId);
  };

  const charts = useChartsFor('campaign_analytics', campaignId);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [cardWidth, setCardWidth] = useState(CAMPAIGN_CHART_MIN_WIDTH);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const compute = () => {
      const w = el.clientWidth;
      if (w <= 0) return;
      const cols = w >= CAMPAIGN_CHART_MIN_WIDTH * 2 + CAMPAIGN_CHART_GAP ? 2 : 1;
      const totalGap = (cols - 1) * CAMPAIGN_CHART_GAP;
      const next = Math.floor((w - totalGap) / cols);
      setCardWidth(next > 0 ? next : CAMPAIGN_CHART_MIN_WIDTH);
    };
    compute();
    const ro = new ResizeObserver(compute);
    ro.observe(el);
    return () => ro.disconnect();
  }, [charts.length]);

  const hasCache = !!cache;
  const generatedLabel = cache?.generated_at ? formatRelativeTime(cache.generated_at) : null;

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
          <BarChart3 size={20} /> Campaign Analytics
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
                onClick={() => dispatchAnalytics(true)}
                disabled={isRunning}
                title={isRunning ? 'Agent is busy' : 'Re-run the analysis against the latest data'}
                style={analyticsButtonStyle(isRunning, true)}
              >
                <RefreshCw size={14} />
                Regenerate
              </button>
              <button
                type="button"
                onClick={onClearCache}
                disabled={isRunning}
                title="Delete the cached profile"
                style={analyticsButtonStyle(isRunning, false)}
              >
                Clear cache
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => dispatchAnalytics(false)}
              disabled={isRunning}
              title={isRunning ? 'Agent is busy' : 'Profile this campaign via the analytics agent'}
              style={analyticsButtonStyle(isRunning, false)}
            >
              <BarChart3 size={14} />
              Analyze campaign
            </button>
          )}
        </div>
      </div>

      {/* Empty state — no cache, no live charts, agent not running. */}
      {!isRunning && cacheLoaded && !cache && charts.length === 0 && (
        <p style={{ color: '#64748b', fontSize: '0.85rem', margin: '0 0 0.75rem' }}>
          Click <strong>Analyze campaign</strong> to see deliver / open / click breakdowns.
          We'll let you know if there's no engagement data yet.
        </p>
      )}

      {cache && generatedLabel && (
        <div
          style={{
            background: '#f8fafc',
            border: '1px solid #e2e8f0',
            borderRadius: 6,
            padding: '6px 10px',
            marginBottom: '0.5rem',
            fontSize: '0.78rem',
            color: '#475569',
          }}
        >
          Generated {generatedLabel}.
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
            gridTemplateColumns: `repeat(auto-fill, minmax(${CAMPAIGN_CHART_MIN_WIDTH}px, 1fr))`,
            gap: CAMPAIGN_CHART_GAP,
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

function analyticsButtonStyle(isRunning: boolean, _primary: boolean): CSSProperties {
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    border: '1px solid #cbd5e1',
    background: isRunning ? '#f1f5f9' : '#fff',
    color: isRunning ? '#94a3b8' : '#475569',
    borderRadius: 6,
    padding: '4px 10px',
    fontSize: '0.78rem',
    cursor: isRunning ? 'not-allowed' : 'pointer',
  };
}

/** Shared with SegmentList — kept inline here for now to avoid the
 *  cross-file refactor. Same body. */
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
