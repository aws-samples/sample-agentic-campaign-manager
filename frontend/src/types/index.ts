// Core types for the Agentic Campaign Manager

export interface Message {
  role: 'user' | 'assistant';
  content: string;
  structured_data?: StructuredData;
  ui_components?: Record<string, any>;
  tools_used?: ToolInfo[];
  timestamp?: string;
}

export interface StructuredData {
  ui_field?: UIField;
  agent_name?: string;
  mode?: string;
  response_format?: string;
  [key: string]: any;
}

export interface UIField {
  resource_type: 'campaign' | 'segment' | 'email_template';
  resource_id: string;
  action: 'created' | 'updated' | 'retrieved';
}

export interface ToolInfo {
  friendly_name: string;
  status: 'completed' | 'running' | 'failed';
  start_time: string;
  end_time?: string;
  name?: string;
  output?: any;
}

export interface SSEEvent {
  type: string;
  timestamp: string;
  data: any;
  _sse_event_type?: string;
  _sse_event_id?: string;
}

export interface Campaign {
  campaign_id: string;
  name: string;
  description?: string;
  status: 'draft' | 'scheduled' | 'active' | 'completed' | 'paused' | 'deleted';
  segment_id?: string;
  template_id?: string;
  email_template_name?: string;  // Actual field from DynamoDB
  from_email?: string;
  scheduling?: {
    type?: string;
    datetime?: string;
    status?: string;
    timezone?: string;
    created_at?: string;
  };
  schedule?: {  // Keep for backward compatibility
    start_date?: string;
    end_date?: string;
    frequency?: string;
  };
  execution_date?: string;
  execution_result?: {
    execution_id?: string;
    emails_sent?: number;
    emails_failed?: number;
    success_rate?: number;
    total_customers?: number;
    batches_processed?: number;
    duration_seconds?: number;
    start_time?: string;
    end_time?: string;
    execution_type?: string;
    errors?: any[];
  };
  metrics?: {
    sent?: number;
    delivered?: number;
    opened?: number;
    clicked?: number;
    bounced?: number;
  };
  created_date?: string;  // DynamoDB uses created_date
  updated_date?: string;  // DynamoDB uses updated_date
  created_at?: string;  // Keep for backward compatibility
  updated_at?: string;  // Keep for backward compatibility
}

export interface Segment {
  segment_id: string;
  name: string;
  description?: string;
  criteria?: Record<string, any>;  // Keep for backward compatibility
  sql_query?: string;  // Actual field from DynamoDB
  member_count?: number;  // Actual field from DynamoDB
  customer_count?: number;  // Alias for member_count
  status?: string;
  athena_query_execution_id?: string;
  last_refresh_date?: string;  // Track when segment was last refreshed
  last_membership_change?: string;  // ISO — bumped on every membership write; primary EDA staleness key
  refresh_error?: string;  // Set by segment_refresh Lambda when SQL fails (e.g. column rename)
  refresh_error_at?: string;  // ISO timestamp of the most recent refresh failure
  metadata?: Record<string, any>;
  created_date?: string;  // DynamoDB uses created_date, not created_at
  updated_date?: string;  // DynamoDB uses updated_date, not updated_at
  created_at?: string;  // Keep for backward compatibility
  updated_at?: string;  // Keep for backward compatibility
}

export interface Customer {
  customer_id: string;
  email: string;
  first_name?: string | null;
  last_name?: string | null;
  gender?: string | null;
  city?: string | null;
  age?: number | null;
  plan?: string | null;
  last_active_date?: string | null;
  total_spent?: number | null;
  registration_date?: string | null;
  updated_at?: string | null;
}

export interface EmailTemplate {
  template_id: string;
  name: string;
  subject: string;
  html_content: string;
  text_content?: string;
  variables?: string[];
  created_at: string;
  updated_at: string;
  /** Free-text. Step 4's KB indexes this for semantic resource search. */
  description?: string | null;
  category?: string | null;
  tags?: string[] | null;
  sync_status?: 'synced' | 'drift' | null;
}

export interface SystemStatus {
  runtime_name: string;
  status: string;
  deployment_mode: string;
  api_endpoint?: string;
  agent_count?: string;
  infrastructure_status: string;
  agents: Record<string, AgentInfo>;
  deployment_details?: Record<string, string>;
}

export interface AgentInfo {
  name: string;
  status: 'active' | 'inactive';
  description: string;
  deployment_mode: string;
}

export interface RuntimeConfig {
  runtimeArn?: string;
  apiEndpoint?: string;
  runtimeName?: string;
  status?: string;
}

export interface ConversationContext {
  session_id: string;
  timestamp: string;
  conversation_history?: Message[];
  [key: string]: any;
}

export interface CampaignConfirmationData {
  confirmation_required: boolean;
  campaign_id: string;
  action_type: 'execute_now' | 'schedule';
  schedule_time?: string;
  campaign_details: {
    name: string;
    sender_email: string;
    template_name: string;
    segment_id: string;
    segment_name: string;
    estimated_recipients: string | number;
    status: string;
  };
  validation: {
    is_valid: boolean;
    summary: {
      total_checks: number;
      passed_checks: number;
      errors_count: number;
      warnings_count: number;
    };
    errors: Array<{ check: string; message: string; details?: any }>;
    warnings: Array<{ check: string; message: string; details?: any }>;
    checks_performed: Array<{ check: string; status: string; message: string; details?: any }>;
  };
  html_preview: string;
  action_details: {
    description: string;
    recipients: string;
    sender: string;
    template: string;
  };
  error?: string;
}
