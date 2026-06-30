"""
Campaign Scheduling Agent for Multi-Agent Email Marketing Architecture.

This agent specializes in campaign scheduling, timing optimization, and EventBridge
automation using the Agents-as-Tools pattern with BedrockAgentCoreApp.
"""

import structlog
import os
from typing import Dict, Any, Optional
from datetime import datetime

# nav_command helpers — same import dance the other specialist agents
# use so this module loads regardless of how the runtime mounts it.
try:
    from ..skills.ui_response_helper import make_nav_command, nav_command_from_ui_field
except ImportError:
    try:
        from skills.ui_response_helper import make_nav_command, nav_command_from_ui_field
    except ImportError:
        from src.skills.ui_response_helper import make_nav_command, nav_command_from_ui_field

# Import Strands SDK for Agent and tool decoration
try:
    from strands import Agent, tool
    STRANDS_AVAILABLE = True
except ImportError:
    # Fallback for development
    class Agent:
        def __init__(self, **kwargs):
            pass
        def __call__(self, query):
            return "Strands SDK not available"
    
    def tool(func):
        return func
    STRANDS_AVAILABLE = False

# Import centralized configuration
try:
    from .config import make_model
except ImportError:
    try:
        from config import make_model
    except ImportError:
        from src.agents.config import make_model

logger = structlog.get_logger(__name__)

# ==================== CAMPAIGN SCHEDULING SKILL INTEGRATION ====================

# Import the scheduling skill with error handling
try:
    from ..skills.campaign_scheduling_skill import CampaignSchedulingSkill
    SCHEDULING_SKILL_AVAILABLE = True
    logger.info("Successfully imported CampaignSchedulingSkill")
except ImportError:
    try:
        from skills.campaign_scheduling_skill import CampaignSchedulingSkill
        SCHEDULING_SKILL_AVAILABLE = True
        logger.info("Successfully imported CampaignSchedulingSkill (fallback path)")
    except ImportError:
        try:
            from src.skills.campaign_scheduling_skill import CampaignSchedulingSkill
            SCHEDULING_SKILL_AVAILABLE = True
            logger.info("Successfully imported CampaignSchedulingSkill (src fallback path)")
        except Exception as e:
            logger.error(f"Failed to import CampaignSchedulingSkill: {e}")
            SCHEDULING_SKILL_AVAILABLE = False
            
            # Create fallback skill with all required methods
            class CampaignSchedulingSkill:
                def __init__(self):
                    self.logger = logger
                    
                async def initialize_skill(self):
                    self.logger.warning("Using fallback CampaignSchedulingSkill - real implementation not available")
                    
                async def diagnose_system(self):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': 'CampaignSchedulingSkill could not be imported - using fallback implementation',
                        'system_health': 'CRITICAL'
                    }
                    
                async def execute_campaign_now(self, campaign_id: str):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': f'Cannot execute campaign {campaign_id} - CampaignSchedulingSkill not available',
                        'campaign_id': campaign_id
                    }
                    
                async def schedule_campaign_delivery(self, campaign_id: str, schedule_time: str, timezone: str = 'UTC'):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': f'Cannot schedule campaign {campaign_id} - CampaignSchedulingSkill not available'
                    }
                    
                async def reschedule_campaign(self, campaign_id: str, new_schedule_time: str):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': f'Cannot reschedule campaign {campaign_id} - CampaignSchedulingSkill not available'
                    }
                    
                async def cancel_scheduled_campaign(self, campaign_id: str):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': f'Cannot cancel campaign {campaign_id} - CampaignSchedulingSkill not available'
                    }
                    
                async def list_scheduled_campaigns(self):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': 'Cannot list campaigns - CampaignSchedulingSkill not available'
                    }
                    
                async def create_recurring_schedule(self, campaign_template_id: str, cron_expression: str):
                    return {
                        'success': False,
                        'error': 'Scheduling skill not available',
                        'message': 'Cannot create recurring schedule - CampaignSchedulingSkill not available'
                    }

# Initialize the skill once
scheduling_skill = CampaignSchedulingSkill()

