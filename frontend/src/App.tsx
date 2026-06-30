import { forwardRef, useMemo } from 'react';
import { BarChart3, Folder, FileText, Mail, Users } from 'lucide-react';
import {
  CopilotKitProvider,
  CopilotChat,
  defineToolCallRenderer,
} from '@copilotkit/react-core/v2';
import { z } from 'zod';
import { ToolCallStatusCard } from './agui/components/ToolCallStatus';
import { HITLForms } from './agui/components/HITLForms';
import { NavigationConsumer } from './agui/components/NavigationConsumer';
import { SessionPersistence } from './agui/components/SessionPersistence';
import { InnerToolConsumer } from './agui/components/InnerToolConsumer';
import { VerboseToolToggle } from './agui/components/VerboseToolToggle';
import { useHitlPending, useAgentRunning } from './agui/hitlGate';
// NewConversationButton renders inside AuthGate's top bar.
// v2's stylesheet (Tailwind utilities + structural rules); our overrides
// in App.css then re-skin the bits that look bad in v2's defaults.
// Don't load v1's stylesheet — v2's emitted DOM is structurally different,
// so v1 selectors only match a subset and produce inconsistent results.
import '@copilotkit/react-ui/v2/styles.css';

// Chat panel docked on the right via normal flex layout (NOT CopilotSidebar
// v2's fixed-position overlay, which sets document.body.style.marginInlineEnd
// at runtime and overlays our top bar). Plain in-flow panel sits next to
// the dashboard like AWSPricingAgent's calculator pane.
const CHAT_PANEL_WIDTH = 420;

// Hide the "+" / attachments menu in the chat input until step 6 lands HITL
// + file attachments. This also silences the Radix forwardRef warning that
// AddMenuButton triggers in CopilotKit 1.59.x. Passed as slot-config props
// — CopilotChatView's `input` slot accepts a partial-props object.

// Custom textarea slot that disables itself while the agent is busy:
// either an HITL form is pending OR a turn is mid-flight. Without this
// gate, the user can send a follow-up before the previous turn
// finishes; AG-UI queues the message and the agent's thinking ends up
// replying to the wrong prompt (or deadlocks on a pending HITL).
const HitlAwareTextArea = forwardRef<
  HTMLTextAreaElement,
  React.TextareaHTMLAttributes<HTMLTextAreaElement>
>(function HitlAwareTextArea(props, ref) {
  const hitlBlocked = useHitlPending();
  const agentRunning = useAgentRunning();
  const blocked = hitlBlocked || agentRunning;
  let placeholder = props.placeholder;
  if (hitlBlocked) placeholder = 'Respond to the form above to continue…';
  else if (agentRunning) placeholder = 'Working… please wait';
  return (
    <textarea
      ref={ref}
      {...props}
      disabled={blocked || props.disabled}
      placeholder={placeholder}
    />
  );
});

const CHAT_INPUT_SLOT = {
  addMenuButton: () => null,
  textArea: HitlAwareTextArea,
} as const;

// One wildcard renderer for every tool call (frontend + backend) so
// chat shows a uniform pill — including for `render_chart`. The chart
// itself doesn't render in chat; the tool's handler appends it to the
// chart store and AnalyticsList renders it on the Analytics tab.
const TOOL_CALL_RENDERERS = Object.freeze([
  defineToolCallRenderer({
    name: '*',
    args: z.any(),
    render: ToolCallStatusCard as never,
  }),
]) as ReturnType<typeof defineToolCallRenderer>[];
import {
  AnalyticsList,
  AuthGate,
  CampaignList,
  CustomerList,
  SegmentList,
  TemplateList,
} from './components';
import { makeAgent } from './services/agentClient';
import { useDashboardContext } from './agui/state';
import { dashboardController, useDashboard } from './agui/dashboardController';
import { useFrontendTools } from './agui/tools';
import './App.css';

