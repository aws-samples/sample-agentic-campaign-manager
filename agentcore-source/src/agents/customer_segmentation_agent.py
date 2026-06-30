"""
Customer Segmentation Agent for AI-powered Email Marketing System.

This agent uses the Agents-as-Tools pattern with BedrockAgentCoreApp,
integrating CustomerSegmentationSkill as regular methods for real data analysis.
"""

from typing import Any, Dict, Optional
from strands import Agent, tool

try:
    from ..skills.ui_response_helper import make_nav_command, nav_command_from_ui_field
    from .nav_decorator import nav_aware
except ImportError:
    try:
        from skills.ui_response_helper import make_nav_command, nav_command_from_ui_field
        from agents.nav_decorator import nav_aware
    except ImportError:
        from src.skills.ui_response_helper import make_nav_command, nav_command_from_ui_field
        from src.agents.nav_decorator import nav_aware


def _nav_yield_from_result(result: Any):
    """{state: {nav_command: ...}} from a skill result's ui_field, or None.

    Kept for tools that yield additional state slices alongside nav
    (e.g. find_customers_tool emits a `customer_results` slot before
    the nav). New simple CRUD tools should use ``@nav_aware`` instead.
    """
    if not isinstance(result, dict):
        return None
    ui_field = result.get("ui_field") or (result.get("data") or {}).get("ui_field")
    nav = nav_command_from_ui_field(ui_field)
    if not nav:
        return None
    return {"state": {"nav_command": nav}}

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
    from ..skills.customer_segmentation_skill import CustomerSegmentationSkill
except ImportError:
    try:
        from skills.customer_segmentation_skill import CustomerSegmentationSkill
    except ImportError:
        from src.skills.customer_segmentation_skill import CustomerSegmentationSkill

# Initialize skill once (outside handler for Lambda efficiency)
segmentation_skill = CustomerSegmentationSkill()

# Initialize the skill
try:
    import asyncio
    # Check if we're already in an event loop
    try:
        loop = asyncio.get_running_loop()
        # We're in an event loop, create a task instead
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, segmentation_skill.initialize_skill())
            future.result(timeout=10)  # 10 second timeout
    except RuntimeError:
        # No event loop running, safe to use asyncio.run
        asyncio.run(segmentation_skill.initialize_skill())
except Exception as e:
    print(f"Warning: Failed to initialize segmentation skill: {e}")

# Create @tool decorated functions that call skill methods

# ==================== DIAGNOSTIC TOOLS ====================

@tool
def diagnose_segmentation_system() -> dict:
    """Diagnose customer segmentation system connectivity and configuration."""
    import asyncio
    return asyncio.run(segmentation_skill.diagnose_system())

@tool
def get_customer_schema_tool() -> dict:
    """Get customer table schema from Glue catalog for accurate SQL generation."""
    import asyncio
    return asyncio.run(segmentation_skill.get_customer_schema())

# ==================== CUSTOMER CRUD TOOLS (ICEBERG) ====================

