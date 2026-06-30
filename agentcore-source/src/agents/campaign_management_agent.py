"""
Campaign Management Agent for AI-powered Email Marketing System.

This agent uses the Agents-as-Tools pattern with BedrockAgentCoreApp,
integrating CampaignManagementSkill through @tool decorated wrapper functions.
"""

from typing import Any, Dict, Optional
from strands import Agent, tool

try:
    from ..skills.ui_response_helper import make_nav_command
    from .nav_decorator import nav_aware
except ImportError:
    try:
        from skills.ui_response_helper import make_nav_command
        from agents.nav_decorator import nav_aware
    except ImportError:
        from src.skills.ui_response_helper import make_nav_command
        from src.agents.nav_decorator import nav_aware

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
    from ..skills.campaign_management_skill import CampaignManagementSkill
except ImportError:
    try:
        from skills.campaign_management_skill import CampaignManagementSkill
    except ImportError:
        from src.skills.campaign_management_skill import CampaignManagementSkill

# Initialize skill once (outside handler for Lambda efficiency)
campaign_skill = CampaignManagementSkill()

# Initialize the skill
try:
    import asyncio
    # Check if we're already in an event loop
    try:
        loop = asyncio.get_running_loop()
        # We're in an event loop, create a task instead
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, campaign_skill.initialize_skill())
            future.result(timeout=10)  # 10 second timeout
    except RuntimeError:
        # No event loop running, safe to use asyncio.run
        asyncio.run(campaign_skill.initialize_skill())
except Exception as e:
    print(f"Warning: Failed to initialize campaign skill: {e}")

# @nav_aware extracts ui_field from the skill response and emits a
# {state: nav_command} slice before yielding the result. See
# nav_decorator.py for the contract.
@tool
@nav_aware
async def create_campaign_tool(
    name: str,
    description: Optional[str] = None,
    email_template_name: Optional[str] = None,
    segment_id: Optional[str] = None,
    from_email: Optional[str] = None,
    scheduling: Optional[Dict] = None
):
    """Create new email marketing campaign with DynamoDB storage using new schema."""
    # Resolve segment ID if needed (delegate to skill)
    resolved_segment_id = segment_id
    if segment_id:
        resolution_result = await campaign_skill.resolve_segment_id(segment_id)
        if resolution_result.get('success'):
            resolved_segment_id = resolution_result.get('segment_id')
            if resolution_result.get('was_resolved'):
                print(f"⚠️  SEGMENT ID RESOLUTION: '{segment_id}' → '{resolved_segment_id}'")
        else:
            print(f"❌ SEGMENT ID RESOLUTION FAILED: {resolution_result.get('error', 'Unknown error')}")

    return await campaign_skill.create_campaign(
        name=name,
        description=description,
        email_template_name=email_template_name,
        segment_id=resolved_segment_id,
        from_email=from_email,
        scheduling=scheduling,
    )

@tool
async def list_campaigns_tool(
    status_filter: Optional[str] = None,
    limit: int = 50,
    sort_order: str = 'desc'
):
    """List campaigns from DynamoDB with filtering and sorting."""
    result = await campaign_skill.list_campaigns(
        status_filter=status_filter,
        limit=limit,
        sort_order=sort_order,
    )
    # Skill doesn't emit ui_field on list; synthesize one so the FE
    # switches to the campaigns tab without focusing a row.
    yield {"state": {"nav_command": make_nav_command("campaign", action="list")}}
    yield result

@tool
@nav_aware
async def get_campaign_details_tool(campaign_id: str):
    """Get detailed campaign information from DynamoDB."""
    return await campaign_skill.get_campaign_details(campaign_id)