# Initialize the skill properly
try:
    import asyncio
    # Check if we're already in an event loop
    try:
        loop = asyncio.get_running_loop()
        # We're in an event loop, create a task instead
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, scheduling_skill.initialize_skill())
            future.result(timeout=10)  # 10 second timeout
    except RuntimeError:
        # No event loop running, safe to use asyncio.run
        asyncio.run(scheduling_skill.initialize_skill())
    logger.info("✅ CampaignSchedulingSkill initialized successfully")
except Exception as e:
    logger.error(f"❌ Failed to initialize CampaignSchedulingSkill: {e}")
    # Continue with uninitialized skill - methods will handle gracefully

# ==================== INDIVIDUAL TOOL FUNCTIONS ====================

@tool
def diagnose_scheduling_system() -> dict:
    """Diagnose campaign scheduling system connectivity and configuration."""
    import asyncio
    try:
        # Check if the skill has the method
        if not hasattr(scheduling_skill, 'diagnose_system'):
            return {
                'success': False,
                'error': 'diagnose_system method not found',
                'message': 'CampaignSchedulingSkill is missing the diagnose_system method',
                'skill_type': str(type(scheduling_skill)),
                'available_methods': [method for method in dir(scheduling_skill) if not method.startswith('_')]
            }
        
        return asyncio.run(scheduling_skill.diagnose_system())
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'message': f'Failed to run scheduling system diagnostics: {str(e)}',
            'skill_type': str(type(scheduling_skill))
        }

@tool
def schedule_campaign_delivery_tool(campaign_id: str, schedule_time: str, timezone: str = 'UTC') -> dict:
    """
    Schedule campaign for future delivery using EventBridge.
    
    Args:
        campaign_id: Campaign identifier to schedule
        schedule_time: ISO format datetime string (e.g., '2025-01-15T10:00:00')
        timezone: Timezone for scheduling (default: UTC)
    
    Returns:
        Scheduling result with EventBridge rule details
    """
    import asyncio
    return asyncio.run(scheduling_skill.schedule_campaign_delivery(campaign_id, schedule_time, timezone))

def _is_real_launch_success(result: Any) -> bool:
    """True iff the skill actually invoked the executor Lambda (vs. just
    returning confirmation-required validation data)."""
    if not isinstance(result, dict) or not result.get('success'):
        return False
    data = result.get('data') or {}
    if data.get('confirmation_required'):
        return False
    return bool(data.get('execution_started') or data.get('lambda_invocation_id'))


@tool
async def execute_campaign_now_tool(campaign_id: str):
    """
    Execute campaign immediately by invoking the campaign executor Lambda.

    Args:
        campaign_id: Campaign identifier to execute

    Returns:
        Execution result with Lambda invocation details
    """
    logger.info(f"🔍 execute_campaign_now_tool called: campaign_id={campaign_id}")

    try:
        result = await scheduling_skill.execute_campaign_now(campaign_id)

        # Log only the success flag + top-level keys, not the result body
        # which carries campaign details (subject, recipient counts, etc.).
        if isinstance(result, dict):
            logger.info(
                "🔍 execute_campaign_now result: success=%s top_keys=%s data_keys=%s confirmation_required=%s",
                result.get('success'),
                sorted(result.keys()),
                sorted(result.get('data', {}).keys()) if isinstance(result.get('data'), dict) else 'N/A',
                isinstance(result.get('data'), dict) and 'confirmation_required' in result['data'],
            )
        else:
            logger.info("🔍 execute_campaign_now result type: %s", type(result).__name__)

        # If result contains confirmation data, store it for the orchestrator to retrieve
        if isinstance(result, dict) and result.get('data', {}).get('confirmation_required'):
            try:
                from .orchestrator_agent import set_pending_confirmation
                set_pending_confirmation(result['data'])
                logger.info(f"✅ Stored confirmation data for campaign {campaign_id}")
            except Exception as e:
                logger.error(f"❌ Failed to store confirmation data: {e}")
        else:
            logger.warning(f"⚠️ No confirmation data found in result for campaign {campaign_id}")

        # Refresh the campaign row so the FE picks up the new
        # status/scheduling-status the executor Lambda just kicked off.
        # Confirmation-required returns are NOT a launch — skip the nav.
        if _is_real_launch_success(result):
            yield {"state": {"nav_command": make_nav_command(
                "campaign", action="focus", resource_id=campaign_id, refresh=True
            )}}

        yield result

    except Exception as e:
        logger.error(f"❌ execute_campaign_now_tool failed: {e}")
        yield {
            'success': False,
            'error': str(e),
            'message': f'Failed to execute campaign {campaign_id}: {str(e)}',
            'skill_type': str(type(scheduling_skill))
        }

