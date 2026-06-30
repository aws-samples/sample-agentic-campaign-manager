# Segment creation

The user describes a customer cohort in chat (e.g. *"Premium customers
in Hamburg with > 5 orders"*); the agent turns it into SQL, runs a
preview Athena query, and shows the user a **confirm-and-save** dialog
with the total match count + a sample of 25 rows. Only on the user's
explicit click does the agent commit — writing the segment row, running
the full `SELECT customer_id`, and populating the membership index.
Cancel = nothing persists. Membership stays fresh thereafter via an
hourly refresh Lambda (and a manual "Refresh now" button on the
segment detail panel).

Assumes [auth bootstrap](00-auth-bootstrap.md) has already happened —
the agent has a turn.

## Resources used

| Resource | Role |
|---|---|
| Orchestrator + `customer_segmentation_expert` (AgentCore) | translates intent → SQL, drives the preview-then-commit flow |
| HITL `confirm_segment_create` (frontend tool) | preview-and-save dialog: SQL + count + sample-rows table; Save / Cancel buttons |
| HITL `select_option` (frontend tool) | "create new vs. pick existing" disambiguation when the user names criteria not an id |
| `StorageConstruct` — `SegmentTable` (DynamoDB) | segment row (id, name, description, SQL, status, member_count, last_membership_change, refresh_error) |
| `SegmentationConstruct` — Athena workgroup + Glue DB | runs the preview query and the commit-time `SELECT customer_id` |
| `SegmentationConstruct` — Customer-data S3 bucket | Iceberg customer lake (read) |
| `StorageConstruct` — `CustomerSegmentMembershipTable` (DynamoDB) | source of truth for the recipient list. PK `(customer_id, segment_id)` for "what segments is customer Y in?"; GSI `segment-customers-index` for "who's in segment X?" |
| `SegmentRefreshConstruct` (Lambda + EventBridge) | hourly rule → scheduler → per-segment refresh Lambda; same Lambda is async-invoked by the SPA's "Refresh now" button via `POST /segments/{id}/refresh` |

## Flow — preview (no DB writes)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    Seg["customer_segmentation_expert<br/>validate SQL +<br/>analyze complexity"]
    Ath["Athena"]
    S3["S3<br/>(Iceberg customer lake)"]
    HITL["confirm_segment_create<br/>(HITL dialog —<br/>SQL + count + 25 rows)"]

    U -- "'Premium customers in Hamburg<br/>with > 5 orders,<br/>save as HH-Premium'" --> Orc
    Orc -- "create_segment_tool<br/>(name, description, sql,<br/>confirm_create=true,<br/>confirmed=false)" --> Seg

    Seg -- "validate SQL syntax" --> Seg
    Seg -- "StartQueryExecution<br/>SELECT c.*, COUNT(*) OVER ()<br/>FROM (&lt;user sql&gt;) JOIN customers<br/>LIMIT 25" --> Ath
    Ath -- "scan Iceberg" --> S3
    S3 -- "matching rows" --> Ath
    Ath -- "≤25 rows + total_count" --> Seg

    Seg -- "SkillResponse{<br/>confirmation_required=true,<br/>preview_count, preview_customers}" --> Orc
    Orc --> HITL
    HITL -- "Cancel → 'Cancelled.' Stop.<br/>Confirm → confirmed=true" --> Orc
```

## Flow — commit (after user confirms)

```mermaid
flowchart LR
    Orc["Orchestrator"]
    Seg["customer_segmentation_expert"]
    Ath["Athena"]
    S3["S3<br/>(Iceberg customer lake)"]
    DDB["DynamoDB<br/>(SegmentTable +<br/>MembershipTable)"]
    U(["Browser (SPA)"])

    Orc -- "create_segment_tool<br/>(same args + confirmed=true)" --> Seg

    Seg -- "PutItem segment (status=DRAFT)<br/>ConditionExpression:<br/>attribute_not_exists" --> DDB

    Seg -- "auto_execute=true (default)<br/>StartQueryExecution<br/>SELECT customer_id<br/>FROM (&lt;user sql&gt;)" --> Ath
    Ath -- "scan Iceberg" --> S3
    S3 -- "matching rows" --> Ath
    Ath -- "paginated customer_id rows" --> Seg

    Seg -- "BatchWrite membership<br/>(customer_id, segment_id,<br/>segment_name, added_at)" --> DDB
    Seg -- "UpdateItem segment<br/>(status=READY, member_count,<br/>last_membership_change=now)" --> DDB

    Seg -- "SkillResponse{segment_id,<br/>status=READY, member_count,<br/>nav_command}" --> Orc
    Orc -- "SSE — text reply +<br/>nav_command(segment, CREATED)" --> U
    U -. "open Segments tab →<br/>segment detail panel" .-> U
```

## Flow — hourly refresh + manual refresh

```mermaid
flowchart LR
    EB["EventBridge<br/>rate(1 hour)"]
    Sched["segment_refresh_scheduler<br/>(Lambda — scan ready segments,<br/>fan out async invokes)"]
    Refresh["segment_refresh<br/>(Lambda — per segment,<br/>reserved concurrency 20)"]
    Ath["Athena"]
    S3["S3 (Iceberg lake)"]
    DDB["DynamoDB<br/>(SegmentTable + MembershipTable)"]
    U(["Browser (SPA)"])
    APIG["API Gateway<br/>(POST /segments/{id}/refresh)"]
    SR["segments_resolver<br/>(Lambda)"]

    EB -- "hourly trigger" --> Sched
    Sched -- "Scan SegmentTable<br/>(status=ready)" --> DDB
    Sched -- "lambda:Invoke (Event)<br/>{segment_id}" --> Refresh

    U -- "'Refresh now' button" --> APIG
    APIG --> SR
    SR -- "lambda:Invoke (Event)<br/>{segment_id}" --> Refresh

    Refresh -- "SELECT customer_id<br/>FROM (&lt;segment sql&gt;)" --> Ath
    Ath -- "scan Iceberg" --> S3
    S3 -- "rows" --> Ath
    Ath -- "new_ids" --> Refresh

    Refresh -- "GSI Query segment-customers-index<br/>→ old_ids" --> DDB
    Refresh -- "BatchWrite adds (PUT) +<br/>removes (DELETE)<br/>UpdateItem segment<br/>last_membership_change=now,<br/>member_count" --> DDB
```

On Athena failure the per-segment Lambda writes `refresh_error` /
`refresh_error_at` onto the segment row instead; the SPA's segment
detail panel reads these and shows a yellow banner. The next
successful refresh clears the fields.

## Notes

- **Preview-then-commit, two calls to one tool.** `create_segment_tool`
  is called twice: first with `confirmed=false` (default) for the
  preview pass, then with `confirmed=true` after the user clicks Save.
  The first call costs one Athena scan and writes nothing. Cancel from
  the dialog leaves zero state — no DRAFT row, no membership rows.
  This replaces the older auto-create flow where a misnamed segment
  could land in DRAFT before the user noticed.
- **Single preview query, count and rows together.** `COUNT(*) OVER ()`
  on the JOIN-to-customers query returns the total match count
  alongside each sample row, so we get both with one Iceberg scan
  rather than running a separate `SELECT COUNT(*)`.
- **Two structural guards on `create_segment_tool`.** `confirm_create`
  is the *agent's* commitment that this is a real save intent (not a
  browse or a stat) — without it the call refuses with a hint to use
  `find_customers_tool` or `analytics_expert` instead. `confirmed` is
  the *user's* dialog click. Both have to be true for a write.
- **`SELECT customer_id`, not `UNLOAD`.** On commit, the skill wraps
  the user's query in `SELECT customer_id FROM (<user sql>)` and
  streams the rows back via paginated `get_query_results` — there's no
  parquet on the hot path. Membership rows in DynamoDB are the
  authoritative answer to *"who is in segment X?"*; the GSI flip on
  the same table answers *"which segments is customer Y in?"* for the
  customer panel.
- **Snapshot-replace on creation; diff on hourly refresh.** Creation
  goes through `replace_membership` (delete every row tagged with this
  `segment_id`, then BatchWrite the new set) — simple, idempotent, and
  fine when the segment is new. The hourly refresh goes through
  `apply_diff` (computes adds/removes via set arithmetic) — a typical
  100k-member segment with ~50 churning rows writes ~50 DDB items, not
  200k.
- **`last_membership_change` is the freshness key.** Bumped on every
  `replace_membership` / `apply_diff` write. The EDA cache stamps it
  at generation time; on next open the resolver compares the snapshot
  to the live segment row's value and serves `is_stale: true` on
  mismatch (see [segment EDA](03-segment-eda.md)). `updated_date`
  reflects user-initiated metadata edits and is no longer used for
  staleness.
- **Refresh failures don't block other segments.** A bad SQL (e.g.
  references a renamed column) writes `refresh_error` on the segment
  row and the per-segment Lambda returns. Other segments continue
  refreshing on schedule; the SPA shows a banner with a link to fix
  the SQL. The next successful refresh clears the error.
- **Reserved concurrency on `segment_refresh` is 20.** Caps how many
  Athena queries run at once across the hourly fan-out so the
  workgroup quota isn't blown. With ~5s avg query time, a thousand
  segments still finish in ~5 minutes wall-clock.
- **Pick-existing-or-create-new.** When the user describes criteria
  rather than an id, the orchestrator first lists candidates and offers
  `select_option`. `create_segment_tool` is only called on an explicit
  "create" decision; the structural guard refuses without it.
- **`SegmentEdaCacheTable` is *not* written here.** Creation does not
  populate the EDA cache — that lands on the first "Analyze segment"
  click. See [segment EDA](03-segment-eda.md).
