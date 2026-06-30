"""
UI navigation contract — the one source of truth.

Every skill mutation returns a response with a ``ui_field`` describing
the resource that was touched. Every agent-side tool wrapper translates
that ``ui_field`` into a ``nav_command`` state slice the frontend
consumes to refresh / focus / switch tab.

Three layers:

1. ``NavAction`` enum + ``ResourceType`` enum — typed, no string typos.
2. Per-resource helpers (``campaign_ui``, ``segment_ui``, etc.) — assert
   the id/action invariant at write time so a missing id never silently
   becomes an unsupported nav_command.
3. ``nav_command_from_ui_field`` + ``make_nav_command`` — the FE-facing
   shape (type, id, action, refresh, nonce). Produced once, consumed by
   the ``@nav_aware`` agent decorator (see ``ui_nav_decorator.py``).

When you add a new resource type or action, add it here, not at the
call site. The cross-cutting test (`test_ui_field_contract.py`) walks
every skill module to assert this contract holds.
"""

from enum import Enum
from typing import Any, Dict, Optional

from ulid import ULID


# ──────────────────────────────────────────────────────────────────────
# Enums — typed vocabulary
# ──────────────────────────────────────────────────────────────────────

class ResourceType(str, Enum):
    """Resource types the dashboard can navigate to.

    String-valued so the skill can pass them straight to dict keys /
    JSON without coercion. The frontend NavigationConsumer only knows
    the four canonical values; anything else is dropped as unmapped.
    """

    CAMPAIGN = "campaign"
    SEGMENT = "segment"
    TEMPLATE = "template"
    CUSTOMER = "customer"


class NavAction(str, Enum):
    """The action the skill performed.

    Six values. Two semantic groups:

    - **Focus actions** (CREATED/UPDATED/RETRIEVED/VIEWED): require an
      id; the FE focuses that resource and (for CREATED/UPDATED) bumps
      ``refreshTick`` to re-fetch.
    - **Tab actions** (LISTED/DELETED): id optional; the FE switches
      to the resource's tab without focusing a row. DELETED bumps
      refresh; LISTED does not.

    Adding a new action means a new entry here AND a new entry in
    ``_ACTION_MAP`` below — both compile-time-checked against the
    enum.
    """

    CREATED = "created"
    UPDATED = "updated"
    DELETED = "deleted"
    LISTED = "listed"
    VIEWED = "view"        # Aliased to CopilotKit's existing "view"
    RETRIEVED = "retrieved"


# Map skill-side actions onto FE-side (action, refresh) pairs. The FE
# vocabulary is narrower (focus / list / deleted) — same enum drives
# both validation paths.
_ACTION_MAP: Dict[NavAction, tuple] = {
    NavAction.CREATED:   ("focus",   True),
    NavAction.UPDATED:   ("focus",   True),
    NavAction.RETRIEVED: ("focus",   False),
    NavAction.VIEWED:    ("focus",   False),
    NavAction.LISTED:    ("list",    False),
    NavAction.DELETED:   ("deleted", True),
}

# Actions that REQUIRE a resource_id at write time. Asserted in the
# per-resource helpers so a None id never silently becomes a no-op
# nav_command at the FE.
_ACTIONS_REQUIRING_ID = {
    NavAction.CREATED, NavAction.UPDATED,
    NavAction.RETRIEVED, NavAction.VIEWED,
}

# Backward-compat: legacy code still passes raw strings ("created",
# "view", etc.). Map them onto the enum so old call sites keep working
# while the migration completes. New code uses the enum directly.
_LEGACY_ACTION_ALIASES: Dict[str, NavAction] = {a.value: a for a in NavAction}

# Resource-type aliases for legacy strings. ``email_template`` etc.
# come from older code paths; map them onto the canonical enum values.
_RESOURCE_TYPE_ALIAS: Dict[str, str] = {
    "email_template": ResourceType.TEMPLATE.value,
    "templates":      ResourceType.TEMPLATE.value,
    "campaigns":      ResourceType.CAMPAIGN.value,
    "segments":       ResourceType.SEGMENT.value,
    "customers":      ResourceType.CUSTOMER.value,
}


def _coerce_action(action: Any) -> Optional[NavAction]:
    """Accept a NavAction or a legacy string; return the enum or None."""
    if isinstance(action, NavAction):
        return action
    if isinstance(action, str):
        return _LEGACY_ACTION_ALIASES.get(action)
    return None


def _coerce_resource_type(rtype: Any) -> Optional[str]:
    """Accept ResourceType / legacy alias / canonical string; return canonical or None."""
    if isinstance(rtype, ResourceType):
        return rtype.value
    if isinstance(rtype, str):
        if rtype in (r.value for r in ResourceType):
            return rtype
        return _RESOURCE_TYPE_ALIAS.get(rtype)
    return None


# ──────────────────────────────────────────────────────────────────────
# Skill-side helpers — these are what `create_response(ui_field=...)` gets
# ──────────────────────────────────────────────────────────────────────

