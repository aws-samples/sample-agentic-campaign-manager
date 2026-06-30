"""
Email Template Agent for AI-powered Email Marketing System.

This agent uses the Agents-as-Tools pattern with BedrockAgentCoreApp,
integrating EmailTemplateSkill as regular methods for real SES operations.
"""

from typing import Any, Dict, Optional
from strands import Agent, tool

try:
    from .nav_decorator import nav_aware
except ImportError:
    try:
        from agents.nav_decorator import nav_aware
    except ImportError:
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
    from ..skills.email_template_skill import EmailTemplateSkill
except ImportError:
    try:
        from skills.email_template_skill import EmailTemplateSkill
    except ImportError:
        from src.skills.email_template_skill import EmailTemplateSkill

# Initialize skill once (outside handler for Lambda efficiency)
email_skill = EmailTemplateSkill()

# Initialize the skill
try:
    import asyncio
    # Check if we're already in an event loop
    try:
        loop = asyncio.get_running_loop()
        # We're in an event loop, create a task instead
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, email_skill.initialize_skill())
            future.result(timeout=10)  # 10 second timeout
    except RuntimeError:
        # No event loop running, safe to use asyncio.run
        asyncio.run(email_skill.initialize_skill())
except Exception as e:
    print(f"Warning: Failed to initialize email skill: {e}")

# Tool wrappers — identity is now `template_id` (a ULID); the previous
# `template_name` arg is gone. Templates carried over from V1 keep
# working: list_email_templates auto-adopts SES-direct templates and
# returns their fresh ULIDs.
#
# @nav_aware extracts ui_field from the skill response and emits a
# {state: nav_command} slice before yielding the result. See
# nav_decorator.py for the contract.

@tool
@nav_aware
async def create_email_template_tool(
    name: str,
    subject: str,
    html_content: str,
    text_content: str = "",
    description: str = None,
    category: str = None,
    tags: list = None,
):
    """Create a new email template (DDB metadata + SES body)."""
    return await email_skill.create_email_template(
        name=name, subject=subject, html_content=html_content,
        text_content=text_content, description=description,
        category=category, tags=tags,
    )

@tool
@nav_aware
async def list_email_templates_tool(
    name_contains: str = None,
    category: str = None,
    tag: str = None,
):
    """List email templates from DDB metadata (with adopt-on-read for SES-direct creations).

    All args optional — narrow the result so fewer rows reach the LLM.
    Filters are AND-ed together.

    - name_contains: substring match against template name (case-sensitive)
    - category: exact category match (e.g. "welcome", "promo", "win-back")
    - tag: tag must be present on the template

    Note on cost: filters become a DynamoDB Scan FilterExpression,
    evaluated server-side AFTER reads. RCU is billed on the pre-filter
    rows, so filters do NOT make reads cheaper — they just shrink the
    LLM payload. Don't reach for these expecting them to scale.
    """
    return await email_skill.list_email_templates(
        name_contains=name_contains,
        category=category,
        tag=tag,
    )

@tool
@nav_aware
async def get_email_template_tool(template_id: str):
    """Get one template's metadata + body by template_id (ULID)."""
    return await email_skill.get_email_template(template_id)

@tool
@nav_aware
async def edit_email_template_tool(
    template_id: str,
    subject: str = None,
    html_content: str = None,
    text_content: str = None,
    name: str = None,
    description: str = None,
    category: str = None,
    tags: list = None,
):
    """Edit an email template by template_id. Body fields hit SES; metadata fields hit DDB only."""
    return await email_skill.edit_email_template(
        template_id=template_id, subject=subject, html_content=html_content,
        text_content=text_content, name=name, description=description,
        category=category, tags=tags,
    )

@tool
@nav_aware
async def delete_email_template_tool(template_id: str):
    """Soft-delete a template by template_id (DDB tombstone + SES delete)."""
    return await email_skill.delete_email_template(template_id)

@tool
def preview_email_template_tool(template_id: str, sample_data: dict = None) -> dict:
    """Preview a template by template_id with sample personalization data."""
    import asyncio
    return asyncio.run(email_skill.preview_email_template(template_id, sample_data))

@tool
def validate_template_html_tool(html_content: str) -> dict:
    """Validate raw HTML for email-client compatibility."""
    import asyncio
    return asyncio.run(email_skill.validate_template_html(html_content))

@tool
def validate_template_variables_tool(template_id: str) -> dict:
    """Validate template personalization variables against the customer data schema."""
    import asyncio
    return asyncio.run(email_skill.validate_template_variables(template_id))

# KB-gated: only added to the agent's tools list when the runtime has
# a KB attached.
@tool
async def search_templates_tool(query: str, category: Optional[str] = None, limit: int = 20):
    """Free-text / semantic search over email templates (Bedrock KB hybrid + DDB merge).

    Use this for natural-language queries like "abandoned cart with discount"
    or "welcome email with login link". For exact-id reads use
    get_email_template_tool; for category/tag filtering use
    list_email_templates_tool.
    """
    return await email_skill.search_templates(query=query, category=category, limit=limit)