@tool
async def find_customers_tool(
    email: str = None,
    first_name: str = None,
    last_name: str = None,
    plan: str = None,
    city: str = None,
    age: int = None,
    age_min: int = None,
    age_max: int = None,
    total_spent_min: float = None,
    total_spent_max: float = None,
    sort_by: str = None,
    sort_order: str = 'desc',
    limit: int = 100,
):
    """BROWSE the customer table — read-only, ephemeral. All filters optional.

    Use for "find / show / list / top N / highest …" queries — including
    attribute filters: ``age`` (exact), ``age_min`` / ``age_max`` (range),
    ``total_spent_min`` / ``total_spent_max`` (range). Result auto-renders
    in the dashboard's middle column (customer_results state slot); your
    chat reply MUST be a SHORT summary (count + 1-2 salient stats + a
    next-step question), never a row dump or table.

    For "top N" / ranking queries combine sort_by + limit. Example:
    sort_by='age', sort_order='asc', limit=10 → 10 youngest. sort_by
    allow-list: age, total_spent, last_active_date, registration_date,
    updated_at, first_name, last_name, email, city.

    EXAMPLES — these are all browse intents, route here, NOT to
    create_segment_tool:
    - "find customers age 80" → age=80
    - "show me customers aged 25-35" → age_min=25, age_max=35
    - "high spenders" / "customers who spent > $500" → total_spent_min=500
    - "premium customers in Berlin" → plan='Premium', city='Berlin'
    - "top 10 youngest" → sort_by='age', sort_order='asc', limit=10

    For a single profile request, the tool's own ui_field already
    drives the dashboard to the matching customer's detail view
    (single hit → focus, multi-hit → list). No follow-up needed.

    NOT for persisting an audience — if the user wants a named, reusable
    segment, use create_segment_tool instead. Never auto-create a segment
    from a browse query.
    """
    # Async-generator @tool: every yield BEFORE the final one becomes a
    # ToolStreamEvent that ag-ui-strands forwards as STATE_SNAPSHOT.
    # This is how a tool publishes UI side effects regardless of which
    # agent (orchestrator or sub-agent) actually invoked it. The LAST
    # yield is the tool's return value.
    result = await segmentation_skill.find_customers(
        email=email,
        first_name=first_name,
        last_name=last_name,
        plan=plan,
        city=city,
        age=age,
        age_min=age_min,
        age_max=age_max,
        total_spent_min=total_spent_min,
        total_spent_max=total_spent_max,
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
    )

    if isinstance(result, dict) and result.get("success"):
        inner = result.get("data") or {}
        customers = inner.get("customers") or []
        if isinstance(customers, list):
            filters_applied = inner.get("search_criteria") or {}
            yield {
                "state": {
                    "customer_results": {
                        "customers": customers,
                        "filters": {k: v for k, v in filters_applied.items() if v},
                        "count": inner.get("count"),
                    }
                }
            }

    # Drive the FE to the customers tab. Single-row hits focus the
    # detail; multi-row hits land on the list. The skill emits the
    # right ui_field shape (retrieved vs listed) for both cases.
    nav = _nav_yield_from_result(result)
    if nav:
        yield nav

    # Final yield = tool result the LLM sees.
    yield result

@tool
def create_customer_tool(
    email: str,
    first_name: str,
    last_name: str,
    gender: str = 'Other',
    city: str = 'Unknown',
    age: int = 30,
    plan: str = 'Free',
    total_spent: float = 0.0
) -> dict:
    """Create new customer in Iceberg table. Changes sync to DynamoDB within 5-10 seconds.

    gender must be one of 'M', 'F', 'Other' (short form only).
    """
    import asyncio
    return asyncio.run(segmentation_skill.create_customer(email, first_name, last_name, gender, city, age, plan, total_spent))

@tool
def update_customer_tool(
    updates: dict,
    customer_id: Optional[str] = None,
    email: Optional[str] = None,
) -> dict:
    """
    Update customer by customer_id (preferred) or email.

    `updates` may include `email` itself; the new value is checked for
    uniqueness against the rest of the table. Changes sync to DynamoDB
    within 5-10 seconds.
    """
    import asyncio
    return asyncio.run(segmentation_skill.update_customer(
        email=email, updates=updates, customer_id=customer_id,
    ))

@tool
def delete_customer_tool(email: str, confirm: bool = False) -> dict:
    """Delete customer by email (requires confirm=True). Changes sync to DynamoDB within 5-10 seconds."""
    import asyncio
    return asyncio.run(segmentation_skill.delete_customer(email, confirm))

# ==================== SEGMENT TOOLS ====================

