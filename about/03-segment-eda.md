# Segment EDA

When the user opens an existing segment (or clicks **Regenerate**), the
SPA dispatches an "Analyze segment" agent turn. The orchestrator routes
to the analytics specialist, which runs Athena breakdown queries over
the same Iceberg lake, and the agent emits one `render_chart` call per
breakdown. The SPA renders the charts inline in the segment detail
panel and writes the chart payloads to a DynamoDB cache so the next
open is a REST cache hit, not another LLM round trip.

This is the read counterpart to [segment creation](01-segment-creation.md):
creation builds the cohort, EDA profiles it.

## Resources used

| Resource | Role |
|---|---|
| Frontend `segmentEdaController` + chart store | dispatches the AG-UI turn, captures every `render_chart` tagged with this segment id |
| Orchestrator + `analytics_expert` (AgentCore) | translates intent → breakdown SQL, emits charts, writes the prose summary |
| `SegmentationConstruct` — Athena workgroup + Glue DB + S3 | breakdown queries over the Iceberg customer lake |
| `StorageConstruct` — `SegmentEdaCacheTable` (DynamoDB) | sidecar to the segments table; holds `chart_args`, `breakdowns`, `summary_text`, `last_membership_change_at_eda` |
| `ResourcesRestConstruct` — `segments_resolver` (API Gateway + Lambda) | `GET /segments/{id}/eda` (cache hit on open), `PUT /segments/{id}/eda` (chart_args + breakdowns at end of turn) |

## Flow — open segment (cache lookup)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    CFA["CloudFront (API edge)"]
    SR["segments_resolver (Lambda)"]
    DDB["DynamoDB<br/>(SegmentEdaCacheTable)"]
    Render["render cached chart_args inline,<br/>no agent call"]
    Regen["cache miss / stale / Regenerate →<br/>dispatch agent turn<br/>(see next diagram)"]

    U -- "GET /segments/{id}/eda" --> CFA
    CFA -- "forward" --> SR
    SR -- "GetItem(segment_id)" --> DDB
    DDB -- "row or miss" --> SR
    SR -- "cache row (hit) or 404 (miss)" --> U

    U -- "hit and fresh" --> Render
    U -- "miss or stale or<br/>force_refresh" --> Regen
```

## Flow — agent turn + cache write

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    AE["analytics_expert<br/>scope to segment id +<br/>filter SQL"]
    Ath["Athena"]
    S3["S3 (Iceberg lake)"]
    Chart["render_chart tool calls<br/>(≤4, source_kind=segment_eda,<br/>source_id=segment_id)"]
    CFA["CloudFront (API edge)"]
    SR["segments_resolver (Lambda)"]
    DDB["DynamoDB<br/>(SegmentEdaCacheTable)"]

    U -- "runAgent({ forwardedProps:<br/>{ segment_eda_request:<br/>{ segment_id, sql_query,<br/>force_refresh } } })" --> Orc
    Orc -- "route to analytics_expert" --> AE

    AE -- "StartQueryExecution × N<br/>(per breakdown — e.g. plan,<br/>city, age bands)" --> Ath
    Ath -- "scan Iceberg<br/>(filter SQL applied)" --> S3
    S3 -- "rows" --> Ath
    Ath -- "rows per breakdown" --> AE

    AE -- "{summary, queries: [rows...]}" --> Orc
    Orc -- "SSE — render_chart" --> Chart
    Chart -- "chart store appends<br/>to segment detail panel" --> U
    Orc -- "set_eda_summary tool —<br/>UpdateItem(segment_id, summary_text)" --> DDB

    U -- "AG-UI run ends → PUT /segments/{id}/eda<br/>(chart_args + breakdowns +<br/>last_membership_change_at_eda +<br/>member_count_at_eda)" --> CFA
    CFA -- "forward" --> SR
    SR -- "PutItem<br/>(preserves agent-written summary_text)" --> DDB
    SR -- "200" --> U
```

## Notes

- **The cache is split-write.** The agent writes only the prose summary
  (`set_eda_summary` tool → `UpdateItem`); the frontend writes the
  chart payloads (`PUT /segments/{id}/eda`) at end of turn. The
  motivation: re-emitting the full `chart_args` JSON through the LLM
  costs ~10-15s of pure output-token time per turn. The SPA already
  has the rows (it just rendered them), so it persists them itself.
  The PUT is careful to preserve any `summary_text` already written by
  the agent.
- **Charts are routed by `source_kind` + `source_id`.** Every
  `render_chart` for a segment EDA pass carries
  `source_kind='segment_eda'` and `source_id=<segment_id>`. The SPA
  chart store buckets these into the segment detail panel rather than
  the Analytics tab — same tool, different render target. Without the
  tag, charts fall through to the Analytics tab default.
- **Staleness is server-side, not client-side.** The cache row stores
  the segment's `last_membership_change` at EDA time. On open, the
  resolver compares that to the live segment row's current
  `last_membership_change` (which is bumped on every
  `replace_membership` / `apply_diff` write — segment creation, hourly
  refresh, "Refresh now") and returns `is_stale: true` on mismatch.
  The frontend then triggers a regen. `force_refresh: true` from the
  Regenerate button bypasses this check entirely.
- **Agent caps at 4 charts per turn.** `analytics_expert` is told to
  emit ≤4 `render_chart` calls regardless of how many breakdowns it
  computed. Beyond that the segment panel becomes hard to read and the
  SSE stream gets long. A typical pass emits 2-3 (plan + city + age, or
  plan + total_spent histogram).
- **Why no `cache_segment_eda` tool.** An earlier design had the agent
  call a backend tool that wrote `chart_args` to DDB. That tool is
  gone — the FE PUT replaces it for the reasons in the first bullet.
  The orchestrator's prompt explicitly tells it not to look for one.
- **Same split-write pattern is reused for per-campaign analytics.**
  [Campaign analytics](07-campaign-analytics.md) clones this design:
  `CampaignAnalyticsCacheTable`, `set_campaign_analytics_summary` for
  the prose, `PUT /campaigns/{id}/analytics` for the chart payload,
  and `source_kind='campaign_analytics' + source_id=<campaign_id>` to
  route charts into the campaign detail's Analytics tab. Two notable
  divergences: no staleness key (the user owns regeneration) and
  `render_chart` also drives navigation via
  `focusResource(type, id, 'analytics')` on the first tagged chart.
