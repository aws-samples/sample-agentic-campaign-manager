"""AgentCore Runtime entrypoint — AG-UI on Strands.

Wraps ``build_orchestrator()`` in ``ag_ui_strands.StrandsAgent`` and exposes a
FastAPI app at ``/invocations`` (POST, SSE) and ``/ping`` (GET). AgentCore
Runtime proxies AG-UI traffic to this container at port 8080.

State plumbing lives in ``state_context_builder``:

- ``input_data.state``    — the agent ↔ UI shared state (``SharedState``).
                            The agent mutates this via Strands tool hooks,
                            emitting STATE_DELTA back to the client.
- ``input_data.context``  — dashboard hints pushed from the client through
                            ``useAgentContext`` (e.g. visible tab, active
                            filters). Read-only on the server.

Step 3 will extend the brand-profile section with DynamoDB lookups; step 6
will lift HITL tool results out of ``input_data.messages``. Step 7 fills the
analytics-context block.
"""

import json
import logging
import os
import sys
from typing import Any

# Make the bundled agents package importable as both ``src.agents.*`` and
# ``agents.*`` without depending on PYTHONPATH being set correctly. The
# Dockerfile already sets PYTHONPATH=/app/vendor:/app:/app/src, but keeping
# these fallbacks survives local-run / pytest contexts that don't.
# ``vendor`` ships a patched ``ag_ui_strands`` (STATE_SNAPSHOT merge fix)
# and must precede any site-packages copy.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (
    os.path.join(_HERE, "vendor"),
    _HERE,
    os.path.join(_HERE, "src"),
    os.path.join(_HERE, "src", "agents"),
):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

from ag_ui_strands import StrandsAgent, StrandsAgentConfig, create_strands_app

try:
    from src.agents.orchestrator_agent import build_orchestrator
    from src.agents.state import SharedState
except ImportError:
    from agents.orchestrator_agent import build_orchestrator
    from agents.state import SharedState


def _coerce_state(raw: Any) -> SharedState:
    """Deserialize the AG-UI state blob into ``SharedState`` defensively.

    The frontend may be ahead or behind the backend schema across
    deployments; ``SharedState`` is configured with ``extra="ignore"`` so
    new client-side fields don't crash the server. A genuinely malformed
    state (non-dict, validation error) falls back to defaults rather than
    aborting the run.
    """
    if not raw:
        return SharedState()
    if isinstance(raw, SharedState):
        return raw
    if isinstance(raw, dict):
        try:
            return SharedState(**raw)
        except Exception as exc:  # pydantic ValidationError or worse
            logger.warning("SharedState parse failed, using defaults: %s", exc)
    return SharedState()


def _format_campaign_draft(state: SharedState) -> str | None:
    draft = state.campaign_draft
    if not draft:
        return None
    # Drop None values so the model isn't drowning in nulls
    payload = {k: v for k, v in draft.model_dump().items() if v is not None}
    if not payload or list(payload.keys()) == ["status"]:
        return None
    return (
        "Current campaign draft (treat fields as already collected — "
        "do not re-ask the user for these unless they conflict):\n"
        + json.dumps(payload, indent=2)
    )


def _format_dashboard_context(input_data) -> str | None:
    """Extract context pushed via ``useAgentContext`` on the client.

    AG-UI ``context`` is a list of ``{description, value}`` items. Values are
    JSON strings (CopilotKit v2 stringifies non-string values before sending)
    so we parse opportunistically. Anything we can't parse is included raw.
    """
    context = getattr(input_data, "context", None) or []
    rendered: list[str] = []
    for item in context:
        if isinstance(item, dict):
            description = item.get("description") or item.get("name") or "context"
            value = item.get("value")
        else:
            description = getattr(item, "description", None) or getattr(
                item, "name", "context"
            )
            value = getattr(item, "value", None)
        if value is None or value == "":
            continue
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                pass
        rendered.append(f"- {description}: {value}")
    return "Dashboard context:\n" + "\n".join(rendered) if rendered else None


