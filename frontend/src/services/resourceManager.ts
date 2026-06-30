/**
 * Resource Manager for REST API operations
 * Handles campaigns, segments, and templates via API Gateway
 */

import type { Campaign, Customer, EmailTemplate, Segment } from '../types';
import type { ChartArgs } from '../agui/components/chartTypes';

export interface CustomerListPage {
  customers: Customer[];
  count: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface CustomerListFilters {
  plan?: string;
  city?: string;
  gender?: string;
  search?: string;
}

export interface CustomerSegmentMembership {
  segment_id: string;
  segment_name: string | null;
  description: string | null;
  member_count: number | null;
  status: string | null;
  added_at: string | null;
}

/** Cached segment EDA payload returned by GET /segments/{id}/eda. The
 *  cache stores breakdown rows + chart_args (not Vega specs). Staleness
 *  compares last_membership_change_at_eda against the segments table's
 *  last_membership_change — bumped on every membership write. */
export interface SegmentEdaCache {
  segment_id: string;
  generated_at: string;
  last_membership_change_at_eda?: string;
  breakdowns: Record<string, Array<Record<string, unknown>>>;
  chart_args: ChartArgs[];
  summary_text?: string;
  member_count_at_eda?: number;
  version?: number;
  is_stale: boolean;
}

/** Cached per-campaign analytics payload returned by
 *  GET /campaigns/{id}/analytics. Same row shape as the segment EDA
 *  cache, minus the staleness key — campaigns accumulate engagement
 *  continuously, but the user owns when to regenerate. */
export interface CampaignAnalyticsCache {
  campaign_id: string;
  generated_at: string;
  breakdowns: Record<string, Array<Record<string, unknown>>>;
  chart_args: ChartArgs[];
  summary_text?: string;
  version?: number;
}

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';
const API_KEY = import.meta.env.VITE_REST_API_KEY || '';

export class ResourceManager {
  private baseUrl: string;
  private apiKey: string;

  constructor() {
    // CDK / API Gateway stage outputs carry a trailing slash; concatenating
    // `/customers/...` then yields `…/dev//customers/...` and the API
    // Gateway router 404s on the empty path segment instead of routing to
    // the resolver. Strip any trailing slashes once, here, so every
    // call site can safely prepend `/`.
    this.baseUrl = (API_BASE_URL || '').replace(/\/+$/, '');
    this.apiKey = API_KEY;

    if (!this.baseUrl) {
      console.warn('VITE_API_BASE_URL not set. Resource operations will fail.');
    }
    if (!this.apiKey) {
      console.warn('VITE_REST_API_KEY not set. API requests will be rejected.');
    }
  }

  private getHeaders(): HeadersInit {
    return {
      'Content-Type': 'application/json',
      'x-api-key': this.apiKey,
    };
  }

  // ==================== CAMPAIGN OPERATIONS ====================
  