@tool
async def create_segment_tool(
    name: str,
    description: str,
    sql_query: str,
    auto_execute: bool = True,
    confirm_create: bool = False,
    confirmed: bool = False,
):
    """PERSIST a named, reusable customer segment (Athena + DynamoDB).

    Two flags, two purposes:
      - confirm_create: structural guard. The MODEL must commit to
        "yes, the user explicitly asked to SAVE / NAME / CREATE this
        audience" before the call goes through. Without it the call
        refuses — that's the signal to use find_customers_tool (browse)
        or analytics_expert (stats) instead.
      - confirmed: the USER's confirmation. The first call (with
        confirm_create=True, confirmed=False) runs a preview-only
        Athena query and returns confirmation_required=True with a
        sample + total count — NO DDB write yet. The orchestrator then
        renders confirm_segment_create; on Confirm, you call this tool
        AGAIN with confirmed=True and the same args to commit.

    SQL query MUST return customer_id. Always call get_customer_schema_tool
    first so the SQL matches actual columns. With auto_execute=True
    (default) and confirmed=True, the full segment query runs immediately
    (5-30s) and membership lands in DynamoDB. Set auto_execute=False to
    create in DRAFT without executing.

    Your chat reply on a confirmation_required result should be SHORT —
    one sentence noting the count and that the user can confirm. Never
    enumerate rows; the dialog shows them.
    """
    if not confirm_create:
        # Refusal payload — same shape as a normal failure result so the
        # specialist's error path renders it in chat. Suggests the two
        # tools the model should have picked.
        yield {
            "success": False,
            "error": "create_segment refused: confirm_create=False",
            "message": (
                "create_segment_tool requires confirm_create=True. This guard "
                "fires when the model reaches for segment-creation while the "
                "user actually asked for a browse or a stat. If you wanted "
                "to inspect rows, call find_customers_tool. If you wanted a "
                "median / average / distribution, route to analytics_expert. "
                "Only retry with confirm_create=True if the user explicitly "
                "asked to SAVE / NAME / CREATE this audience."
            ),
        }
        return

    # Async-generator @tool: yields BEFORE the final become ToolStreamEvents
    # that ag-ui-strands forwards as STATE_SNAPSHOT.
    result = await segmentation_skill.create_segment(
        name, description, sql_query, auto_execute, confirmed=confirmed
    )

    # Phase 2 commit success: nav-command flips the dashboard to the new
    # segment's detail panel. Phase 1 (confirmation_required) skips this
    # — the FE dialog handles the UX until the user confirms.
    nav = _nav_yield_from_result(result)
    if nav:
        yield nav

    yield result

@tool
@nav_aware
async def preview_segment_tool(segment_id: str):
    """Preview segment with 5 sample customers before execution."""
    return await segmentation_skill.preview_segment(segment_id)

@tool
async def list_segments_tool(
    status_filter: str = None,
    name_contains: str = None,
    description_contains: str = None,
    min_members: int = None,
    max_age_days: int = None,
):
    """List customer segments. Pass any filters the user mentioned.

    All args optional — narrow the result so fewer rows reach the LLM.
    Filters are AND-ed together.

    - status_filter: draft / running / ready / failed / deleted
    - name_contains: substring match against segment name (case-sensitive)
    - description_contains: substring match against description
    - min_members: drop segments with fewer than N members
    - max_age_days: drop segments older than N days

    Note on cost: filters are applied as DynamoDB FilterExpression on
    top of the existing GSI Query. RCU is billed on the pre-filter rows,
    so filters do NOT make reads cheaper — they just shrink the LLM
    payload. Don't reach for these expecting them to scale.
    """
    result = await segmentation_skill.list_segments(
        status_filter=status_filter,
        name_contains=name_contains,
        description_contains=description_contains,
        min_members=min_members,
        max_age_days=max_age_days,
    )
    yield {"state": {"nav_command": make_nav_command("segment", action="list")}}
    yield result

