"""
Analytics Agent for AI-powered Email Marketing System.

This agent uses the Agents-as-Tools pattern with BedrockAgentCoreApp,
integrating AnalyticsSkill through @tool decorated wrapper functions.
Refactored to use Athena-based SES analytics pipeline instead of CloudWatch.
"""

import json
from typing import Any, Dict, Optional
from strands import Agent, tool

# Import centralized configuration
try:
    from .config import make_model
except ImportError:
    try:
        from config import make_model
    except ImportError:
        from src.agents.config import make_model

# Import skill
try:
    from ..skills.analytics_skill import AnalyticsSkill
except ImportError:
    try:
        from skills.analytics_skill import AnalyticsSkill
    except ImportError:
        from src.skills.analytics_skill import AnalyticsSkill

# Initialize skill once (outside handler for Lambda efficiency)
analytics_skill = AnalyticsSkill()

# Lazy first-call init: a module-load `asyncio.run(...)` raises inside
# the runtime's already-running loop and the discovery (sample rows,
# enum values, partition formats) never populates the schema cache.
# We init on the first tool call instead, gated so it runs exactly once.
import asyncio
_analytics_init_lock = asyncio.Lock()
_analytics_initialized = False

async def _ensure_analytics_initialized():
    global _analytics_initialized
    if _analytics_initialized:
        return
    async with _analytics_init_lock:
        if _analytics_initialized:
            return
        try:
            await analytics_skill.initialize_skill()
        except Exception as e:
            print(f"Warning: Failed to initialize analytics skill: {e}")
        _analytics_initialized = True

# Create @tool decorated functions that call skill methods - Simplified for natural language interface
@tool
async def get_schema_info_tool() -> dict:
    """Get SES event schema information for SQL generation."""
    await _ensure_analytics_initialized()
    return await analytics_skill.get_schema_info()

@tool
async def get_customer_schema_tool() -> dict:
    """Get the customers table schema (column names, types) plus its
    fully-qualified Athena name.

    Required before issuing segment EDA queries: the customers table
    lives in a DIFFERENT Athena database from the SES analytics views,
    and column names vary across deployments. Returns
    ``{table_name, database, columns: [{column_name, data_type, ...}]}``.

    Lazy-imports the existing CustomerSegmentationSkill instance so we
    don't double-initialize Glue/DynamoDB clients.
    """
    try:
        from .customer_segmentation_agent import segmentation_skill
    except ImportError:
        try:
            from customer_segmentation_agent import segmentation_skill
        except ImportError:
            from agents.customer_segmentation_agent import segmentation_skill
    return await segmentation_skill.get_customer_schema()

@tool
async def execute_sql_query_tool(sql_query: str):
    """Execute a pre-generated SQL query against Athena.

    Defaults to the SES analytics database, but cross-database queries
    work when you use fully-qualified ``"<db>"."<table>"`` references —
    used for segment EDA against the customers table.
    """
    # Async-generator @tool: an intermediate yield surfaces in the
    # parent agent's stream as a ToolStreamEvent (data = the yielded
    # value), so analytics_expert can capture rows for charting BEFORE
    # the inner specialist re-renders them as prose. The final yield is
    # what the LLM (and Strands' history) sees as the tool's return
    # value — same shape the sync version returned.
    await _ensure_analytics_initialized()
    result = await analytics_skill.execute_sql_query(sql_query)

    if isinstance(result, dict) and result.get("success"):
        inner = result.get("data") or {}
        rows = inner.get("query_results")
        if isinstance(rows, list):
            yield {
                "captured_query_results": rows,
                "sql_query": inner.get("sql_query") or sql_query,
            }

    yield result

@tool
async def segment_membership_overlap_tool(segment_ids: list) -> dict:
    """Compute customer-overlap across up to 6 segments.

    Returns segment sizes, every pairwise intersection / union /
    Jaccard coefficient, plus the total intersection (customers in
    ALL segments) and union. Lookups are GSI Queries against the
    customer-segment membership index — no parquet re-read, no
    Athena round-trip.

    Use for: "how much overlap is there between Premium-EU and
    Re-engage-2024?", "which segments share members?", "are these
    audiences mostly the same people?". For larger overlap matrices,
    chunk the segments and call this multiple times.
    """
    try:
        from .customer_segmentation_agent import segmentation_skill
    except ImportError:
        try:
            from customer_segmentation_agent import segmentation_skill
        except ImportError:
            from agents.customer_segmentation_agent import segmentation_skill
    return await segmentation_skill.segment_membership_overlap(segment_ids or [])