function Dashboard() {
  const { tab, filters } = useDashboard();
  // Push what the user is looking at to the agent so `state_context_builder`
  // sees it on every turn. Tabs and filters are independent context items —
  // the agent should be able to read either without parsing a blob.
  useDashboardContext('visible_tab', tab);
  useDashboardContext('active_filters', filters, {
    enabled: Object.keys(filters).length > 0,
  });

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="sidebar-header">
          <h1>Agentic Campaign Manager</h1>
          <p>Multi-Agent System</p>
        </div>
        <div className="sidebar-content">
          <div className="sidebar-section">
            <h2>Resources</h2>
            <button
              className={`sidebar-button${tab === 'campaigns' ? ' active' : ''}`}
              onClick={() => dashboardController.setTab('campaigns')}
            >
              <Folder size={18} /> Campaigns
            </button>
            <button
              className={`sidebar-button${tab === 'segments' ? ' active' : ''}`}
              onClick={() => dashboardController.setTab('segments')}
            >
              <FileText size={18} /> Segments
            </button>
            <button
              className={`sidebar-button${tab === 'templates' ? ' active' : ''}`}
              onClick={() => dashboardController.setTab('templates')}
            >
              <Mail size={18} /> Templates
            </button>
            <button
              className={`sidebar-button${tab === 'customers' ? ' active' : ''}`}
              onClick={() => dashboardController.setTab('customers')}
            >
              <Users size={18} /> Customers
            </button>
            <button
              className={`sidebar-button${tab === 'analytics' ? ' active' : ''}`}
              onClick={() => dashboardController.setTab('analytics')}
            >
              <BarChart3 size={18} /> Analytics
            </button>
          </div>
        </div>
      </aside>

      <main className="main-content">
        <header className="chat-header">
          <h1>
            {tab === 'campaigns' ? '📊 Campaigns'
              : tab === 'segments' ? '🎯 Segments'
              : tab === 'templates' ? '📧 Email Templates'
              : tab === 'analytics' ? '📈 Analytics'
              : '👥 Customers'}
          </h1>
          <p style={{ color: '#888', fontSize: '0.8rem', margin: 0 }}>
            Pick a resource on the left or drive workflows from the chat on the right.
          </p>
        </header>
        <div className="dashboard-body">
          {tab === 'campaigns' && <CampaignList />}
          {tab === 'segments' && <SegmentList />}
          {tab === 'templates' && <TemplateList />}
          {tab === 'customers' && <CustomerList />}
          {tab === 'analytics' && <AnalyticsList />}
        </div>
      </main>
    </div>
  );
}

/**
 * Sibling of <Dashboard>. Lives inside <CopilotKitProvider> so
 * `useFrontendTool` can register; renders nothing.
 */
function FrontendTools() {
  useFrontendTools();
  return null;
}

export default function App() {
  // makeAgent reads VITE_AGENT_RUNTIME_URL once and the agent instance
  // attaches a fresh Bearer per request via requestInit override. Memoize
  // so React doesn't churn it on re-render.
  const agents = useMemo(() => ({ default: makeAgent() }), []);

  return (
    <AuthGate>
      <CopilotKitProvider
        agents__unsafe_dev_only={agents}
        // Coalesce STATE_DELTA / message-stream notifications during long
        // streaming responses so the dashboard doesn't thrash. Per-hook
        // `useAgent({throttleMs})` overrides this fallback.
        defaultThrottleMs={100}
        renderToolCalls={TOOL_CALL_RENDERERS}
      >
        <FrontendTools />
        <HITLForms />
        <NavigationConsumer />
        <SessionPersistence />
        {/* Tool-trace plumbing: collects inner specialist tool calls
            so ToolCallStatusCard can render them under each expert
            pill, plus a small dev toggle for verbose timestamps. */}
        <InnerToolConsumer />
        <VerboseToolToggle />
        <div className="page">
          <Dashboard />
          <aside className="chat-panel" style={{ width: CHAT_PANEL_WIDTH }}>
            <CopilotChat
              agentId="default"
              input={CHAT_INPUT_SLOT}
              labels={{
                chatInputPlaceholder: 'Ask about email marketing…',
                welcomeMessageText: 'Ask me about campaigns, segments, templates, or analytics.',
              }}
            />
          </aside>
        </div>
      </CopilotKitProvider>
    </AuthGate>
  );
}
