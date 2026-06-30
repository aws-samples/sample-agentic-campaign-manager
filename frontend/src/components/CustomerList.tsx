import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronLeft, ChevronRight, Mail, MapPin, Pencil, Plus, Search, Sparkles, User, X,
  ArrowDown, ArrowUp,
} from 'lucide-react';

import {
  getResourceManager,
  type CustomerListFilters,
  type CustomerSegmentMembership,
} from '../services/resourceManager';
import { customerFormController } from '../agui/customerFormController';
import { dashboardController, useDashboard } from '../agui/dashboardController';
import { useAppState } from '../agui/state';
import { RefreshButton } from './RefreshButton';
import type { Customer } from '../types';
import './ResourceList.css';
import { formatMoney } from '../utils/format';

const PAGE_SIZE = 20;

export function CustomerList() {
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState<Customer | null>(null);
  const [offset, setOffset] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');

  // UI-only override: when the agent populates `customer_results` we
  // render those instead of the REST list. The user can dismiss the
  // override (Clear) which sets this to true and we mask the agent
  // results until the next find_customers call comes in.
  const [overrideAgentResults, setOverrideAgentResults] = useState(false);

  const { focusedId, refreshTick, backToListTick } = useDashboard();

  // nav_command{action:'list'} closes any open customer detail.
  useEffect(() => {
    if (backToListTick === 0) return;
    setSelected(null);
  }, [backToListTick]);
  const { state } = useAppState();
  const rawAgentResults = state.customer_results ?? null;
  // Treat the takeover as ACTIVE only when there's actual data. An empty
  // results object lingering in shared state from a previous turn must not
  // freeze the input or block the REST browse — that was making the search
  // box look "stuck" with the cursor not focusing.
  // The shared-state contract types `customers` as `Record<string, unknown>[]`
  // (see frontend/src/agui/state.ts). The agent writes Customer-shaped rows
  // in practice; we cast here at the boundary so downstream code stays typed.
  const agentResults =
    rawAgentResults && Array.isArray(rawAgentResults.customers) && rawAgentResults.customers.length > 0
      ? {
          ...rawAgentResults,
          customers: rawAgentResults.customers as unknown as Customer[],
        }
      : null;

  // When the agent emits a fresh result snapshot, drop the user-set
  // override and close any open CustomerDetail — fresh results are a
  // "take me to the list" signal.
  //
  // RACE we must avoid: ag_ui_strands emits a final STATE_SNAPSHOT at
  // end-of-run with the accumulated state, and the AG-UI client treats
  // every snapshot as REPLACE. So `state.customer_results` re-arrives
  // with a NEW object reference even though structurally identical to
  // what we already saw mid-stream — and at that moment focusedId has
  // already been consumed by the focus effect, so this branch fires
  // and wipes `selected`, snapping the detail view back to the list.
  //
  // Key on the structural SIGNATURE (count + filters JSON), not the
  // object reference. End-of-run replays produce the same signature
  // → no-op. A genuinely new search produces a new signature → run.
  const agentResultsSignature = rawAgentResults
    ? `${rawAgentResults.count ?? rawAgentResults.customers?.length ?? 0}|${JSON.stringify(rawAgentResults.filters ?? {})}`
    : null;
  const lastSeenSignatureRef = useRef<string | null>(null);
  useEffect(() => {
    if (agentResultsSignature === lastSeenSignatureRef.current) return;
    lastSeenSignatureRef.current = agentResultsSignature;
    if (!rawAgentResults) return;
    setOverrideAgentResults(false);
    // Only close the detail when there is no agent-driven focus in
    // flight. With focusedId set, the focus effect below is about to
    // open the row the agent pointed at; closing here would race it.
    if (!focusedId) {
      setSelected(null);
    }
  }, [agentResultsSignature, rawAgentResults, focusedId]);

  const usingAgentResults = !!agentResults && !overrideAgentResults;

  // REST list fetch — runs in browse mode only. `refreshTick` is in
  // the dep array so nav_command.refresh / the manual refresh button
  // refetch the current page even when filters / offset haven't changed.
  useEffect(() => {
    if (usingAgentResults) return;
    let cancelled = false;
    setLoading(true);
    const filters: CustomerListFilters = {};
    if (search) filters.search = search;
    getResourceManager()
      .listCustomers(PAGE_SIZE, offset, filters)
      .then((page) => {
        if (cancelled) return;
        setCustomers(page.customers);
        setHasMore(page.has_more);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [offset, search, usingAgentResults, refreshTick]);

  // Detail-view refresh: refetch the selected customer by id.
  useEffect(() => {
    if (!selected || refreshTick === 0) return;
    let cancelled = false;
    getResourceManager()
      .getCustomer(selected.customer_id)
      .then((fresh) => {
        if (!cancelled && fresh) setSelected(fresh);
      });
    return () => { cancelled = true; };
  }, [refreshTick]);

  // Reset pagination when filters change.
  useEffect(() => {
    setOffset(0);
  }, [search]);

  // When refreshTick bumps while we're in agent-takeover mode, the
  // takeover slot in shared state is the agent's last find_customers
  // payload — re-rendering it shows the SAME stale rows, which is what
  // the user just refreshed *away* from. nav_command.refresh fires after
  // a write, so the user wants up-to-date data more than they want to
  // keep the agent's filter. Drop the override so the REST effect
  // re-runs and the user sees the live, full list. Agent can always
  // re-issue the search if the filter mattered.
  //
  // refreshTick=0 is the initial mount; ignore.
  useEffect(() => {
    if (refreshTick === 0) return;
    if (usingAgentResults) setOverrideAgentResults(true);
  }, [refreshTick]);

  // Agent-driven focus: nav_command{type:customer, action:focus, id}.
  // Re-targets even if a different customer's detail is already open.
  // Checks both pools (REST + agent results) before falling back to
  // a direct getCustomer fetch.
  useEffect(() => {
    if (!focusedId) return;
    if (
      selected &&
      (selected.customer_id === focusedId || selected.email === focusedId)
    ) {
      dashboardController.consumeFocus();
      return;
    }
    const pool = usingAgentResults ? agentResults!.customers : customers;
    const inMemory = pool.find(
      (c) => c.customer_id === focusedId || c.email === focusedId,
    );
    if (inMemory) {
      dashboardController.consumeFocus();
      setSelected(inMemory);
      return;
    }
    let cancelled = false;
    getResourceManager()
      .getCustomer(focusedId)
      .then((found) => {
        if (cancelled || !found) return;
        dashboardController.consumeFocus();
        setSelected(found);
      });
    return () => {
      cancelled = true;
    };
  }, [focusedId, customers, agentResults, usingAgentResults, selected]);

  if (selected) {
    return <CustomerDetail customer={selected} onBack={() => setSelected(null)} />;
  }

  const visibleCustomers = usingAgentResults ? agentResults!.customers : customers;

  const submitSearch = () => {
    setSearch(searchInput.trim());
  };

  return (
    <div className="resource-list">
      <div className="resource-filters" style={{ flexWrap: 'wrap' }}>
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            border: '1px solid #d1d5db',
            borderRadius: 6,
            background: usingAgentResults ? '#f1f5f9' : '#fff',
            padding: '0.25rem 0.5rem',
          }}
        >
          <Search size={14} color="#6b7280" />
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') submitSearch();
            }}
            placeholder="email, first name, last name"
            disabled={usingAgentResults}
            style={{
              border: 'none',
              outline: 'none',
              background: 'transparent',
              fontSize: '0.875rem',
              minWidth: 200,
              color: '#0f172a',
              colorScheme: 'light',
            }}
          />
          {searchInput && !usingAgentResults && (
            <button
              type="button"
              onClick={() => {
                setSearchInput('');
                setSearch('');
              }}
              style={{
                border: 'none',
                background: 'transparent',
                cursor: 'pointer',
                color: '#6b7280',
                padding: 0,
                display: 'inline-flex',
                alignItems: 'center',
              }}
              aria-label="Clear search"
            >
              <X size={14} />
            </button>
          )}
        </div>

        {usingAgentResults && (
          <AgentFilterChips
            filters={rawAgentResults!.filters ?? {}}
            onClear={() => setOverrideAgentResults(true)}
          />
        )}

        <span className="result-count">
          {visibleCustomers.length} customers
          {!usingAgentResults && hasMore ? '+' : ''}
        </span>

        <RefreshButton title="Refresh customers" />
        <button
          type="button"
          className="resource-new-button"
          onClick={() => customerFormController.openForCreate()}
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
          <Plus size={14} /> New Customer
        </button>
      </div>

      {loading && !usingAgentResults ? (
        <div className="loading">Loading customers from Iceberg…</div>
      ) : visibleCustomers.length === 0 ? (
        <div className="empty-state" style={{ padding: '2rem', color: '#6b7280' }}>
          No customers found
        </div>
      ) : (
        <div className="resource-grid">
          {visibleCustomers.map((customer) => (
            <CustomerCard
              key={customer.customer_id}
              customer={customer}
              onClick={() => setSelected(customer)}
              onEdit={() => openEditor(customer)}
            />
          ))}
        </div>
      )}

      {!usingAgentResults && (
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            padding: '0.75rem 1rem',
            borderTop: '1px solid #e5e7eb',
            background: '#f9fafb',
            fontSize: '0.85rem',
            color: '#374151',
          }}
        >
          <span>
            Page {Math.floor(offset / PAGE_SIZE) + 1}
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <PaginationButton
              onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
              disabled={offset === 0 || loading}
            >
              <ChevronLeft size={14} /> Prev
            </PaginationButton>
            <PaginationButton
              onClick={() => setOffset((o) => o + PAGE_SIZE)}
              disabled={!hasMore || loading}
            >
              Next <ChevronRight size={14} />
            </PaginationButton>
          </div>
        </div>
      )}
    </div>
  );
}

