"""
@nav_aware — agent-side decorator for skill-returning tools.

The pattern every CRUD tool wrapper used to repeat verbatim:

    @tool
    async def delete_campaign_tool(campaign_id: str):
        result = await campaign_skill.delete_campaign(campaign_id)
        nav = _maybe_nav_yield(result)
        if nav:
            yield nav
        yield result

Becomes:

    @tool
    @nav_aware
    async def delete_campaign_tool(campaign_id: str):
        return await campaign_skill.delete_campaign(campaign_id)

Pure mechanical refactor — same wire-format output, less surface area
for forgetting the yield. The decorator works on:

- ``async def`` returning a dict (most CRUD ops)
- ``async def`` that yields (already-streaming tools — leave alone or
  wrap; the decorator handles both shapes)

Skills that emit ``ui_field`` get their nav_command forwarded to the
FE NavigationConsumer mid-stream. Skills that don't (no ``ui_field``,
unrecognised action, error path) fall through silently.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, AsyncGenerator, Awaitable, Callable

try:
    from ..skills.ui_response_helper import nav_command_from_ui_field
except ImportError:
    try:
        from skills.ui_response_helper import nav_command_from_ui_field
    except ImportError:
        from src.skills.ui_response_helper import nav_command_from_ui_field


def _extract_ui_field(result: Any) -> Any:
    """Skill responses put ``ui_field`` at the top level (`base_skill.create_response`).
    Some legacy paths nest it under ``data``; check both."""
    if not isinstance(result, dict):
        return None
    return result.get("ui_field") or (result.get("data") or {}).get("ui_field")


def _nav_slice_from(result: Any) -> dict | None:
    nav = nav_command_from_ui_field(_extract_ui_field(result))
    if not nav:
        return None
    return {"state": {"nav_command": nav}}


def nav_aware(func: Callable[..., Awaitable[Any] | AsyncGenerator[Any, None]]):
    """Wrap a skill-calling tool so its ``ui_field`` becomes a yielded
    ``{state: nav_command}`` slice.

    Two shapes supported:

    1. Coroutine returning a dict — the decorator yields nav (if any),
       then the dict.
    2. Async generator — the decorator passes every yielded value
       through, additionally extracting nav from any dict that looks
       like a skill response. This means a tool can yield intermediate
       results AND emit nav for each, without changing its body.
    """

    if inspect.isasyncgenfunction(func):
        @functools.wraps(func)
        async def _gen_wrapper(*args, **kwargs):
            async for item in func(*args, **kwargs):
                slice_ = _nav_slice_from(item)
                if slice_:
                    yield slice_
                yield item
        return _gen_wrapper

    @functools.wraps(func)
    async def _coro_wrapper(*args, **kwargs):
        result = await func(*args, **kwargs)
        slice_ = _nav_slice_from(result)
        if slice_:
            yield slice_
        yield result

    # Strands' @tool checks for async-gen-ness. Mark the wrapper
    # explicitly so introspection lines up.
    _coro_wrapper.__wrapped__ = func  # type: ignore[attr-defined]
    return _coro_wrapper