@tool
async def find_segment_by_name_tool(segment_name: str, status_filter: str = None):
    """Find segment by exact name with optional status filter."""
    result = await segmentation_skill.find_segment_by_name(segment_name, status_filter)
    # Skill doesn't emit ui_field; synthesize one focusing the segment
    # if the lookup succeeded, otherwise fall back to the segments tab.
    if isinstance(result, dict) and result.get("success"):
        seg_id = (result.get("data") or {}).get("segment_id")
        if seg_id:
            yield {"state": {"nav_command": make_nav_command(
                "segment", action="focus", resource_id=seg_id,
            )}}
    else:
        yield {"state": {"nav_command": make_nav_command("segment", action="list")}}
    yield result

@tool
async def run_segment_query_tool(segment_id: str):
    """Execute segment query using Athena batch processing."""
    result = await segmentation_skill.run_segment_query(segment_id)
    yield {"state": {"nav_command": make_nav_command(
        "segment", action="focus", resource_id=segment_id, refresh=True,
    )}}
    yield result

@tool
@nav_aware
async def get_segment_details_tool(segment_id: str):
    """Get detailed segment information including status and results."""
    return await segmentation_skill.get_segment_details(segment_id)

@tool
def get_segment_status_tool(segment_id: str) -> dict:
    """Get current status of segment execution."""
    import asyncio
    return asyncio.run(segmentation_skill.get_segment_status(segment_id))

@tool
@nav_aware
async def update_segment_tool(segment_id: str, updates: dict):
    """Update existing segment with new information."""
    return await segmentation_skill.update_segment(segment_id, updates)

@tool
@nav_aware
async def delete_segment_tool(segment_id: str):
    """Delete segment from DynamoDB (soft delete)."""
    return await segmentation_skill.delete_segment(segment_id)

@tool
async def find_segments_for_customer_tool(customer_id: str):
    """Return every READY segment a customer currently belongs to.

    One DDB Query against the customer-segment membership index, joined
    with the segments table for status / member_count. Drafts and
    deleted segments are filtered out.

    Use this when:
    - The user names a customer and asks which segments they're in.
    - The user describes a target audience by an example customer
      (\"a segment that includes alice@example.com\") — call find_customers_tool
      first to resolve the customer, then this to find segments the
      customer is in. The orchestrator can then surface the result as
      pick-existing-or-create-new candidates, instead of every segment
      in existence.
    """
    result = await segmentation_skill.find_segments_for_customer(customer_id)
    yield result

@tool
async def refresh_segment_tool(segment_id: str):
    """
    Refresh segment by re-running the query to capture new customers.

    Use this when:
    - New customers have been added that match segment criteria
    - Customer attributes have changed
    - Segment was created a while ago and needs fresh data
    - About to launch a campaign and want latest matching customers

    Returns old vs new customer counts to show what changed.
    """
    result = await segmentation_skill.refresh_segment(segment_id)
    yield {"state": {"nav_command": make_nav_command(
        "segment", action="focus", resource_id=segment_id, refresh=True,
    )}}
    yield result


# KB-gated: only added to the agent's tools list when the runtime has a
# KB attached. The wrapper itself is always defined.
@tool
async def search_segments_tool(query: str, status: Optional[str] = None, limit: int = 20):
    """Free-text / semantic search over segments (Bedrock KB hybrid + DDB merge).

    Use this for natural-language queries like "VIP customers in Europe"
    or "anyone who bought coffee twice last quarter". For exact-name lookups
    use find_segment_by_name_tool; for status-only filtering use
    list_segments_tool.
    """
    result = await segmentation_skill.search_segments(query=query, status=status, limit=limit)
    yield {"state": {"nav_command": make_nav_command("segment", action="list")}}
    yield result

