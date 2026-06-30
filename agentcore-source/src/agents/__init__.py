# Agent modules for AgentCore Runtime container

# NOTE: Use orchestrator_agent.py for the Agents-as-Tools pattern
# The old orchestrator.py has been moved to legacy/agents/

# NOTE: Individual agent classes are no longer imported here
# The new architecture uses agents-as-tools pattern where agents
# export tool functions (e.g., email_template_expert) instead of classes
# The orchestrator_agent.py imports these tool functions directly

__all__ = []