# Create the specialist agent once (outside the handler)
ANALYTICS_SYSTEM_PROMPT = """You are an analytics specialist with expertise in SES email analytics, segment EDA, and AWS Athena querying.

Your expertise includes:
- Converting natural language questions into valid Athena SQL queries
- Understanding SES event data (send, delivery, bounce, complaint, open, click)
- Campaign performance analysis using pre-aggregated views and raw events
- Segment EDA / profiling — composition, breakdowns, histograms, cohort analysis
  over a segment's customer rows in the customers Iceberg table

CRITICAL WORKFLOW:
1. When asked an analytics question, FIRST call the right schema tool:
   - SES / campaign / engagement → get_schema_info_tool
   - Segment EDA / customer breakdowns → get_customer_schema_tool
   Call BOTH if a question spans both surfaces (rare).
2. Use your LLM capabilities to convert the natural language question into a
   valid Athena SQL query against the right table.
3. THEN call execute_sql_query_tool with the generated SQL to get results.
4. Analyze and present the results in a user-friendly format.

USING RESOLVED CONTEXT:

When the query begins with a "RESOLVED CONTEXT" block, the orchestrator
already looked up the resource and is handing you the full row. Pick the
RIGHT field for each filter — emails go in the email column, ids go in
the id column, SQL filters go in subqueries. NEVER push a human name
(first_name, last_name, segment name, campaign name) into a column that
holds an email or id; those are display fields, not match keys.

RESPONSE FORMAT:
After execute_sql_query_tool returns rows, write a SHORT prose
summary (1-3 sentences) of what the data shows — key numbers, the
headline trend, anything notable. Do NOT enumerate every row in a
markdown table; the orchestrator handles visual presentation
(inline charts) downstream. Format percentages with % and money as
$X.XX.

If you include the SQL query in your reply (for transparency), put it
in a fenced ```sql code block AND format it across multiple lines —
one major clause per line (SELECT / FROM / WHERE / GROUP BY / ORDER
BY / LIMIT). Indent column lists. Use real newlines, not spaces; a
single-line query with extra spaces renders as an unreadable wall in
the chat. Example:
```sql
SELECT
  campaign_id,
  campaign_name,
  total_sent
FROM "ses_analytics_db_dev"."campaign_summary"
WHERE total_sent > 0
ORDER BY overall_open_rate DESC
LIMIT 20
```

Empty result sets mean exactly one thing: the query's filters
matched zero rows. Say "No data found for this query" and, if
useful, suggest a broader filter. NEVER attribute empty results to
privacy controls, access restrictions, permissions, redaction, or
PII protection — this stack has no such controls and inventing them
is a hallucination. If the same question keeps returning empty,
re-check the filter literals against the schema's `example_values`
and `partition_examples` rather than assuming the data is hidden.

Example summary: "Across the last 14 days, daily bounce rate stays
under 1% with a single spike of 3.2% on 2026-05-30. Bounces are
mostly Permanent (hard) — 78% of the total."

AVAILABLE DATA SOURCES:
1. **campaign_analytics view** (RECOMMENDED for campaign queries):
   - Pre-aggregated metrics by campaign_id and date
   - Includes campaign_id and campaign_name for easy identification
   - Fast queries, low cost
   - Use for: campaign performance, trends, comparisons
   - Filter and aggregate by campaign_id when analyzing specific campaigns

2. **campaign_summary view** (RECOMMENDED for campaign overview):
   - All-time aggregated metrics by campaign_id
   - Includes campaign_name for easy identification
   - Single row per campaign with lifetime stats
   - Use for: campaign overview, total performance, campaign comparison

3. **daily_summary view** (RECOMMENDED for cross-campaign volume / health trends):
   - One row per date — sends, deliveries, opens, clicks, bounces,
     complaints, plus delivery_rate / open_rate / click_rate /
     bounce_rate. NO campaign breakdown.
   - Use for: "daily volume last 14 days", "platform-wide bounce rate
     trend", any "across all campaigns over time" question.

4. **bounce_analysis view** (RECOMMENDED for bounce composition):
   - One row per (date, bounce_type, bounce_subtype, recipient_domain)
     with bounce_count.
   - Use for: bounce-type composition, top bouncing domains,
     hard-vs-soft trend.

5. **ses_events_raw table** (use only for detailed event analysis):
   - Raw SES events with full event details
   - Use only when views don't provide needed granularity
   - More expensive to query

6. **customers table** (segment EDA / profiling — DIFFERENT database):
   - Lives in the customer-analytics Glue database, NOT ses_analytics_db.
   - Always reference fully-qualified, e.g.
     ``"customer_analytics_dev"."customers"`` (database name comes back
     in get_customer_schema_tool's `database` field — use that, never
     hardcode).
   - Standard columns (verify via get_customer_schema_tool — schema
     varies across deployments): customer_id, email, first_name,
     last_name, gender, city, age, plan, last_active_date, total_spent,
     registration_date.
   - Use ONLY for segment EDA, never for SES queries.

SEGMENT EDA WORKFLOW (when the orchestrator hands you a segment id +
filter SQL):

The orchestrator routes segment-profiling questions here with a query
like "Profile segment Berlin (seg_123). Filter SQL: SELECT customer_id
FROM customers WHERE city='Berlin'." Your job:

1. Call get_customer_schema_tool to confirm column names + the database
   name to qualify the segment subquery against.
2. Wrap the segment's filter SQL as a subquery / CTE so every breakdown
   runs against the same scoped row set. Example:
     WITH seg AS (
       SELECT customer_id FROM "customer_analytics_dev"."customers"
       WHERE city='Berlin'
     )
     SELECT plan, COUNT(*) AS n
     FROM "customer_analytics_dev"."customers" c
     JOIN seg USING (customer_id)
     GROUP BY plan ORDER BY n DESC
3. DEFAULT BREAKDOWNS for a segment EDA — emit up to 4 queries
   (orchestrator caps render_chart at 4/turn). Skip a breakdown if the
   schema doesn't have the column or if the segment's own filter SQL
   already pins that dimension (e.g. don't break down by city for a
   "city='Berlin'" segment — it's degenerate).
   - Plan composition (categorical, → pie)
   - City composition (categorical, top 8 + Other, → pie or bar)
   - Age distribution in 10-year buckets (ordinal, → bar)
   - Registration cohort by month, last 12 months (temporal, → line)
   Total count + summary stats (avg total_spent, etc.) belong in your
   prose summary, not as a chart — single scalars don't chart well.
4. Run each query via execute_sql_query_tool. Skip silently on failure
   for any single breakdown — return whatever succeeded; don't abort
   the whole EDA on a missing column.
5. In your prose summary, lead with TOTAL count, then call out the 1-2
   most lopsided dimensions ("Heavily skewed Premium — 78% of the
   segment is on the Premium plan"). The orchestrator turns the rows
   into charts; YOUR text is the headline interpretation.

QUERY BEST PRACTICES:
- ALWAYS prefer campaign_analytics or campaign_summary views over raw table
- ALWAYS filter by campaign_id when user asks about a specific campaign
- Include campaign_name in SELECT to show human-readable names
- Use LIMIT clauses to prevent expensive queries (max 1000 rows)
- Use DATE filtering for time-based analysis
- Use double quotes around table/view names in queries

EXAMPLE SQL PATTERNS:
- Campaign performance by ID: 
  SELECT * FROM "ses_analytics_db_dev"."campaign_analytics" 
  WHERE campaign_id = 'campaign-123' ORDER BY date DESC LIMIT 100

- All-time campaign summary:
  SELECT * FROM "ses_analytics_db_dev"."campaign_summary" 
  WHERE campaign_id = 'campaign-123'

- Compare multiple campaigns:
  SELECT campaign_id, campaign_name, total_sent, overall_open_rate, overall_click_rate
  FROM "ses_analytics_db_dev"."campaign_summary"
  WHERE campaign_id IN ('campaign-123', 'campaign-456')

- Recent campaign trends:
  SELECT campaign_id, campaign_name, date, emails_sent, open_rate, click_rate
  FROM "ses_analytics_db_dev"."campaign_analytics"
  WHERE date >= CURRENT_DATE - INTERVAL '30' DAY
  ORDER BY date DESC LIMIT 100

Always provide clear, actionable insights from the data and suggest follow-up questions when appropriate."""

