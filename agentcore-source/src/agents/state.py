"""Shared agent ↔ UI state schema (mirrored by frontend/src/agui/state.ts).

Backend is the source of truth for shape. The orchestrator reads this state in
``state_context_builder`` so the model can see what the user is currently
viewing, and writes to it via Strands tool hooks (step 6 wires the writes;
step 2.5 only reads).

Slots are reserved for downstream steps:
- ``brand_profile`` is filled by step 3
- ``campaign_draft`` is populated by HITL tool hooks in step 6
- ``analytics_context`` is filled by step 7
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


ResourceType = Literal["campaign", "segment", "template", "customer"]


class NavCommand(BaseModel):
    """One-shot navigation command emitted by a specialist tool.

    Backend → FE: tells the FE which resource to focus / which list
    to land on. The orchestrator must NOT read this slot — it's a
    write-only signal, not "the user is here". For "what is the user
    currently viewing", the FE pushes ``visible_tab`` and
    ``active_filters`` via ``useAgentContext`` (different channel).

    The FE consumes by ``nonce``: it tracks the last-fired nonce in a
    ref and re-fires only on change. That way snapshot replays after
    reconnect / compaction don't re-trigger navigation.
    """

    type: ResourceType
    id: Optional[str] = None
    action: Literal["focus", "list", "deleted"] = "focus"
    refresh: bool = False
    nonce: str
    # Optional per-detail-view tab to land on (e.g. "analytics" on the
    # campaign detail). Resource lists that have no tabs ignore it.
    tab: Optional[str] = None


class CampaignDraft(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    segment_id: Optional[str] = None
    template_id: Optional[str] = None
    from_email: Optional[str] = None
    scheduled_at: Optional[str] = None
    status: Literal[
        "drafting", "ready", "scheduled", "launched", "cancelled"
    ] = "drafting"


class BrandProfile(BaseModel):
    """Reserved for step 3 — brand guidelines."""

    tone: Optional[List[str]] = None


class AnalyticsContext(BaseModel):
    """Reserved for step 7 — analytics charts."""

    pass


class CustomerResults(BaseModel):
    """Snapshot of an agent-driven customer search.

    Written by the ``find_customers`` ``state_from_result`` hook (see
    ``agentcore_runtime.py``). The frontend's CustomerList reads this and,
    when present, displays the agent's results in the dashboard's middle
    column instead of the default browse-via-REST view.

    Stays small on purpose — `customers` carries only the rows the agent
    found, not the entire table. Cleared by the user (UI-only override) or
    overwritten by the next agent search.
    """

    customers: List[Dict[str, Any]] = Field(default_factory=list)
    filters: Dict[str, Any] = Field(default_factory=dict)
    count: Optional[int] = None
    query_label: Optional[str] = None


class SharedState(BaseModel):
    nav_command: Optional[NavCommand] = None
    campaign_draft: Optional[CampaignDraft] = None
    brand_profile: Optional[BrandProfile] = None
    analytics_context: Optional[AnalyticsContext] = None
    customer_results: Optional[CustomerResults] = None
    last_error: Optional[str] = None

    # Tolerate forward-compatible additions emitted by the frontend
    # without a backend redeploy.
    model_config = ConfigDict(extra="ignore")