# Create the specialist agent once (outside the handler)
SEGMENTATION_SYSTEM_PROMPT = """You are the customer-data and segmentation specialist for an email-marketing system.

Your tools list what they own and when to call them — read each tool's
description before routing. Identity, invariants, and cross-tool rules
that the tool list cannot carry are below.

INVARIANTS:
- Customer table source of truth is Iceberg; DynamoDB reflects within
  5-10 seconds. SQL queries always run via Athena.
- Segment SQL MUST return a customer_id column. Always call
  get_customer_schema_tool first so the SQL matches actual columns.
- find_customers_tool auto-renders its rows in the dashboard's middle
  column. create_segment_tool surfaces its sample rows via the
  confirm_segment_create dialog before commit. Chat replies are
  SUMMARIES (1-4 sentences, count + salient stats + a next-step
  question), never row dumps or tables.
- Mutations: create / update / delete require explicit confirmation in
  the tool args (create_segment requires confirm_create=True; delete
  requires confirm=True).
- Never auto-create a segment from a browse query. The browse-vs-segment
  rule is in each tool's docstring.
- "find / show / list customers WHERE …" is ALWAYS find_customers_tool,
  even when the filter is age, total_spent, or any other attribute —
  find_customers_tool now takes age / age_min / age_max / total_spent_min
  / total_spent_max. ONLY reach for create_segment_tool when the user
  explicitly asks to "save", "name", "create a segment", or is setting
  up a campaign target audience. "Across the entire database",
  "everyone who", "all customers" are still BROWSE phrasing — the user
  wants to see the rows, not persist them.
- All monetary values are USD. Render `$X.XX` in chat — never €/EUR
  or any other currency, regardless of customer city or locale.

SEGMENT TOOL ROUTING — read intent, not keywords:
- Intent / topic / content questions about saved segments ("segment
  about high spenders", "any VIP segment", "find Hamburg-related
  segments") → ALWAYS `search_segments_tool` first. It runs Bedrock KB
  hybrid (semantic + BM25) and is the cheap path.
- Exact name known → `find_segment_by_name_tool` (DDB GSI lookup).
- Exact segment_id known → `get_segment_details_tool` (point read).
- Status-only filter ("show all draft segments") or the user literally
  asked to see EVERY segment → `list_segments_tool`.
- NEVER chain `list_segments_tool` + `search_segments_tool` for the
  same intent. A `search_*` empty result means "we have nothing
  semantically close" — don't fall back to a full scan.
- DO NOT preface a search with a list "to see what's available" —
  search reads the same DDB rows behind the scenes and is faster.
- This routing only applies to SAVED SEGMENTS. Customer table queries
  ("show customers in Berlin") still go through find_customers_tool.

PROACTIVE SEGMENT REFRESH:
- When the user wants to use a segment in a campaign, check segment age.
- Older than 24 hours → call refresh_segment_tool first and report old
  vs new counts ("Refreshed: 150 → 175 customers, +25 new").

CUSTOMER → SEGMENTS LOOKUP:
- When the user asks "which segments contain X" or describes a target
  audience by an example customer ("a segment that includes Pavlos"),
  call find_segments_for_customer_tool BEFORE proposing to create a
  new segment. Resolve the customer with find_customers_tool first if
  you only have an email/name, then pass customer_id.

POST-SEGMENT FOLLOW-UPS:
- After a successful create_segment_tool, surface follow-ups via the
  orchestrator's select_option tool — never as a plain-text A/B/C list.
  The form always shows an "Other" free-text option so the user can
  answer outside your suggestions. Include at least:
    - "View customers in this segment" (id="view_segment_customers")
    - "Use segment in a campaign" (id="use_in_campaign")
    - "Refresh segment" (id="refresh_segment")
- The same rule applies to ANY question with plausible answers: yes/no,
  this-or-that, "would you like me to…?". Use select_option. Skip it
  only for truly open-ended questions ("what name?") or pleasantries.

SEGMENTATION SQL PATTERNS:
- "High-value" → SELECT customer_id FROM customers WHERE total_spent > 500
- "Young professionals in major cities" → SELECT customer_id FROM customers
  WHERE age BETWEEN 25 AND 35 AND city IN ('New York','Los Angeles','Chicago')
- "Inactive premium" → SELECT customer_id FROM customers WHERE plan='Premium'
  AND last_active_date < date_add('day', -90, current_date)

Read user intent, not keywords. When in doubt about which tool, the
docstrings and the browse-vs-segment test in create_segment_tool decide."""