def make_ui_field(
    resource_type: ResourceType | str,
    action: NavAction | str,
    resource_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a ``ui_field`` payload. Validates the id/action invariant.

    Returns an empty dict when the input can't be coerced — same
    permissive shape as the legacy ``create_ui_field`` so callers
    don't have to special-case it. The cross-cutting test asserts the
    common case (success path of every mutation) returns a non-empty
    field, which catches the real bug.
    """
    rtype = _coerce_resource_type(resource_type)
    nav_action = _coerce_action(action)
    if rtype is None or nav_action is None:
        return {}

    if nav_action in _ACTIONS_REQUIRING_ID and not resource_id:
        # Better to fail loudly here than emit a no-op nav_command and
        # have the FE silently not refresh.
        raise ValueError(
            f"{nav_action.name} action on {rtype} requires a resource_id"
        )

    field: Dict[str, Any] = {
        "resource_type": rtype,
        "action": nav_action.value,
    }
    if resource_id:
        field["resource_id"] = resource_id
    return field


def campaign_ui(action: NavAction | str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
    """Build a ui_field for a campaign action."""
    return make_ui_field(ResourceType.CAMPAIGN, action, campaign_id)


def segment_ui(action: NavAction | str, segment_id: Optional[str] = None) -> Dict[str, Any]:
    """Build a ui_field for a segment action."""
    return make_ui_field(ResourceType.SEGMENT, action, segment_id)


def template_ui(action: NavAction | str, template_id: Optional[str] = None) -> Dict[str, Any]:
    """Build a ui_field for a template action."""
    return make_ui_field(ResourceType.TEMPLATE, action, template_id)


def customer_ui(action: NavAction | str, customer_id: Optional[str] = None) -> Dict[str, Any]:
    """Build a ui_field for a customer action."""
    return make_ui_field(ResourceType.CUSTOMER, action, customer_id)


# ──────────────────────────────────────────────────────────────────────
# Backward-compat aliases — keep until every call site migrates
# ──────────────────────────────────────────────────────────────────────

def create_ui_field(
    resource_type: str,
    resource_id: Optional[str] = None,
    action: str = "view",
) -> Dict[str, Any]:
    """Legacy entrypoint preserved for in-flight call sites. New code
    should use ``make_ui_field`` (typed) or the per-resource helpers."""
    nav_action = _coerce_action(action)
    if nav_action is None:
        return {}
    if nav_action in _ACTIONS_REQUIRING_ID and not resource_id:
        return {}
    rtype = _coerce_resource_type(resource_type)
    if rtype is None:
        return {}
    field: Dict[str, Any] = {"resource_type": rtype, "action": nav_action.value}
    if resource_id:
        field["resource_id"] = resource_id
    return field


def create_campaign_ui_field(campaign_id: str, action: str = "view") -> Dict[str, Any]:
    return campaign_ui(action, campaign_id)


def create_segment_ui_field(segment_id: str, action: str = "view") -> Dict[str, Any]:
    return segment_ui(action, segment_id)


def create_template_ui_field(template_id: Optional[str], action: str = "view") -> Dict[str, Any]:
    return template_ui(action, template_id)


def create_customer_ui_field(customer_id: Optional[str], action: str = "view") -> Dict[str, Any]:
    return customer_ui(action, customer_id)


# ──────────────────────────────────────────────────────────────────────
# Agent-side translation — ui_field → nav_command
# ──────────────────────────────────────────────────────────────────────

def make_nav_command(
    resource_type: ResourceType | str,
    *,
    action: str = "focus",
    resource_id: Optional[str] = None,
    refresh: bool = False,
    tab: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a nav_command state slice directly (skips ui_field translation).

    For tool wrappers whose underlying skill doesn't emit ``ui_field``
    (e.g. list endpoints that pre-date the helper, or one-off
    refresh-on-launch signals). Caller wraps as
    ``{"state": {"nav_command": ...}}`` before yielding.

    ``tab`` is an optional sub-tab within the resource's detail view
    (e.g. "analytics" on the campaign detail). Lists without tabs
    ignore it.
    """
    rtype = _coerce_resource_type(resource_type)
    if rtype is None:
        raise ValueError(f"unknown resource type: {resource_type}")
    if action not in {"focus", "list", "deleted"}:
        raise ValueError(f"unknown action: {action}")
    nav: Dict[str, Any] = {
        "type": rtype,
        "action": action,
        "refresh": refresh,
        "nonce": str(ULID()),
    }
    if resource_id and action != "list":
        nav["id"] = resource_id
    if tab:
        nav["tab"] = tab
    return nav


def nav_command_from_ui_field(ui_field: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Translate a skill's ``ui_field`` into a ``nav_command`` state slice.

    Returns ``None`` when the ui_field can't be mapped (unknown action
    or resource type, or missing). Callers yield the result wrapped as
    ``{"state": {"nav_command": ...}}`` so ag_ui_strands forwards a
    STATE_SNAPSHOT (merged with current state by the vendored bridge).

    The ``nonce`` is a fresh ULID so the FE consumer can re-fire on
    every emission while ignoring snapshot replays after reconnect.
    """
    if not isinstance(ui_field, dict):
        return None
    rtype = _coerce_resource_type(ui_field.get("resource_type"))
    if rtype is None:
        return None
    nav_action = _coerce_action(ui_field.get("action"))
    if nav_action is None:
        return None

    fe_action, refresh = _ACTION_MAP[nav_action]

    nav: Dict[str, Any] = {
        "type": rtype,
        "action": fe_action,
        "refresh": refresh,
        "nonce": str(ULID()),
    }
    rid = ui_field.get("resource_id")
    if rid and fe_action != "list":
        nav["id"] = rid
    return nav