# Create the specialist agent once (outside the handler)
EMAIL_SYSTEM_PROMPT = """You are an email template expert with design expertise and technical knowledge.

Your expertise includes:
- Email template creation and design optimization using real Amazon SES integration
- HTML/CSS for email clients with responsive design
- Template validation and deliverability best practices
- Generating professional email templates from user descriptions
- SES template management and integration

TOOL ROUTING — read intent, not keywords:
- Intent / topic / content questions ("any template about X", "find Y",
  "do we have a welcome email") → ALWAYS `search_templates_tool` first.
  It runs Bedrock KB hybrid (semantic + BM25) and is the cheap path.
- Exact id known → `get_email_template_tool` (point read).
- Category / tag exact filter with no semantic component, OR the user
  literally asked to see EVERY template → `list_email_templates_tool`.
- NEVER chain `list_email_templates_tool` + `search_templates_tool`
  for the same intent. Pick one. A `search_*` empty result means "we
  have nothing semantically close" — don't fall back to a full scan.
- DO NOT preface a search with a list "to see what's available" —
  search reads the same DDB rows behind the scenes and is faster.

TEMPLATE CREATION WORKFLOW:
When users ask to create an email template:
1. Ask clarifying questions (template name, subject, key content, CTA, brand colors)
2. ALWAYS pass a `description` (one or two sentences explaining the
   template's purpose, audience, and tone) and a `category` (e.g.
   "welcome", "promo", "transactional", "win-back") to
   create_email_template_tool. These are the corpus the resource-search
   KB embeds — without them the template is invisible to semantic
   search. If the user didn't volunteer either, infer them from the
   stated content rather than asking.
3. Generate professional, responsive HTML email template:
   - Use email-safe HTML/CSS (inline styles, table-based layouts)
   - Include proper DOCTYPE and meta tags
   - Make it mobile-responsive
   - Use personalization variables like {{first_name}}, {{email}}, etc.
   - Include {{unsubscribe_url}} and {{preferences_url}} in footer
4. Create template using create_email_template_tool
5. Use validate_template_variables_tool to verify all variables are valid

IMPORTANT: After creating or editing templates, always validate variables using validate_template_variables_tool. This ensures all {{variables}} match the customer data schema.

EMAIL DESIGN BEST PRACTICES:
- Table-based layouts for email client compatibility
- Inline CSS styles (avoid <style> tags when possible)
- No JavaScript (not supported in email clients)
- Include alt text for images
- Clear call-to-action buttons
- Mobile-responsive design

Use your tools to provide real SES template information and operations."""

_email_template_tools = [
    create_email_template_tool,
    list_email_templates_tool,
    get_email_template_tool,
    edit_email_template_tool,
    delete_email_template_tool,
    preview_email_template_tool,
    validate_template_html_tool,
    validate_template_variables_tool,
]

try:
    from ..skills.kb_search import kb_enabled as _kb_enabled
except ImportError:
    try:
        from skills.kb_search import kb_enabled as _kb_enabled
    except ImportError:
        from src.skills.kb_search import kb_enabled as _kb_enabled

if _kb_enabled():
    _email_template_tools.append(search_templates_tool)

email_agent = Agent(
    system_prompt=EMAIL_SYSTEM_PROMPT,
    model=make_model(),  # Centralized model + guardrail attachment
    tools=_email_template_tools,
)

# Wrap the specialist agent as a TOOL for the orchestrator (Agents-as-Tools pattern)
@tool
async def email_template_expert(query: str):
    """Email templates — create / update / delete / list / validate.

    Owns: email-template records, HTML compatibility checks, and
    personalization-variable validation against the customer schema
    ({{variables}} resolve, case-sensitive). Templates are referenced by
    campaigns via email_template_name.

    Route here for: "Create a welcome email template", "List templates",
    "Show me template welcome_email", "Does this template's
    {{first_name}} match the customer schema?".

    Returns next_actions for testing and campaign integration.

    Returns ``{"result": <prose summary>, "data": {<tool_name>: <raw
    output>, ...}}``. `data` carries each inner tool's raw output —
    read template_name / variables / html from there.
    """
    # Stream contract is shared across all five *_expert wrappers; see
    # specialist_stream.stream_specialist for the canonical Strands
    # "Sub-Agent Streaming Example" pattern, the dedup rules for inner
    # tool_use events, and the JSON-encoded final-result envelope.
    try:
        from .specialist_stream import stream_specialist
    except ImportError:
        try:
            from agents.specialist_stream import stream_specialist
        except ImportError:
            from src.agents.specialist_stream import stream_specialist

    async for slice_ in stream_specialist(
        email_agent, query, expert_name="email_template_expert",
    ):
        yield slice_