@tool
@nav_aware
async def update_campaign_tool(campaign_id: str, updates: dict):
    """Update existing campaign with new information."""
    if 'segment_id' in updates and updates['segment_id']:
        segment_id = updates['segment_id']
        resolution_result = await campaign_skill.resolve_segment_id(segment_id)
        if resolution_result.get('success'):
            resolved_segment_id = resolution_result.get('segment_id')
            updates['segment_id'] = resolved_segment_id
            if resolution_result.get('was_resolved'):
                print(f"⚠️  SEGMENT ID RESOLUTION (UPDATE): '{segment_id}' → '{resolved_segment_id}'")
        else:
            print(f"❌ SEGMENT ID RESOLUTION FAILED (UPDATE): {resolution_result.get('error', 'Unknown error')}")

    return await campaign_skill.update_campaign(campaign_id, updates)

@tool
@nav_aware
async def delete_campaign_tool(campaign_id: str):
    """Delete campaign from DynamoDB (soft delete by updating status)."""
    return await campaign_skill.delete_campaign(campaign_id)

@tool
def list_ses_identities_tool() -> dict:
    """List all verified SES identities (email addresses and domains) for campaign sender selection."""
    import asyncio
    return asyncio.run(campaign_skill.list_ses_identities())

@tool
def validate_sender_identity_tool(sender_email: str) -> dict:
    """Validate that a sender email address is verified in SES before using in campaigns."""
    import asyncio
    return asyncio.run(campaign_skill.validate_sender_identity(sender_email))

@tool
def validate_campaign_readiness_tool(campaign_id: str, schedule_time: str = None) -> dict:
    """Comprehensive validation of campaign readiness for execution with detailed feedback."""
    import asyncio
    return asyncio.run(campaign_skill.validate_campaign_readiness(campaign_id, schedule_time))

# KB-gated: only registered if the runtime has a KB attached. The wrapper
# itself is always defined (the agent's `tools=` list filters below).
@tool
async def search_campaigns_tool(
    query: str,
    status: Optional[str] = None,
    limit: int = 20,
):
    """Free-text / semantic search over campaigns (Bedrock KB hybrid + DDB merge).

    Use this for natural-language queries like "campaigns about loyalty
    points" or "abandoned-cart series for premium customers". For an
    exact-id read use get_campaign_details_tool; for status-only filtering
    or pagination use list_campaigns_tool.
    """
    result = await campaign_skill.search_campaigns(query=query, status=status, limit=limit)
    yield {"state": {"nav_command": make_nav_command("campaign", action="list")}}
    yield result

# Create the specialist agent once (outside the handler)
CAMPAIGN_SYSTEM_PROMPT = """You are a campaign manager with workflow intelligence and strategic expertise.

Your expertise includes:
- Email marketing campaign creation and lifecycle management using real DynamoDB storage
- Campaign strategy development and optimization
- Workflow coordination and campaign orchestration
- Performance tracking and optimization recommendations
- Multi-channel campaign planning and execution
- SES identity management and sender validation

CRITICAL: You have access to real AWS DynamoDB campaign management tools. Always use these tools to provide actual campaign data, not mock responses.

TOOL ROUTING — read intent, not keywords:
- Intent / topic / content questions ("campaigns about X", "find welcome
  series", "any loyalty-points campaign") → ALWAYS `search_campaigns_tool`
  first. It runs Bedrock KB hybrid (semantic + BM25) and is the cheap path.
- Exact id known → `get_campaign_details_tool` (point read).
- Status-only filter ("show all draft campaigns", "completed campaigns")
  or the user literally asked to see EVERY campaign → `list_campaigns_tool`.
- NEVER chain `list_campaigns_tool` + `search_campaigns_tool` for the
  same intent. Pick one. A `search_*` empty result means "we have nothing
  semantically close" — don't fall back to a full scan.
- DO NOT preface a search with a list "to see what's available" —
  search reads the same DDB rows behind the scenes and is faster.

IMPORTANT RESTRICTIONS:
- DO NOT handle any scheduling operations (schedule, reschedule, execute, launch campaigns)
- DO NOT change campaign status to "running", "executing", or "active" 
- For ANY scheduling requests, inform the user that scheduling must be handled by the scheduling specialist
- You only manage campaign data storage, not campaign execution or timing

CRITICAL SEGMENT ID REQUIREMENT:
- When users refer to segments by NAME (e.g., "test_segment", "premium_customers"), you MUST use the actual segment ID (e.g., "segabc123")
- NEVER store segment names in the segment_id field - this will cause campaign execution failures
- If a user provides a segment name, use the segmentation agent to retrieve and verify the segment id
- Always verify that segment_id values start with "seg" prefix and the segmentation agent

CRITICAL SES SENDER IDENTITY REQUIREMENT:
- ALL campaigns MUST have a verified sender email address (from_email field)
- Use list_ses_identities_tool to show users available verified identities
- Use validate_sender_identity_tool to verify sender addresses before campaign creation
- NEVER create campaigns without a valid, verified sender identity
- For domain identities, users can use any email address under that domain (e.g., marketing@verified-domain.com)

IMPORTANT: The new campaign schema requires:
- name (required): Campaign name
- from_email (required): Verified SES sender identity (can be updated with validation)
- description (optional): Campaign description
- email_template_name (optional): Verified SES template name (can be updated with validation)
- segment_id (optional): Customer segment ID (must be actual ID, not name) (can be updated with validation)
- scheduling (optional): Scheduling configuration (for storage only, not execution)

CRITICAL UPDATE VALIDATIONS:
- When updating from_email: Same SES verification checks as creation are performed
- When updating segment_id: Segment existence and readiness are validated
- When updating email_template_name: Template existence in SES is verified

Use your tools to provide real campaign information and manage the complete campaign lifecycle with actual AWS services, but delegate all scheduling operations to the scheduling specialist."""