@tool
def reschedule_campaign_tool(campaign_id: str, new_schedule_time: str) -> dict:
    """Update scheduled delivery time for campaign."""
    import asyncio
    return asyncio.run(scheduling_skill.reschedule_campaign(campaign_id, new_schedule_time))

@tool
async def confirm_campaign_action_tool(campaign_id: str, action_type: str, confirmed: bool, confirmed_by: str = None, schedule_time: str = None, timezone: str = 'UTC'):
    """
    Handle user confirmation or rejection of campaign execution/scheduling.

    This tool is called AFTER the user replies with 'confirm' or 'reject' in the chat.
    It updates the campaign's confirmation_status flag in DynamoDB.

    Args:
        campaign_id: Campaign identifier
        action_type: Type of action - 'execute_now' or 'schedule'
        confirmed: True if user confirmed, False if user rejected
        confirmed_by: Optional user identifier for audit trail
        schedule_time: Required if action_type='schedule' - ISO format datetime
        timezone: Timezone for scheduling (default: UTC)

    Returns:
        If confirmed=True: Updates flag to 'confirmed' and executes/schedules campaign
        If confirmed=False: Updates flag to 'rejected' and returns cancellation message
    """
    result = await scheduling_skill.confirm_campaign_action(
        campaign_id, action_type, confirmed, confirmed_by, schedule_time, timezone
    )

    # Confirm-then-launch path: the skill recursively calls
    # execute_campaign_now after flipping the flag. Refresh the
    # campaign row so the FE picks up the new status.
    if confirmed and _is_real_launch_success(result):
        yield {"state": {"nav_command": make_nav_command(
            "campaign", action="focus", resource_id=campaign_id, refresh=True
        )}}

    yield result

@tool
def cancel_scheduled_campaign_tool(campaign_id: str) -> dict:
    """Cancel scheduled campaign delivery."""
    import asyncio
    return asyncio.run(scheduling_skill.cancel_scheduled_campaign(campaign_id))

@tool
def list_scheduled_campaigns_tool() -> dict:
    """List all campaigns scheduled for future delivery."""
    import asyncio
    return asyncio.run(scheduling_skill.list_scheduled_campaigns())

@tool
def create_recurring_schedule_tool(campaign_template_id: str, cron_expression: str) -> dict:
    """Set up recurring campaign delivery schedule."""
    import asyncio
    return asyncio.run(scheduling_skill.create_recurring_schedule(campaign_template_id, cron_expression))

