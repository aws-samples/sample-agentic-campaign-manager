# KB-backed resource search

Semantic lookup across the user's resources — *"find the segment I made
yesterday"*, *"the welcome email template"*, *"that Black Friday
campaign"*. Two pipelines: a **write path** that keeps a Bedrock
Knowledge Base in sync with DynamoDB on every resource change, and a
**read path** that lets each `*_expert` skill mix KB hits with a
DDB-only fallback leg.

This page only applies when the `enableKnowledgeBase` CDK context flag
is on (`make deploy` enables it; raw `cdk deploy` does not). The
relevant constructs and `search_*` tools are absent on a no-KB deploy;
the agents fall back to plain DDB lookups and the rest of the system
is unaffected.

## Resources used

### Write path

| Resource | Role |
|---|---|
| `StorageConstruct` — `CampaignTable`, `SegmentTable`, `EmailTemplateMetadataTable` (DynamoDB Streams) | source of every change |
| `KbSyncConstruct` — `kb-sync` Lambda | one Lambda subscribed to all three streams; renders each row to a `.txt` body + `.metadata.json` sidecar |
| `KbSyncConstruct` — debouncer SQS queue | collapses bursts so a flurry of edits triggers one ingestion job, not N |
| `KbSyncConstruct` — `kb-ingest-debouncer` Lambda | drains the SQS queue, calls `bedrock-agent:StartIngestionJob` |
| `KnowledgeBaseConstruct` — KB source S3 bucket | authoritative document store the KB ingestion reads |
| `KnowledgeBaseConstruct` — Bedrock Knowledge Base | indexes the bucket on each ingestion job |
| `KnowledgeBaseConstruct` — OpenSearch Serverless collection + index | vector store backing the KB; index is created via `AWS::OpenSearchServerless::CollectionIndex` with `resource_type` / `status` / `owner` mapped as `text + .keyword` subfields so Bedrock's server-side filters resolve to the `.keyword` path (mirroring the dual mapping Bedrock auto-creates for fields it manages itself) |

### Read path

| Resource | Role |
|---|---|
| Specialist `*_expert` skills | each `search_*` tool runs **two legs in parallel** — one against the KB, one against DDB scan/index |
| Bedrock `bedrock-agent-runtime:Retrieve` | hybrid (vector + BM25) search, scoped server-side by `resource_type` (+ optional `status`) so only that resource's docs are ranked |
| DDB legs | exact-match scans on name / tags / common fields; fallback when KB is slow / down / disabled |

## Flow — write path

```mermaid
flowchart LR
    subgraph DDB["DynamoDB Streams"]
        CT["CampaignTable"]
        ST["SegmentTable"]
        TT["EmailTemplateMetadataTable"]
    end

    KS["kb-sync Lambda<br/>(one fn, three streams)"]
    SES2["SES GetEmailTemplate<br/>(template body for embedding)"]
    KBS3["KB source S3 bucket<br/>(.txt + .metadata.json per row)"]
    Q["Debouncer SQS queue"]
    DB["kb-ingest-debouncer Lambda"]
    KB["Bedrock Knowledge Base"]
    OSS["OpenSearch Serverless<br/>(vector + BM25)"]

    CT -- "INSERT / MODIFY / REMOVE" --> KS
    ST -- "INSERT / MODIFY / REMOVE" --> KS
    TT -- "INSERT / MODIFY / REMOVE" --> KS

    KS -. "templates only,<br/>body for embedding" .-> SES2
    SES2 -. body .-> KS
    KS --> KBS3
    KS -- "notify (resource_type, id)" --> Q
    Q --> DB
    DB -- "StartIngestionJob<br/>(throttled, debounced)" --> KB
    KB --> OSS
    KB -- "reads documents" --> KBS3
```

## Flow — read path

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    Spec["Specialist (e.g. customer_segmentation_expert)<br/>search_*_tool fans out KB leg + DDB leg in parallel"]
    KB["Bedrock KB<br/>bedrock-agent-runtime:Retrieve<br/>(hybrid vector + BM25)"]
    OSS["OpenSearch Serverless<br/>(vector + text index)"]
    DDB["DynamoDB<br/>(resource table)"]
    Merge["Merge<br/>KB ids first (relevance order)<br/>DDB-only ids appended at tail"]
    Hydrate["BatchGetItem<br/>(hydrate full rows)"]

    U -- "find any segments<br/>about Hamburg premium" --> Orc
    Orc -- "find / search Hamburg premium" --> Spec

    Spec -- "KB leg<br/>filter: resource_type = X<br/>(+ optional status)" --> KB
    KB --> OSS
    OSS -- "ranked hits scoped to resource_type" --> KB
    KB -- "ranked hits" --> Spec

    Spec -- "DDB leg (always runs)" --> DDB
    DDB -- "exact-match ids<br/>(name / tags)" --> Spec

    Spec --> Merge
    Merge --> Hydrate
    Hydrate -- "BatchGetItem" --> DDB
    DDB -- "rows" --> Hydrate
    Hydrate -- "SkillResponse + nav_command" --> Orc
    Orc -- "SSE: text reply +<br/>nav_command (refresh list)" --> U