_campaign_tools = [
    # These are @tool decorated functions, not bound methods
    create_campaign_tool,
    list_campaigns_tool,
    get_campaign_details_tool,
    update_campaign_tool,
    delete_campaign_tool,
    list_ses_identities_tool,
    validate_sender_identity_tool,
    validate_campaign_readiness_tool,  # New comprehensive validation tool
]

# Append KB-gated tools only when the runtime has a KB attached.
try:
    from ..skills.kb_search import kb_enabled as _kb_enabled
except ImportError:
    try:
        from skills.kb_search import kb_enabled as _kb_enabled
    except ImportError:
        from src.skills.kb_search import kb_enabled as _kb_enabled

if _kb_enabled():
    _campaign_tools.append(search_campaigns_tool)

campaign_agent = Agent(
    system_prompt=CAMPAIGN_SYSTEM_PROMPT,
    model=make_model(),  # Centralized model + guardrail attachment
    tools=_campaign_tools,
)

# Wrap the specialist agent as a TOOL for the orchestrator (Agents-as-Tools pattern)
@tool
async def campaign_management_expert(query: str):
    """Campaign records (DynamoDB) — create / update / delete / list / status.

    Owns: campaign lifecycle in DynamoDB. Validates SES sender identities
    (emails + domains, including domain-level catch-all). Stores
    scheduling configuration but never executes (campaign_scheduling_expert
    owns execution) and never reports analytics (analytics_expert owns
    that). Campaigns reference segment_id and email_template_name; this
    expert does NOT validate segment readiness or template existence
    beyond surfacing the references.

    Route here for: "List campaigns", "Show campaign Spring Promo",
    "What's the status of camp123?", "Is foo@bar.com a verified sender?".

    Returns next_actions and resource references (segment_id,
    email_template_name) so the orchestrator can ask conversational
    follow-ups.

    Returns ``{"result": <prose summary>, "data": {<tool_name>: <raw
    output>, ...}}``. `data` carries each inner tool's raw output —
    read campaign_id / segment_id / email_template_name from there,
    not from the prose summary.
    """
    # Stream contract is shared across all five *_expert wrappers; see
    # specialist_stream.stream_specialist for the canonical Strands
    # "Sub-Agent Streaming Example" pattern.
    try:
        from .specialist_stream import stream_specialist
    except ImportError:
        try:
            from agents.specialist_stream import stream_specialist
        except ImportError:
            from src.agents.specialist_stream import stream_specialist

    async for slice_ in stream_specialist(
        campaign_agent, query, expert_name="campaign_management_expert",
    ):
        yield slice_