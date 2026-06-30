# Customer profile (list + detail)

When the user opens the **Customers** tab, the SPA loads a paged list
of customers. Clicking a row opens the detail panel, which fans out to
two REST endpoints in parallel — one for the customer's own attributes,
one for the segments they belong to. This is the read-side counterpart
to [segment creation](01-segment-creation.md): the membership rows
written there are read here.

This flow is **REST-driven, not agent-driven** — the user is browsing,
not asking. The agent participates only when the user types something
in chat (covered by the segment EDA / resource-CRUD diagrams). The
auth bootstrap still applies — the JWT travels on every REST call.

## Resources used

| Resource | Role |
|---|---|
| `EdgeApiConstruct` (CloudFront API edge) | TLS, forwards `Authorization` header |
| `ResourcesRestConstruct` (API Gateway + Lambda) | three resolvers: `customers_resolver` (list + detail), `customer_segments_resolver` (segments-by-customer) |
| `SegmentationConstruct` — Athena workgroup + Glue DB | Iceberg `customers` table reads (source of truth) |
| `SegmentationConstruct` — Customer-data S3 bucket | the actual Iceberg files |
| `StorageConstruct` — `CustomerSegmentMembershipTable` (DynamoDB) | `customer_id` → `segment_id` rows (the inverse of the segment Parquet — answers "which segments is this customer in?") |
| `StorageConstruct` — `SegmentTable` (DynamoDB) | segment metadata (`name`, `member_count`, `status`) hydrated alongside membership rows |

## Flow — Customers tab list

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    CFA["CloudFront<br/>(API edge)"]
    CR["customers_resolver<br/>(Lambda)"]
    Ath["Athena"]
    S3["S3 (Iceberg lake)"]

    U -- "GET /customers?limit=20&offset=0&search=..." --> CFA
    CFA -- "forward<br/>(Authorization Bearer JWT)" --> CR
    CR -- "SELECT ... FROM customers<br/>ORDER BY registration_date DESC<br/>OFFSET ? LIMIT ?" --> Ath
    Ath -- "scan Iceberg lake" --> S3
    S3 -- "rows" --> Ath
    Ath -- "page rows" --> CR
    CR -- "200 customers" --> CFA
    CFA -- "render list" --> U
```

## Flow — detail panel (two parallel fetches)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    CFA["CloudFront<br/>(API edge)"]
    CR["customers_resolver<br/>(Lambda)"]
    CSR["customer_segments_resolver<br/>(Lambda)<br/>filter status=READY,<br/>sort added_at desc"]
    Ath["Athena"]
    S3["S3 (Iceberg lake)"]
    DDB["DynamoDB<br/>(Membership + SegmentTable)"]

    U -- "user clicks row →<br/>fan out two requests" --> CFA

    CFA -- "GET /customers/{id}" --> CR
    CR -- "SELECT ... FROM customers<br/>WHERE customer_id = ? LIMIT 1" --> Ath
    Ath -- "lookup" --> S3
    S3 -- "row" --> Ath
    Ath -- "row" --> CR
    CR -- "200 customer" --> CFA
    CFA -- "populate header + attributes" --> U

    CFA -- "GET /customers/{id}/segments" --> CSR
    CSR -- "Query MembershipTable<br/>KeyCondition customer_id = ?" --> DDB
    DDB -- "membership rows<br/>{customer_id, segment_id,<br/>added_at, ...}" --> CSR
    CSR -- "BatchGetItem SegmentTable<br/>(name, description,<br/>member_count, status)<br/>chunked, 100/req" --> DDB
    DDB -- "segment metadata" --> CSR
    CSR -- "200 segments" --> CFA
    CFA -- "render Segments badges" --> U
```

## Notes

- **Iceberg is the source of truth, the DDB customer cache is not.** The
  list and detail endpoints both query Athena over the Iceberg lake,
  *not* the customer DynamoDB cache, even though a cache exists. The
  cache is populated by the iceberg-to-DynamoDB sync Lambda on S3 events
  with a ~5-10s lag, so right after the agent creates or updates a
  customer the cache is briefly stale. Reading from Iceberg matches
  what the agent's `find_customers` skill returns and what the user
  expects to see post-mutation. The cache exists for the campaign
  executor's hot path (millions of `BatchGetItem` reads at send time),
  not for UI reads.
- **Detail panel is two parallel calls, not one join.** The customer
  row lives in Iceberg; the segments-they're-in lookup lives in
  DynamoDB. Joining server-side would mean one Lambda doing two
  different AWS calls and waiting on the slower one before responding.
  The SPA fans out instead so the customer header renders the moment
  the Iceberg query returns and the Segments badges fill in
  independently.
- **Why two DynamoDB calls for segments.** The membership table is
  keyed by `customer_id`, so a `Query` returns *just the segment ids*
  the customer belongs to. Names, status, and member counts live on
  the `SegmentTable` row. The resolver does a `BatchGetItem` to
  hydrate them in one round trip (chunked at 100/req — a hard
  DynamoDB limit). The alternative — denormalizing segment metadata
  into the membership row — would multiply the rewrite cost on every
  segment rename, and renames are common.
- **Drafts are filtered out.** The resolver drops any membership rows
  whose `SegmentTable` row reports `status != READY`. This handles the
  brief window where a segment is still executing (DRAFT) but a stale
  membership row from a previous run is still indexed. The `READY`
  filter is the join's responsibility, not the segment-create path.
- **Pagination is offset-based, not cursor-based.** The endpoint uses
  `OFFSET / LIMIT` (Athena syntax — `OFFSET` must precede `LIMIT` in
  Trino, unlike MySQL/Postgres). `has_more` is a cheap heuristic ("did
  we fill the page exactly?") to avoid a `COUNT(*)` round trip — fine
  at demo scale, would need a proper cursor at production volume.