```

## Notes

### Walkthrough — *"find any segments about Hamburg premium"*

The diagram is mechanical; this is the same flow narrated end-to-end so
you can see what each box does. Same shape for `search_campaigns` and
`search_templates`.

1. User types in chat: *"find any segments about Hamburg premium
   customers"*.
2. Agent routes to `customer_segmentation_expert` → `search_segments`
   skill.
3. **In parallel**, both legs run against the segments table:
   - **KB leg** returns ranked `segment_id`s scoped to
     `resource_type=segment` — e.g.
     `[segVIP-North, segPremiumDE, segHamburgVIP]` (semantic /
     hybrid).
   - **DDB leg** pulls the 80 most-recent segments and keeps the rows
     whose `name` or `description` literally contains *"hamburg"* or
     *"premium"* — e.g. `[segHamburgVIP, segPremiumQ4]` (substring).
4. **Merge:**
   `[segVIP-North, segPremiumDE, segHamburgVIP, segPremiumQ4]` — KB
   order at the head, `segPremiumQ4` is the DDB-only tail-add,
   `segHamburgVIP` was in both and is deduped.
5. **`BatchGetItem`** on those 4 ids against the segments table → 4
   full rows.
6. **Filter:** `segVIP-North` was deleted yesterday — drop it. 3 rows
   left.
7. **Return** those 3 rows to the agent → agent relays count + names
   in chat → dashboard's segments list refreshes via `nav_command`.

Two things the diagram doesn't make obvious:

- The agent never sees the candidate pool. Merge + hydrate happen
  inside the skill; the agent receives the final hydrated rows.
- Both legs feed the *same* `BatchGetItem` step — there's no separate
  "decide who wins" handoff. Merge is mechanical (KB first, DDB-only
  tail-appended) and hydrate runs against whatever ids survived.

### Design notes

- **Write path is debounced, not synchronous.** A row change does NOT
  immediately appear in KB results. The flow is: Stream → Lambda
  writes the source doc → SQS notify → debouncer collapses bursts →
  one ingestion job per debounce window. Effective freshness is on the
  order of seconds to a minute. The orchestrator and specialists treat
  KB as a *recall* aid, not a source of truth — the DDB leg of the
  read path is what catches a row that's already saved but not yet
  indexed.
- **Filters run server-side and narrow the search radius before
  ranking.** Each `search_*` tool passes
  `{equals: {key: "resource_type", value: <type>}}` (and optionally the
  same on `status`) to Bedrock's `Retrieve` API. Bedrock resolves the
  filter against the `.keyword` subfield in the OSS index, so hybrid
  scoring only happens within that resource type's documents. This
  matters whenever the corpus is skewed across resource types: if you
  have 100 "Welcome" *campaigns* and 3 "Welcome" *templates*, a search
  from the Templates tab still returns the templates at the top — they
  only compete against other templates, not against the global
  "welcome" pool. The schema is declared via
  `AWS::OpenSearchServerless::CollectionIndex`'s raw `IndexSchema` as
  `text + fields.keyword` for each filterable field (mirroring the
  dual mapping Bedrock auto-creates for the fields it manages itself,
  e.g. `resource_id`). The older `AWS::OpenSearchServerless::Index`
  doesn't expose this shape and was the reason an earlier version of
  this codebase had to post-filter in Python.
- **KB ranks first; DDB ids tail-appended.** The merge keeps KB
  relevance ordering at the head of the result list, then appends any
  ids the DDB leg saw that KB didn't. This handles the brief window
  where a just-created row is in DDB but not yet indexed, while still
  giving the user "best match first" ordering when KB is healthy.
- **Either leg can fail without nuking the call.** Both legs run in a
  thread pool with a 6-second timeout. KB error / timeout → empty
  list, DDB result wins. DDB error / timeout → empty list, KB result
  wins. The skill never returns an error from a search just because
  one leg was slow; the worst case degrades to the surviving leg.
- **Templates index their body, not just metadata.** The `kb-sync`
  Lambda calls `sesv2:GetEmailTemplate` for templates so the embedded
  body (subject + HTML + text, capped at 16 KB) is part of what the KB
  embeds. This is what makes *"the template that mentions free
  shipping"* findable. Disable with `KB_INDEX_TEMPLATE_BODY=false` if
  the SES read costs spike.
- **REMOVEs tombstone, ingestion catches up.** A delete from any of
  the three source tables tells `kb-sync` to delete the `.txt` +
  `.metadata.json` from the KB bucket. The next `StartIngestionJob`
  removes the doc from the index — there's no immediate eviction. In
  practice the read path's `status` server-side filter (`status =
  active`) catches deleted rows for the few seconds before the index
  catches up.