def _format_forwarded_props(input_data) -> str | None:
    """Extract structured payloads passed via ``copilotkit.runAgent({forwardedProps})``.

    Used for things like the dashboard edit-button submission: the user
    sees a short message in chat, but the actual form values arrive here
    invisibly so the orchestrator can act on them without re-prompting.
    """
    fp = getattr(input_data, "forwarded_props", None)
    if fp is None:
        # Some AG-UI versions camel-case the field on the model.
        fp = getattr(input_data, "forwardedProps", None)
    if not fp:
        return None
    if isinstance(fp, str):
        try:
            fp = json.loads(fp)
        except (json.JSONDecodeError, TypeError):
            return f"User submitted (raw): {fp}"
    if not isinstance(fp, dict) or not fp:
        return None
    rendered: list[str] = []
    submission = fp.get("campaign_form_submission")
    if isinstance(submission, dict):
        action = submission.get("action") or "submit"
        cid = submission.get("campaign_id")
        values = submission.get("values") or {}
        header = (
            f"User submitted the dashboard campaign form (action={action}"
            + (f", campaign_id={cid}" if cid else "")
            + "). DO NOT call collect_campaign_fields — these values "
            "are already authoritative. Validate via campaign_management_expert "
            "and apply."
        )
        rendered.append(header)
        if values:
            rendered.append("Submitted values:")
            for k, v in values.items():
                rendered.append(f"  - {k}: {v}")

    customer_submission = fp.get("customer_form_submission")
    if isinstance(customer_submission, dict):
        action = customer_submission.get("action") or "submit"
        cid = customer_submission.get("customer_id")
        values = customer_submission.get("values") or {}
        header = (
            f"User submitted the dashboard customer form (action={action}"
            + (f", customer_id={cid}" if cid else "")
            + "). DO NOT call collect_customer_fields — these values "
            "are already authoritative. Route to customer_segmentation_expert "
            "and call create_customer_tool (action=create) or "
            "update_customer_tool (action=update, pass customer_id). "
            "If `email` appears in updates, the segmentation skill will "
            "verify uniqueness before applying."
        )
        rendered.append(header)
        if values:
            rendered.append("Submitted values:")
            for k, v in values.items():
                rendered.append(f"  - {k}: {v}")

    # Segment EDA: dashboard fired this when the user opened a segment.
    # The orchestrator routes to analytics_expert (segmentation owns
    # lifecycle, analytics owns EDA per the SEGMENT EDA vs. SEGMENT
    # LIFECYCLE rule). analytics_expert's own prompt owns the breakdown
    # shape — we just hand off the segment id + SQL.
    eda_request = fp.get("segment_eda_request")
    if isinstance(eda_request, dict):
        # member_count from the request is NOT rendered into the
        # prompt — the FE's end-of-turn PUT writes the cache row
        # directly. It lives on forwardedProps so the FE side keeps
        # a single source of truth for the dispatch payload shape.
        sid = eda_request.get("segment_id")
        sname = eda_request.get("name")
        sql = eda_request.get("sql_query")
        force_refresh = bool(eda_request.get("force_refresh"))
        if sid:
            label = f"{sname} ({sid})" if sname else sid
            refresh_clause = (
                " The user clicked Regenerate — run a fresh pass even if a "
                "cache exists; the write at the end overwrites it."
                if force_refresh
                else ""
            )
            rendered.append(
                f"User clicked 'Analyze segment' for {label} — profile it via "
                "analytics_expert (segment EDA). Emit render_chart calls for "
                "whatever breakdowns analytics_expert returns. On EVERY "
                f"render_chart call set source_kind='segment_eda' and "
                f"source_id='{sid}' so the charts render inside the segment's "
                "detail panel (not the Analytics tab)."
                + refresh_clause
            )
            if sql:
                rendered.append(f"Segment filter SQL:\n{sql}")
            rendered.append(
                f"After the EDA pass, call set_eda_summary with "
                f"segment_id='{sid}' and your prose summary. The "
                "frontend writes breakdowns + chart_args itself at "
                "end-of-turn — do NOT re-emit chart values in any "
                "tool args; that round-trip was the slowest part of "
                "the previous EDA pipeline."
            )
    # Per-campaign analytics: dashboard fired this when the user clicked
    # "Analyze campaign" on the campaign detail. The orchestrator routes
    # to analytics_expert (same as cross-campaign analytics) but tags
    # every render_chart with source_kind='campaign_analytics' and emits
    # nav_command{tab='analytics'} so the user lands on the right tab.
    campaign_analytics_request = fp.get("campaign_analytics_request")
    if isinstance(campaign_analytics_request, dict):
        cid = campaign_analytics_request.get("campaign_id")
        cname = campaign_analytics_request.get("name")
        force_refresh = bool(campaign_analytics_request.get("force_refresh"))
        if cid:
            label = f"{cname} ({cid})" if cname else cid
            refresh_clause = (
                " The user clicked Regenerate — run a fresh pass even if a "
                "cache exists; the write at the end overwrites it."
                if force_refresh
                else ""
            )
            rendered.append(
                f"User clicked 'Analyze campaign' for {label} — profile its "
                "performance via analytics_expert. Scope every Athena query "
                f"to campaign_id='{cid}'. Emit render_chart calls for the "
                "breakdowns analytics_expert returns. On EVERY render_chart "
                f"call set source_kind='campaign_analytics' and "
                f"source_id='{cid}' so the charts render on the campaign's "
                "Analytics tab (not the standalone Analytics tab). Also "
                f"emit nav_command(type='campaign', id='{cid}', "
                "action='focus', tab='analytics') so the FE lands on the "
                "right tab. If the queries return zero rows (no engagement "
                "data yet), do NOT emit any render_chart and reply with "
                "one short sentence telling the user there's no data yet."
                + refresh_clause
            )
            rendered.append(
                f"After the analytics pass, call set_campaign_analytics_summary "
                f"with campaign_id='{cid}' and your prose summary. The "
                "frontend writes breakdowns + chart_args itself at "
                "end-of-turn — do NOT re-emit chart values in any tool args."
            )
    # Future submissions (template forms) extend the same dict shape.
    return "\n".join(rendered) if rendered else None