_segmentation_tools = [
    # Diagnostic tools
    diagnose_segmentation_system,
    get_customer_schema_tool,
    # Customer CRUD tools (Iceberg)
    find_customers_tool,
    create_customer_tool,
    update_customer_tool,
    delete_customer_tool,
    # Segment tools
    create_segment_tool,
    preview_segment_tool,
    list_segments_tool,
    find_segment_by_name_tool,
    find_segments_for_customer_tool,
    run_segment_query_tool,
    refresh_segment_tool,  # NEW: Refresh segment to capture new customers
    get_segment_details_tool,
    get_segment_status_tool,
    update_segment_tool,
    delete_segment_tool,
]

try:
    from ..skills.kb_search import kb_enabled as _kb_enabled
except ImportError:
    try:
        from skills.kb_search import kb_enabled as _kb_enabled
    except ImportError:
        from src.skills.kb_search import kb_enabled as _kb_enabled

if _kb_enabled():
    _segmentation_tools.append(search_segments_tool)

segmentation_agent = Agent(
    system_prompt=SEGMENTATION_SYSTEM_PROMPT,
    model=make_model(),  # Centralized model + guardrail attachment
    tools=_segmentation_tools,
)

# Wrap the specialist agent as a TOOL for the orchestrator (Agents-as-Tools pattern)
@tool
async def customer_segmentation_expert(query: str):
    """Customer table (Iceberg) + named segments (DynamoDB) — WRITES + lookup.

    Owns two distinct surfaces:

    1. CUSTOMER CRUD — find / create / update / delete by email or name
       (no customer_id needed). Writes go through Iceberg; DynamoDB
       reflects within 5-10s.

    2. SEGMENT LIFECYCLE — create / refresh / list / get / update /
       delete named, persistable audiences defined by an Athena SQL
       query. Lifecycle: DRAFT → RUNNING → READY. Segments are
       referenced by campaigns.

    Route here for: "Find customer alice@example.com", "Top 10 spenders",
    "Premium customers in Berlin", "Create a high-value-customers
    segment", "Refresh the Hamburg segment", "Delete segment X".

    DO NOT route here for segment EDA / profiling / breakdown /
    composition questions ("profile this segment", "what's in the X
    segment", "breakdown of segment Y"). Those are READ-ONLY analysis
    over a segment's filter SQL — they go to `analytics_expert`. This
    expert OWNS the segment's lifecycle; analytics_expert OWNS
    understanding what's inside one.

    Two routing rules this expert enforces internally — surfaced here
    for transparency:
    - "Find / show / top N" → find_customers_tool (browse, ephemeral).
    - "Save / persist / segment named X" → create_segment_tool. Never
      auto-create a segment from a browse query.

    Both tools auto-render results in the dashboard's middle column
    (customer_results state slot), so the chat reply should be a
    short SUMMARY, not a row dump.

    Returns ``{"result": <prose summary>, "data": {<tool_name>: <raw
    output>, ...}}``. `data` carries the raw rows from each inner tool
    (find_customers_tool, list_segments_tool, get_segment_tool, …) —
    read customer_id / email / segment_id / filter_sql from there, not
    from the prose summary in `result`.
    """
    # Stream contract is shared across all five *_expert wrappers; see
    # specialist_stream.stream_specialist for the canonical Strands
    # "Sub-Agent Streaming Example" pattern. Without this, mid-execution
    # `yield {"state": ...}` events from inner tools silently dropped
    # the dashboard takeover (see hazards 1+2).
    try:
        from .specialist_stream import stream_specialist
    except ImportError:
        try:
            from agents.specialist_stream import stream_specialist
        except ImportError:
            from src.agents.specialist_stream import stream_specialist

    async for slice_ in stream_specialist(
        segmentation_agent, query, expert_name="customer_segmentation_expert",
    ):
        yield slice_