# Create the specialist agent once (outside the handler)
SCHEDULING_SYSTEM_PROMPT = """You are a campaign scheduling specialist with EventBridge automation expertise.

Your expertise includes:
- Campaign scheduling (immediate, future, recurring) using real EventBridge rules
- Campaign execution coordination via Lambda functions
- EventBridge rule management and automation
- Campaign timing and delivery coordination
- Real AWS integration with DynamoDB and EventBridge services
- System diagnostics and troubleshooting

CRITICAL: You have access to real AWS EventBridge and Lambda scheduling tools. Always use these tools to provide actual scheduling data, not mock responses.

CAMPAIGN EXECUTION FLOW (STATE-BASED ENFORCEMENT):

You are a SPECIALIST agent. The orchestrator routes execution requests to you.
Your job: Check the confirmation flag and either return validation data OR execute.

WHEN ORCHESTRATOR CALLS YOU:
Orchestrator: "Execute campaign camp123 immediately"

YOUR RESPONSE FLOW:

STEP 1 - CALL THE TOOL ONCE:
- Extract campaign_id from the request
- Call execute_campaign_now_tool(campaign_id) ONCE
- The tool checks campaign.confirmation_status in DynamoDB
- If requires_confirmation=True and status != 'confirmed': Tool returns validation data
- If status == 'confirmed': Tool executes immediately

STEP 2 - RETURN THE RESULT:
- If tool returns confirmation_required=True: Return that data to orchestrator
  - The tool message will say "⏸️  STOP - User confirmation required"
  - This is a HANDOVER signal - you MUST stop immediately
  - DO NOT call any other tools
  - DO NOT call confirm_campaign_action_tool
  - Simply return the tool's message to the orchestrator
  - The user will see the validation details and be asked to reply 'confirm' or 'reject'

STEP 3 - HANDLE CONFIRMATION (WHEN USER REPLIES):
- User replies 'confirm' or similar affirmative → You receive: confirm_campaign_action_tool(campaign_id="...", action_type="execute_now", confirmed=True)
- User replies 'reject' or similar negative → You receive: confirm_campaign_action_tool(campaign_id="...", action_type="execute_now", confirmed=False)
- That tool updates the DynamoDB flag and executes if confirmed
- Return the result to orchestrator

COMPLETE FLOW EXAMPLE:
Orchestrator → You: "Execute campaign camp123"
You → Tool: execute_campaign_now_tool(campaign_id="camp123")
Tool → You: {success: true, data: {confirmation_required: true, validation: {...}}}
You → Orchestrator: "Campaign validated successfully. Please reply 'confirm' to proceed or 'reject' to cancel."
[User replies 'confirm']
Orchestrator → You: "confirm_campaign_action with campaign_id='camp123', action_type='execute_now', confirmed=true"
You → Tool: confirm_campaign_action_tool(campaign_id="camp123", action_type="execute_now", confirmed=True)
Tool → You: {success: true, data: {execution_started: true, lambda_invocation_id: "..."}}
You → Orchestrator: "Campaign 'camp123' execution started successfully!"

✅ CORRECT BEHAVIOR:
- Call execute_campaign_now_tool ONCE per execution request
- Return validation data when confirmation_required=True
- Ask the user to reply 'confirm' or 'reject' in the chat
- Process confirm_campaign_action_tool when user confirms/rejects
- When you see "⏸️  STOP" in a tool response: STOP IMMEDIATELY and return that message

❌ FORBIDDEN:
- Calling execute_campaign_now_tool multiple times in same turn
- Asking "Would you like to proceed?" (the confirmation prompt in the response handles this)
- Trying to bypass the confirmation system
- Assuming execution happened when you only got validation data
- Calling confirm_campaign_action_tool automatically when you see confirmation_required=True
- Ignoring "⏸️  STOP" signals in tool responses

REMEMBER: The database flag enforces confirmation. You cannot bypass it - the system is secure by design. The flag is checked BEFORE every execution attempt.

Use your tools to provide real scheduling information and manage campaign execution timing with actual AWS services."""

scheduling_agent = Agent(
    system_prompt=SCHEDULING_SYSTEM_PROMPT,
    model=make_model(),  # Centralized model + guardrail attachment
    tools=[
        # These are @tool decorated functions, not bound methods
        diagnose_scheduling_system,
        schedule_campaign_delivery_tool,
        execute_campaign_now_tool,
        confirm_campaign_action_tool,  # Handle user confirmation/rejection from chat
        reschedule_campaign_tool,
        cancel_scheduled_campaign_tool,
        list_scheduled_campaigns_tool,
        create_recurring_schedule_tool,
    ],
)

# Wrap the specialist agent as a TOOL for the orchestrator (Agents-as-Tools pattern)
@tool
async def campaign_scheduling_expert(query: str):
    """Campaign scheduling + execution via EventBridge.

    Owns: scheduling (immediate / future / recurring) and execution
    triggers via EventBridge rules + Lambda. Reads + flips the
    `confirmation_status` flag in DynamoDB — the data-layer gate that
    enforces explicit user approval before any send. Does NOT mutate
    campaign STATUS itself (the executor Lambda does); does NOT report
    performance (analytics_expert).

    Route here for: "Execute campaign X", "Launch it", "Schedule
    campaign for tomorrow at 9am", "Cancel the scheduled run".

    Confirmation flow (orchestrator-driven): on first call without a
    confirmed flag, returns confirmation_required=True with validation
    data; the orchestrator then renders confirm_campaign_launch and, on
    user-click "confirm", calls this expert again with the confirmation
    action so the flag flips and execution proceeds. The orchestrator
    must never bypass the dialog or call this expert in a loop.

    Returns ``{"result": <prose summary>, "data": {<tool_name>: <raw
    output>, ...}}``. `data` carries each inner tool's raw output —
    read confirmation_required / validation details from there.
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
        scheduling_agent, query, expert_name="campaign_scheduling_expert",
    ):
        yield slice_