def state_context_builder(input_data, user_message: str) -> str:
    """Inject UI state and HITL tool results into the model prompt."""
    state = _coerce_state(getattr(input_data, "state", None))

    sections: list[str] = []
    for builder in (
        _format_campaign_draft(state),
        _format_dashboard_context(input_data),
        _format_forwarded_props(input_data),
    ):
        if builder:
            sections.append(builder)

    if state.last_error:
        sections.append(f"Previous turn surfaced an error: {state.last_error}")

    if not sections:
        return user_message

    return "Current UI state:\n" + "\n\n".join(sections) + f"\n\nUser: {user_message}"


orchestrator = build_orchestrator()

# UI takeover for both find_customers_tool and create_segment_tool is wired
# natively in the tools themselves: each is a `@tool`-decorated async
# generator that yields {"state": {customer_results: ...}} before its final
# result. ag-ui-strands' tool_stream_event branch forwards that as
# STATE_SNAPSHOT — works regardless of which agent (orchestrator or
# sub-agent) invoked the tool. No state_from_result hooks needed.

agui_agent = StrandsAgent(
    agent=orchestrator,
    name="email_marketing_orchestrator",
    description="AI Email Marketing Orchestrator with specialist sub-agents",
    config=StrandsAgentConfig(
        state_context_builder=state_context_builder,
    ),
)

app = create_strands_app(agui_agent, path="/invocations", ping_path="/ping")


if __name__ == "__main__":
    import uvicorn

    # Bind to all interfaces inside the AgentCore Runtime container so
    # the Bedrock service can reach the /invocations endpoint. The
    # container itself is reached only through the AgentCore data
    # plane, not the public internet — Bedrock fronts it with auth.
    uvicorn.run(app, host="0.0.0.0", port=8080)  # nosec B104