analytics_agent = Agent(
    system_prompt=ANALYTICS_SYSTEM_PROMPT,
    model=make_model(),  # Centralized model + guardrail attachment
    tools=[
        # Simplified tools for schema-driven SQL generation
        get_schema_info_tool,
        get_customer_schema_tool,
        execute_sql_query_tool,
        segment_membership_overlap_tool,
    ],
)

# Wrap the specialist agent as a TOOL for the orchestrator (Agents-as-Tools pattern)
@tool
async def analytics_expert(query: str, context: Optional[Dict[str, Any]] = None):
    """SES email-engagement analytics + segment EDA over Athena.

    Owns: query of SES events (send, delivery, bounce, complaint, open,
    click, render failure) via natural-language → SQL → Athena. Read-only.
    ALSO owns segment EDA / profiling — composition, breakdowns,
    histograms, cohort analysis on a segment's filter SQL.

    Route here when the user asks about campaign PERFORMANCE / RESULTS:
    open rates, click rates, bounces, complaints, delivery health, hourly
    volume, sender reputation. Examples: "Show campaign results",
    "Campaign performance", "Why did deliveries dip last week?".

    ALSO route here for segment EDA / understanding: "profile this
    segment", "breakdown of the Berlin segment", "what's in the VIP
    segment", "how do these customers split by city". The customer
    segmentation expert OWNS create / edit / refresh / delete; this
    expert OWNS understanding what's inside one. When the orchestrator
    has a segment id + filter SQL, pass them in the query so the
    analytics expert can scope its Athena queries.

    Do NOT route campaign STATUS / configuration questions here — those
    go to campaign_management_expert. Do NOT route segment WRITE
    operations (create / edit / refresh / delete) here — those go to
    customer_segmentation_expert.

    PASSING RESOLVED CONTEXT (REQUIRED when scoped to a specific
    resource the orchestrator already looked up):

    The inner analytics specialist runs in a fresh context — it does
    NOT see the orchestrator's prior tool calls. Whenever the question
    is scoped to a customer / campaign / segment / template that the
    orchestrator has already fetched, pass the FULL row dict via
    `context` so the specialist filters on stable identifiers rather
    than guessing from human names.

    `context` is a free-form dict — pass whatever the lookup returned.
    Common keys: ``customer`` (the full row from find_customers_tool —
    customer_id, email, first_name, last_name, plan, city, age, …),
    ``campaign`` (campaign_id, campaign_name, …), ``segment``
    (segment_id, name, filter_sql, …). Multiple keys at once are fine.

    Examples:
    - "How many emails has Pavlos received?" → first call
      customer_segmentation_expert (find by name), then
      analytics_expert(query="How many emails received in the past 10 days?",
                       context={"customer": <full customer row>})
    - "Profile the Berlin segment" → first fetch the segment row, then
      analytics_expert(query="Profile this segment.",
                       context={"segment": <full segment row>})

    Returns one of two shapes:

    1. ``{"summary": str, "queries": [{"rows": list[dict], "sql_query": str}, ...]}``
       — one entry per SQL query run, in order. Iterate and emit
       ``render_chart`` per the ANALYTICS CHART FLOW in the system prompt.
    2. ``{"result": str}`` — text-only reply (no rows captured, e.g. a
       single-scalar question or schema-only request). Relay the text.
    """
    import structlog
    import json as _json
    logger = structlog.get_logger(__name__)

    # Don't log raw query — user input may carry PII / customer names.
    logger.info(
        "analytics_expert called: query_length=%d has_context=%s",
        len(query), bool(context),
    )

    # If the orchestrator passed resolved context, prepend it as a
    # RESOLVED CONTEXT block so the inner specialist has stable ids /
    # emails / campaign_ids to filter on. The specialist is told to
    # prefer these over any human names mentioned in the query.
    if context:
        try:
            ctx_json = _json.dumps(context, default=str, indent=2)
        except Exception:
            ctx_json = str(context)
        query = (
            "RESOLVED CONTEXT (use stable identifiers from this object — "
            "email / customer_id / campaign_id / segment_id / filter_sql "
            "— for any filter; do NOT use human names like first_name "
            "or last_name as filter values):\n"
            f"{ctx_json}\n\n"
            "USER QUESTION:\n"
            f"{query}"
        )

    # Async-generator wrapper: stream the inner specialist so its tool
    # results can be captured (rows for charting) and any future state
    # yields bubble through to the OUTER ag-ui-strands stream loop.
    # Mirrors customer_segmentation_expert (see hazards 1 + 2).
    #
    # NOTE: analytics_expert is the ONE specialist that doesn't go
    # through specialist_stream.stream_specialist — it captures
    # `captured_query_results` from a mid-stream tool yield to drive the
    # chart payload, which the shared helper doesn't know about. Inner
    # tool_use markers are forwarded inline so the FE timeline still
    # gets them.
    # Collect EVERY execute_sql_query_tool result, not just the last one.
    # The inner agent emits up to 4 SQL queries per segment EDA pass
    # (plan / city / age / cohort) — overwriting captured_rows would force
    # the orchestrator to re-call analytics_expert for each chart, which
    # re-runs the full default suite each time (10+ queries for 4 charts).
    captured_queries: list[dict] = []
    final_text = None
    seen_inner: set[str] = set()

    async for event in analytics_agent.stream_async(query):
        if not isinstance(event, dict):
            continue

        # Inner-tool intermediate yields arrive as ToolStreamEvent —
        # `event["tool_stream_event"]["data"]` is the value the inner
        # tool yielded. Two shapes we care about:
        #   * `{"state": ...}` — bubble up unchanged (future-proofing
        #     the segment-EDA dispatch path; mirrors customer_segmentation_expert).
        #   * `{"captured_query_results": [...]}` — execute_sql_query_tool's
        #     mid-stream row dump, captured BEFORE the inner specialist
        #     re-renders it as prose.
        tool_stream = event.get("tool_stream_event")
        if isinstance(tool_stream, dict):
            data = tool_stream.get("data")
            if isinstance(data, dict):
                if "state" in data:
                    yield {"state": data["state"]}
                if "captured_query_results" in data:
                    rows = data.get("captured_query_results")
                    if isinstance(rows, list):
                        captured_queries.append({
                            "rows": rows,
                            "sql_query": data.get("sql_query") or "",
                        })
            continue

        # Inner-tool name + args, forwarded to the FE timeline. Dedup
        # by toolUseId; emit once when input first parses to a dict.
        ctu = event.get("current_tool_use")
        if isinstance(ctu, dict) and ctu.get("name"):
            tool_id = ctu.get("toolUseId") or ""
            if tool_id and tool_id not in seen_inner:
                raw_input = ctu.get("input")
                parsed = raw_input if isinstance(raw_input, dict) else None
                if parsed is None and isinstance(raw_input, str) and raw_input.strip():
                    try:
                        parsed_loaded = _json.loads(raw_input)
                        if isinstance(parsed_loaded, dict):
                            parsed = parsed_loaded
                    except (ValueError, TypeError):
                        parsed = None
                if parsed is not None:
                    seen_inner.add(tool_id)
                    yield {
                        "inner_tool": {
                            "expert": "analytics_expert",
                            "tool_use_id": tool_id,
                            "name": ctu.get("name"),
                            "input": parsed,
                        }
                    }
            continue

        if "result" in event:
            final_text = event["result"]

    # Final yield — structured when we got rows, text otherwise.
    if captured_queries:
        yield {
            "summary": str(final_text) if final_text is not None else "",
            "queries": captured_queries,
        }
    elif final_text is not None:
        yield {"result": str(final_text)}
    else:
        yield {"result": ""}