function PaginationButton({
  onClick, disabled, children,
}: { onClick: () => void; disabled?: boolean; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
        padding: '4px 10px',
        borderRadius: 6,
        border: '1px solid #cbd5e1',
        background: disabled ? '#f1f5f9' : '#fff',
        color: disabled ? '#94a3b8' : '#0f172a',
        cursor: disabled ? 'not-allowed' : 'pointer',
        fontSize: '0.82rem',
      }}
    >
      {children}
    </button>
  );
}

// Chips rendering the active agent-applied filters inline in the toolbar.
// Display-only — chips can't be removed individually (the agent owns the
// query). The single Clear button drops the takeover entirely and the
// list falls back to the REST browse.
function AgentFilterChips({
  filters, onClear,
}: {
  filters: Record<string, unknown>;
  onClear: () => void;
}) {
  const chips: { key: string; label: string; icon?: React.ReactNode }[] = [];
  const f = filters as Record<string, unknown>;

  // Render-friendly labels per known filter key. Unknown keys fall through
  // to a generic `key=value` chip so a future filter doesn't disappear.
  const push = (key: string, label: string, icon?: React.ReactNode) => {
    chips.push({ key, label, icon });
  };
  if (typeof f.email === 'string' && f.email) push('email', `email: ${f.email}`);
  if (typeof f.first_name === 'string' && f.first_name) push('first_name', `first: ${f.first_name}`);
  if (typeof f.last_name === 'string' && f.last_name) push('last_name', `last: ${f.last_name}`);
  if (typeof f.plan === 'string' && f.plan) push('plan', `plan: ${f.plan}`);
  if (typeof f.city === 'string' && f.city) push('city', `city: ${f.city}`);
  if (typeof f.age === 'number') push('age', `age: ${f.age}`);
  if (typeof f.age_min === 'number' && typeof f.age_max === 'number') {
    push('age_range', `age: ${f.age_min}–${f.age_max}`);
  } else {
    if (typeof f.age_min === 'number') push('age_min', `age ≥ ${f.age_min}`);
    if (typeof f.age_max === 'number') push('age_max', `age ≤ ${f.age_max}`);
  }
  if (typeof f.total_spent_min === 'number' && typeof f.total_spent_max === 'number') {
    push('spent_range', `spent: $${f.total_spent_min}–$${f.total_spent_max}`);
  } else {
    if (typeof f.total_spent_min === 'number') push('total_spent_min', `spent ≥ $${f.total_spent_min}`);
    if (typeof f.total_spent_max === 'number') push('total_spent_max', `spent ≤ $${f.total_spent_max}`);
  }
  if (typeof f.sort_by === 'string' && f.sort_by) {
    const desc = f.sort_order !== 'asc';
    push('sort', `sort: ${f.sort_by}`, desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />);
  }
  if (typeof f.limit === 'number') push('limit', `limit: ${f.limit}`);

  // Known keys consumed above; list any remaining ones generically so
  // we don't silently hide a filter the agent applied.
  const known = new Set([
    'email', 'first_name', 'last_name', 'plan', 'city',
    'age', 'age_min', 'age_max',
    'total_spent_min', 'total_spent_max',
    'sort_by', 'sort_order', 'limit',
    'segment_id', 'segment_name',
  ]);
  for (const [k, v] of Object.entries(f)) {
    if (known.has(k)) continue;
    if (v === '' || v === null || v === undefined) continue;
    push(k, `${k}: ${String(v)}`);
  }

  if (chips.length === 0) {
    chips.push({ key: '_default', label: 'agent search' });
  }

  return (
    <div
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
        flexWrap: 'wrap',
      }}
    >
      <span
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 4,
          fontSize: '0.78rem',
          color: '#3730a3',
          fontWeight: 600,
        }}
      >
        <Sparkles size={12} /> Filtered
      </span>
      {chips.map((chip) => (
        <span
          key={chip.key}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 4,
            padding: '3px 8px',
            borderRadius: 999,
            background: '#eef2ff',
            border: '1px solid #c7d2fe',
            color: '#3730a3',
            fontSize: '0.75rem',
            whiteSpace: 'nowrap',
          }}
        >
          {chip.icon}
          {chip.label}
        </span>
      ))}
      <button
        type="button"
        onClick={onClear}
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 4,
          border: '1px solid #c7d2fe',
          background: '#fff',
          color: '#3730a3',
          borderRadius: 999,
          padding: '3px 8px',
          fontSize: '0.75rem',
          cursor: 'pointer',
        }}
        title="Clear agent filter and show the full list"
      >
        <X size={11} /> Clear
      </button>
    </div>
  );
}

