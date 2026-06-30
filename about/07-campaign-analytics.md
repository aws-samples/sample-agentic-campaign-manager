# Campaign engagement analytics

Three pipelines on this page: the **always-on event ingestion** that
streams SES engagement events into an S3 data lake, and two **on-demand
query** flows that share the same `analytics_expert` and `render_chart`
machinery but render to different surfaces:

- **Cross-campaign** ("pie chart of all campaigns by volume", "bounce
  trend last 14 days", "dashboard") → untagged charts land on the
  standalone **Analytics tab**.
- **Per-campaign** ("Analyze campaign X" — button on the campaign
  detail's Analytics tab, OR chat phrasing about a single campaign) →
  charts tagged `source_kind='campaign_analytics'` render on that
  campaign's own Analytics tab and cache to DynamoDB so re-opening the
  campaign is instant.

Same tool, same Athena layer; only the provenance tag differs. The
provenance tag also drives navigation — when a tagged chart arrives,
the SPA focuses the right campaign + lands on its Analytics tab in one
step regardless of where the user typed the message from.

The send side is in [immediate](05-immediate-campaign-send.md) /
[scheduled](06-scheduled-campaign-send.md) campaign send. Those pages
end at `EmailDeliveryTable` (operational record) and `EmailTags`
(analytics join key); this page picks up from where SES emits events.

## Resources used

### Ingestion (always on)

| Resource | Role |
|---|---|
| Amazon SES + `AnalyticsConstruct.sesEventDestination` | configuration set's event destination — every delivery / open / click / bounce / complaint emits an event |
| `AnalyticsConstruct` — Kinesis Data Firehose | receives the event stream, batches, converts JSON → Parquet, partitions by date |
| `AnalyticsConstruct` — Raw events S3 bucket | partitioned Parquet (`year=/month=/day=/`) |
| `AnalyticsConstruct` — Glue database + tables (`ses_events_raw`, summary views) | schema over the raw bucket; views like `campaign_summary` and `daily_summary` pre-aggregate the most common shapes |
| `AnalyticsConstruct` — Athena workgroup | analytics queries route here (separate workgroup from the segmentation Iceberg one) |
| `AnalyticsConstruct` — Athena results S3 bucket | per-query result spill |

### Query (on-demand)

| Resource | Role |
|---|---|
| Orchestrator + `analytics_expert` (AgentCore) | translates intent → SQL, runs Athena, packages rows for `render_chart` |
| `render_chart` (frontend tool) | one Vega-Lite spec per chart; `source_kind` decides where it renders + drives navigation |
| Frontend `campaignAnalyticsController` + chart store | dispatches the per-campaign agent turn from the campaign detail's Analyze button; captures every `render_chart` tagged for this campaign |
| `StorageConstruct` — `CampaignAnalyticsCacheTable` (DynamoDB) | sidecar to the campaigns table; holds `chart_args`, `breakdowns`, `summary_text` per `campaign_id`. Same shape as `SegmentEdaCacheTable` |
| `ResourcesRestConstruct` — `campaigns_resolver` (API Gateway + Lambda) | `GET /campaigns/{id}/analytics` (cache hit on open), `PUT /campaigns/{id}/analytics` (chart_args + breakdowns at end of turn), `DELETE` (Clear cache button) |

## Flow — ingestion (always on)

```mermaid
flowchart LR
    SES["Amazon SES<br/>(configuration set)"]
    FH["Kinesis Data Firehose<br/>(buffer + JSON→Parquet)"]
    S3["S3 raw events bucket<br/>(year=/month=/day=/ Parquet)"]
    Glue["Glue catalog<br/>ses_events_raw +<br/>summary views<br/>(campaign_summary, daily_summary)"]

    SES -- "per event<br/>(delivery / open / click / bounce / complaint)<br/>with EmailTags<br/>(campaign_id, execution_id, batch_number, ...)" --> FH
    FH -- "write Parquet partition" --> S3
    Glue -. "schema over same prefix;<br/>views aggregate server-side" .-> S3
```

## Flow — cross-campaign query (untagged → Analytics tab)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    AE["analytics_expert<br/>chooses breakdowns,<br/>prefers summary views<br/>over ses_events_raw"]
    Ath["Athena<br/>(analytics workgroup)"]
    Glue["Glue catalog<br/>(views over ses_events_raw)"]
    S3["S3 (raw events Parquet)"]
    Chart["render_chart tool calls<br/>(≤4, NO source_kind →<br/>Analytics tab)"]

    U -- "Pie chart of all campaigns<br/>by volume / Bounce trend<br/>last 14 days / Dashboard" --> Orc
    Orc -- "analytics_expert(...)" --> AE

    AE -- "per breakdown (≤4)<br/>StartQueryExecution" --> Ath
    Ath -- "resolve view → table" --> Glue
    Glue -- "scan Parquet<br/>(date-pruned)" --> S3
    S3 -- "rows" --> Glue
    Glue -- "rows" --> Ath
    Ath -- "result page" --> AE

    AE -- "{summary, queries: [rows...]}" --> Orc
    Orc -- "SSE — render_chart" --> Chart
    Chart -- "untagged → flips to Analytics tab,<br/>chart store appends" --> U
    Orc -- "SSE — text reply<br/>(prose summary)" --> U
```

## Flow — per-campaign query + cache (tagged → campaign Analytics tab)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    AE["analytics_expert<br/>scope to campaign_id"]
    Ath["Athena<br/>(analytics workgroup)"]
    Glue["Glue + summary views"]
    S3["S3 (raw events Parquet)"]
    Chart["render_chart tool calls<br/>(≤4, source_kind=campaign_analytics,<br/>source_id=campaign_id)<br/>→ focusResource('campaign', id, 'analytics')"]
    CFA["CloudFront (API edge)"]
    CR["campaigns_resolver (Lambda)"]
    DDB["DynamoDB<br/>(CampaignAnalyticsCacheTable)"]

    U -- "GET /campaigns/{id}/analytics<br/>(open campaign Analytics tab)" --> CFA
    CFA -- "forward" --> CR
    CR -- "GetItem(campaign_id)" --> DDB
    DDB -- "row or 404" --> CR
    CR -- "cache row OR 404 (CTA)" --> U

    U -- "click Analyze campaign /<br/>chat: 'analyze campaign X'<br/>runAgent({ forwardedProps:<br/>{ campaign_analytics_request:<br/>{ campaign_id, force_refresh } } })" --> Orc
    Orc -- "route to analytics_expert" --> AE

    AE -- "StartQueryExecution × N<br/>WHERE campaign_id = ?" --> Ath
    Ath -- "scan Parquet<br/>(date + tag pruned)" --> S3
    S3 -- "rows" --> Ath
    Ath -- "rows" --> AE

    AE -- "{summary, queries: [rows...]}" --> Orc
    Orc -- "SSE — render_chart<br/>(tagged)" --> Chart
    Chart -- "tagged → focusResource navigates,<br/>chart store appends to<br/>campaign Analytics tab" --> U
    Orc -- "set_campaign_analytics_summary tool —<br/>UpdateItem(campaign_id, summary_text)" --> DDB

    U -- "AG-UI run ends → PUT /campaigns/{id}/analytics<br/>(chart_args + breakdowns)" --> CFA
    CFA -- "forward" --> CR
    CR -- "PutItem<br/>(preserves agent-written summary_text)" --> DDB
    CR -- "200" --> U
```

## Notes

- **Routing is by `source_kind`, navigation is by `source_kind`.** Every
  `render_chart` for a per-campaign run carries
  `source_kind='campaign_analytics'` and `source_id=<campaign_id>`. The
  SPA chart store buckets these into the campaign detail's Analytics
  tab. The frontend tool handler also calls
  `dashboardController.focusResource('campaign', id, 'analytics')` on
  the first tagged chart — that's how chat-driven "analyze campaign X"
  from any tab lands the user on the right detail tab without a
  separate nav tool. Untagged charts continue to flip the standalone
  Analytics tab, and `source_kind='segment_eda'` charts route into
  segment detail (covered by [segment EDA](03-segment-eda.md)).
- **Three surfaces, one tool.** `render_chart` is the only chart-emit
  surface. Per-campaign charts, segment EDA charts, and standalone
  Analytics charts are distinguished only by `source_kind` /
  `source_id`. Adding a fourth surface in the future is a one-line
  enum addition + a tagged subscriber, not a new tool.
- **The per-campaign cache is split-write — same shape as segment EDA.**
  The agent writes only the prose summary
  (`set_campaign_analytics_summary` tool → `UpdateItem`); the SPA
  writes the chart payloads (`PUT /campaigns/{id}/analytics`) at end
  of turn. Re-emitting `chart_args` JSON through the LLM costs
  ~10-15s of pure output-token time; the SPA already has the rows it
  rendered, so it persists them itself. The PUT preserves any
  `summary_text` already written by the agent. See
  [segment EDA](03-segment-eda.md) for the original motivation —
  per-campaign analytics inherited the pattern verbatim.
- **No staleness key — user owns regeneration.** Unlike segment EDA
  (where membership churn invalidates the cache automatically), SES
  engagement keeps accumulating but the cache row has no
  `last_event_at_eda` / staleness comparison. The campaign detail
  surfaces a **Regenerate** button so the user decides when to refresh,
  and a **Clear cache** button to drop the row entirely. This avoids
  paging users with "your analytics are stale" every time a single
  open event lands.
- **"No data yet" is a real branch.** When the user clicks Analyze on
  a campaign that hasn't sent (or whose SES events haven't landed),
  the agent emits zero `render_chart` calls and replies with one short
  sentence — the SPA's empty state surfaces the message. The cache row
  isn't written; the next click runs again.
- **Agent caps at 4 charts per turn.** Same as segment EDA — hard upper
  bound across all three surfaces. The agent picks the most informative
  breakdowns and relays the rest as prose.
- **Prefer pre-aggregated views.** `campaign_summary`, `daily_summary`,
  etc. are Glue views over `ses_events_raw`. They're cheaper and
  faster than computing the same aggregations from raw events on every
  turn. The agent's prompt tells it to reach for views first; the raw
  table is for one-off questions only.
- **SES events join to campaigns by tag, not by ID lookup.** The send
  pipeline writes `EmailTags=[{campaign_id}, ...]` on every
  `SendEmail`. SES propagates those tags onto every downstream event,
  and per-campaign queries `WHERE campaign_id = ?` directly. There's
  no separate "deliveries" table to join against — Firehose is
  authoritative for engagement, `EmailDeliveryTable` is operational
  only.
- **`nav_command.tab` is the cross-cutting nav signal.** A specialist
  yielding `nav_command{type:'campaign', id, action:'focus',
  tab:'analytics'}` is the canonical way for a backend tool to land
  the user on a specific sub-tab. The render_chart handler uses the
  same mechanism via `dashboardController.focusResource(type, id, tab)`
  — both routes converge on `DashboardSnapshot.focusedTab`, consumed
  by `CampaignList` on focus and cleared via `consumeFocus()`.