  async getCampaign(campaignId: string): Promise<Campaign | null> {
    try {
      const response = await fetch(`${this.baseUrl}/campaigns/${campaignId}`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      return await response.json();
    } catch (error) {
      console.error('Error fetching campaign:', error);
      return null;
    }
  }

  /** Read the cached analytics payload for one campaign. 404 → no
   *  cache yet (FE shows the "Click Analyze" CTA). Same contract as
   *  getSegmentEda, minus the staleness flag. */
  async getCampaignAnalytics(
    campaignId: string,
  ): Promise<CampaignAnalyticsCache | null> {
    try {
      const response = await fetch(
        `${this.baseUrl}/campaigns/${campaignId}/analytics`,
        { headers: this.getHeaders() },
      );
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      return await response.json();
    } catch (error) {
      console.error('Error fetching campaign analytics cache:', error);
      return null;
    }
  }

  /** Write the cache row at end-of-turn. Mirrors putSegmentEda — the
   *  agent only sets summary_text via set_campaign_analytics_summary;
   *  the FE owns chart_args + breakdowns since they're already in the
   *  chart store. */
  async putCampaignAnalytics(
    campaignId: string,
    payload: {
      breakdowns: Record<string, Array<Record<string, unknown>>>;
      chart_args: ChartArgs[];
    },
  ): Promise<boolean> {
    try {
      const response = await fetch(
        `${this.baseUrl}/campaigns/${campaignId}/analytics`,
        {
          method: 'PUT',
          headers: this.getHeaders(),
          body: JSON.stringify(payload),
        },
      );
      return response.ok;
    } catch (error) {
      console.error('Error writing campaign analytics cache:', error);
      return false;
    }
  }

  /** Drop the cached analytics row. */
  async clearCampaignAnalytics(campaignId: string): Promise<boolean> {
    try {
      const response = await fetch(
        `${this.baseUrl}/campaigns/${campaignId}/analytics`,
        { method: 'DELETE', headers: this.getHeaders() },
      );
      return response.ok;
    } catch (error) {
      console.error('Error clearing campaign analytics cache:', error);
      return false;
    }
  }

  async listCampaigns(limit = 50, status?: string): Promise<Campaign[]> {
    try {
      const params = new URLSearchParams({ limit: limit.toString() });
      if (status && status !== 'all') {
        params.append('status', status);
      }
      
      const response = await fetch(`${this.baseUrl}/campaigns?${params}`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      const data = await response.json();
      return data.campaigns || [];
    } catch (error) {
      console.error('Error listing campaigns:', error);
      return [];
    }
  }

  // ==================== SEGMENT OPERATIONS ====================
  
  async getSegment(segmentId: string): Promise<Segment | null> {
    try {
      const response = await fetch(`${this.baseUrl}/segments/${segmentId}`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      return await response.json();
    } catch (error) {
      console.error('Error fetching segment:', error);
      return null;
    }
  }

  /** Read the cached EDA payload for one segment. 404 → no cache yet
   *  (FE shows the "Click Analyze" CTA); otherwise the FE renders the
   *  cached chart_args immediately and shows generated_at + a stale
   *  badge if `is_stale` is true. */
  async getSegmentEda(segmentId: string): Promise<SegmentEdaCache | null> {
    try {
      const response = await fetch(`${this.baseUrl}/segments/${segmentId}/eda`, {
        headers: this.getHeaders(),
      });
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      return await response.json();
    } catch (error) {
      console.error('Error fetching segment EDA cache:', error);
      return null;
    }
  }

  /** Write the cache row at end-of-EDA-turn. The frontend owns this
   *  write (not the agent) — every chart_args.values array is already
   *  in the chart store, so re-emitting them through the LLM at end of
   *  turn is pure latency. The agent only sets `summary_text` via its
   *  `set_eda_summary` tool earlier in the turn; the resolver
   *  preserves the existing summary when this PUT omits it. */
  async putSegmentEda(
    segmentId: string,
    payload: {
      breakdowns: Record<string, Array<Record<string, unknown>>>;
      chart_args: ChartArgs[];
      last_membership_change_at_eda?: string | null;
      member_count_at_eda?: number | null;
    },
  ): Promise<boolean> {
    try {
      const response = await fetch(`${this.baseUrl}/segments/${segmentId}/eda`, {
        method: 'PUT',
        headers: this.getHeaders(),
        body: JSON.stringify(payload),
      });
      return response.ok;
    } catch (error) {
      console.error('Error writing segment EDA cache:', error);
      return false;
    }
  }

  /** Queue an off-cycle membership refresh for one segment. Resolver
   *  async-invokes the same Lambda the hourly scheduler hits, so this
   *  returns 202 immediately — the caller polls or relies on the EDA
   *  staleness check (last_membership_change) for completion signal. */
  async refreshSegment(segmentId: string): Promise<boolean> {
    try {
      const response = await fetch(`${this.baseUrl}/segments/${segmentId}/refresh`, {
        method: 'POST',
        headers: this.getHeaders(),
        body: '{}',
      });
      return response.ok;
    } catch (error) {
      console.error('Error queueing segment refresh:', error);
      return false;
    }
  }

  /** Drop the cached EDA row. Returns true on success (or noop-success
   *  if the row already didn't exist — the resolver doesn't distinguish). */
  async clearSegmentEda(segmentId: string): Promise<boolean> {
    try {
      const response = await fetch(`${this.baseUrl}/segments/${segmentId}/eda`, {
        method: 'DELETE',
        headers: this.getHeaders(),
      });
      return response.ok;
    } catch (error) {
      console.error('Error clearing segment EDA cache:', error);
      return false;
    }
  }

  async listSegments(limit = 50, status?: string): Promise<Segment[]> {
    try {
      const params = new URLSearchParams({ limit: limit.toString() });
      if (status && status !== 'all') {
        params.append('status', status);
      }
      
      const response = await fetch(`${this.baseUrl}/segments?${params}`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      const data = await response.json();
      return data.segments || [];
    } catch (error) {
      console.error('Error listing segments:', error);
      return [];
    }
  }

  // ==================== TEMPLATE OPERATIONS ====================
  
  async getTemplate(templateId: string): Promise<EmailTemplate | null> {
    try {
      const response = await fetch(`${this.baseUrl}/templates/${templateId}`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      return await response.json();
    } catch (error) {
      console.error('Error fetching template:', error);
      return null;
    }
  }

  async getTemplatePreview(templateId: string): Promise<EmailTemplate | null> {
    try {
      const response = await fetch(`${this.baseUrl}/templates/${templateId}/preview`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      return await response.json();
    } catch (error) {
      console.error('Error fetching template preview:', error);
      return null;
    }
  }

  async listIdentities(): Promise<{ emails: string[]; domains: string[] }> {
    try {
      const response = await fetch(`${this.baseUrl}/identities`, {
        headers: this.getHeaders(),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      const data = await response.json();
      return {
        emails: Array.isArray(data.emails) ? data.emails : [],
        domains: Array.isArray(data.domains) ? data.domains : [],
      };
    } catch (error) {
      console.error('Error listing SES identities:', error);
      return { emails: [], domains: [] };
    }
  }

  // ==================== CUSTOMER OPERATIONS ====================

  async listCustomers(
    limit = 20,
    offset = 0,
    filters: CustomerListFilters = {},
  ): Promise<CustomerListPage> {
    const empty: CustomerListPage = {
      customers: [], count: 0, limit, offset, has_more: false,
    };
    try {
      const params = new URLSearchParams({
        limit: String(limit),
        offset: String(offset),
      });
      for (const [k, v] of Object.entries(filters)) {
        if (v && String(v).trim()) params.append(k, String(v).trim());
      }

      const response = await fetch(`${this.baseUrl}/customers?${params}`, {
        headers: this.getHeaders(),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      const data = await response.json();
      return {
        customers: Array.isArray(data.customers) ? data.customers : [],
        count: typeof data.count === 'number' ? data.count : 0,
        limit: typeof data.limit === 'number' ? data.limit : limit,
        offset: typeof data.offset === 'number' ? data.offset : offset,
        has_more: data.has_more === true,
      };
    } catch (error) {
      console.error('Error listing customers:', error);
      return empty;
    }
  }

  async getCustomer(customerId: string): Promise<Customer | null> {
    try {
      const response = await fetch(
        `${this.baseUrl}/customers/${encodeURIComponent(customerId)}`,
        { headers: this.getHeaders() },
      );
      if (!response.ok) {
        if (response.status === 404) return null;
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      return await response.json();
    } catch (error) {
      console.error('Error fetching customer:', error);
      return null;
    }
  }

  async listCustomerSegments(customerId: string): Promise<CustomerSegmentMembership[]> {
    try {
      const response = await fetch(
        `${this.baseUrl}/customers/${encodeURIComponent(customerId)}/segments`,
        { headers: this.getHeaders() },
      );
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      const data = await response.json();
      return Array.isArray(data.segments) ? data.segments : [];
    } catch (error) {
      console.error('Error listing customer segments:', error);
      return [];
    }
  }

  async listTemplates(limit = 50): Promise<EmailTemplate[]> {
    try {
      const params = new URLSearchParams({ limit: limit.toString() });
      
      const response = await fetch(`${this.baseUrl}/templates?${params}`, {
        headers: this.getHeaders(),
      });
      
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      
      const data = await response.json();
      return data.templates || [];
    } catch (error) {
      console.error('Error listing templates:', error);
      return [];
    }
  }
}

// Singleton instance
let resourceManagerInstance: ResourceManager | null = null;

export function getResourceManager(): ResourceManager {
  if (!resourceManagerInstance) {
    resourceManagerInstance = new ResourceManager();
  }
  return resourceManagerInstance;
}