function CustomerCard({
  customer, onClick, onEdit,
}: {
  customer: Customer;
  onClick: () => void;
  onEdit: () => void;
}) {
  const fullName = useMemo(
    () => [customer.first_name, customer.last_name].filter(Boolean).join(' ') || '(no name)',
    [customer.first_name, customer.last_name],
  );
  const planClass = (customer.plan || '').toLowerCase();

  return (
    <div className="resource-card" onClick={onClick} style={{ cursor: 'pointer' }}>
      <div className="resource-card-header">
        <h3 style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <User size={16} /> {fullName}
        </h3>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          {customer.plan && (
            <span className={`status-badge plan-${planClass}`}>{customer.plan}</span>
          )}
          <button
            type="button"
            title="Edit customer"
            onClick={(e) => {
              e.stopPropagation();
              onEdit();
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

      <div className="resource-meta">
        <div className="meta-item">
          <Mail size={14} />
          <span>{customer.email}</span>
        </div>
        {customer.city && (
          <div className="meta-item">
            <MapPin size={14} />
            <span>{customer.city}</span>
          </div>
        )}
      </div>

      <div className="resource-metrics">
        <div className="metric">
          <span className="metric-label">Total spent</span>
          <span className="metric-value">
            ${formatMoney(customer.total_spent)}
          </span>
        </div>
        {customer.age != null && (
          <div className="metric">
            <span className="metric-label">Age</span>
            <span className="metric-value">{customer.age}</span>
          </div>
        )}
        {customer.last_active_date && (
          <div className="metric">
            <span className="metric-label">Last active</span>
            <span className="metric-value">{customer.last_active_date}</span>
          </div>
        )}
      </div>
    </div>
  );
}

function openEditor(customer: Customer) {
  customerFormController.openForEdit(
    {
      email: customer.email,
      first_name: customer.first_name ?? undefined,
      last_name: customer.last_name ?? undefined,
      gender: customer.gender ?? undefined,
      city: customer.city ?? undefined,
      age: customer.age ?? undefined,
      plan: customer.plan ?? undefined,
      total_spent: customer.total_spent ?? undefined,
    },
    {
      customerId: customer.customer_id,
      contextLabel: `Editing ${customer.email}`,
    },
  );
}

function CustomerDetail({ customer, onBack }: { customer: Customer; onBack: () => void }) {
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
          <RefreshButton title="Refresh customer" inline={false} />
          <button
            type="button"
            onClick={() => openEditor(customer)}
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
            <Pencil size={14} /> Edit customer
          </button>
        </div>
      </div>

      <div className="detail-header">
        <h2>
          {[customer.first_name, customer.last_name].filter(Boolean).join(' ') || '(no name)'}
        </h2>
        {customer.plan && (
          <span className={`status-badge plan-${(customer.plan).toLowerCase()}`}>
            {customer.plan}
          </span>
        )}
      </div>

      <div className="detail-section">
        <h3>Profile</h3>
        <div className="detail-grid">
          <div className="detail-item">
            <label>Customer ID</label>
            <span style={{ fontSize: '0.78rem' }}>{customer.customer_id}</span>
          </div>
          <div className="detail-item">
            <label>Email</label>
            <span>{customer.email}</span>
          </div>
          {customer.gender && (
            <div className="detail-item">
              <label>Gender</label>
              <span>{customer.gender}</span>
            </div>
          )}
          {customer.age != null && (
            <div className="detail-item">
              <label>Age</label>
              <span>{customer.age}</span>
            </div>
          )}
          {customer.city && (
            <div className="detail-item">
              <label>City</label>
              <span>{customer.city}</span>
            </div>
          )}
          {customer.plan && (
            <div className="detail-item">
              <label>Plan</label>
              <span>{customer.plan}</span>
            </div>
          )}
        </div>
      </div>

      <div className="detail-section">
        <h3>Activity</h3>
        <div className="metrics-grid">
          <div className="metric-card">
            <span className="metric-label">Total Spent</span>
            <span className="metric-value">
              ${formatMoney(customer.total_spent)}
            </span>
          </div>
          {customer.last_active_date && (
            <div className="metric-card">
              <span className="metric-label">Last Active</span>
              <span className="metric-value">{customer.last_active_date}</span>
            </div>
          )}
          {customer.registration_date && (
            <div className="metric-card">
              <span className="metric-label">Registered</span>
              <span className="metric-value">{customer.registration_date}</span>
            </div>
          )}
          {customer.updated_at && (
            <div className="metric-card">
              <span className="metric-label">Updated</span>
              <span className="metric-value" style={{ fontSize: '0.78rem' }}>
                {new Date(customer.updated_at).toLocaleString()}
              </span>
            </div>
          )}
        </div>
      </div>

      <CustomerSegmentsSection customerId={customer.customer_id} />
    </div>
  );
}

function CustomerSegmentsSection({ customerId }: { customerId: string }) {
  const [segments, setSegments] = useState<CustomerSegmentMembership[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refreshTick = useDashboard().refreshTick;

  useEffect(() => {
    let cancelled = false;
    setSegments(null);
    setError(null);
    getResourceManager()
      .listCustomerSegments(customerId)
      .then((rows) => {
        if (cancelled) return;
        setSegments(rows);
      })
      .catch((e) => {
        if (cancelled) return;
        setError(String(e));
        setSegments([]);
      });
    return () => {
      cancelled = true;
    };
  }, [customerId, refreshTick]);

  if (segments === null) {
    return (
      <div className="detail-section">
        <h3>Segments</h3>
        <p style={{ color: '#888', fontSize: '0.85rem' }}>Loading…</p>
      </div>
    );
  }

  return (
    <div className="detail-section">
      <h3>Segments {segments.length > 0 && <span style={{ color: '#888', fontWeight: 400, fontSize: '0.85rem' }}>({segments.length})</span>}</h3>
      {error && (
        <p style={{ color: '#c62828', fontSize: '0.82rem' }}>Failed to load: {error}</p>
      )}
      {!error && segments.length === 0 && (
        <p style={{ color: '#888', fontSize: '0.85rem' }}>
          This customer is not a member of any segment yet.
        </p>
      )}
      {segments.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          {segments.map((s) => (
            <button
              key={s.segment_id}
              type="button"
              onClick={() => dashboardController.focusResource('segment', s.segment_id)}
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 12,
                padding: '8px 10px',
                borderRadius: 6,
                border: '1px solid #e0e0e0',
                background: '#fafafa',
                color: '#111827',
                cursor: 'pointer',
                textAlign: 'left',
              }}
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <span style={{ fontWeight: 600, fontSize: '0.88rem', color: '#111827' }}>
                  {s.segment_name || s.segment_id}
                </span>
                {s.description && (
                  <span style={{ color: '#6b7280', fontSize: '0.78rem' }}>
                    {s.description}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 2 }}>
                {typeof s.member_count === 'number' && (
                  <span style={{ fontSize: '0.78rem', color: '#374151' }}>
                    {s.member_count.toLocaleString()} members
                  </span>
                )}
                {s.added_at && (
                  <span style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                    Added {new Date(s.added_at).toLocaleDateString()}
                  </span>
                )}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
