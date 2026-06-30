"""
Centralized configuration for all agents.
"""

import os
from typing import Optional

from strands.models import BedrockModel

# Model configuration — single source of truth across the fleet.
# Every agent constructs its BedrockModel via make_model(); to swap the
# model for all agents, change this one constant.
DEFAULT_MODEL = "global.anthropic.claude-sonnet-4-6"
DEFAULT_MODEL_ARN = "arn:aws:bedrock:us-east-1:753631027292:inference-profile/global.anthropic.claude-sonnet-4-6"

# Kept as a separate name so legacy callers reading AGENT_MODEL still work.
AGENT_MODEL = DEFAULT_MODEL


def make_model(model_id: Optional[str] = None) -> BedrockModel:
    """Build a Strands BedrockModel with the platform guardrail attached.

    The guardrail is wired in via the model-attached path: every Converse
    call carries `guardrailConfig`, so input + output enforcement happens
    in one round-trip with no per-skill plumbing. Scope of the guardrail
    is set in CDK (`src/constructs/guardrails-construct.ts`) — content
    filters HIGH on hate / sexual / insults / violence / misconduct +
    prompt-attack HIGH on input. NO PII filters.

    GUARDRAIL_ID and GUARDRAIL_VERSION come from runtime env (populated
    by `AgentCoreConstruct` when `GuardrailsConstruct` is wired). When
    they're absent — local dev, or a deploy that opts out — fall back
    to an unguarded model so the agent still runs.
    """
    resolved = model_id or os.environ.get("AGENT_MODEL") or AGENT_MODEL
    guardrail_id = os.environ.get("GUARDRAIL_ID")
    guardrail_version = os.environ.get("GUARDRAIL_VERSION")

    if guardrail_id and guardrail_version:
        return BedrockModel(
            model_id=resolved,
            guardrail_id=guardrail_id,
            guardrail_version=guardrail_version,
            # Trace metadata flows back in the Converse response so
            # CloudWatch can show which filter intervened — needed for
            # the shadow-rollout / false-positive tuning loop.
            guardrail_trace="enabled",
            # Replace blocked input with a marker so the model still
            # gets a coherent context; output stays raw so users can
            # see what was blocked.
            guardrail_redact_input=True,
            guardrail_redact_input_message="[input redacted by guardrail]",
            guardrail_redact_output=False,
        )

    return BedrockModel(model_id=resolved)
