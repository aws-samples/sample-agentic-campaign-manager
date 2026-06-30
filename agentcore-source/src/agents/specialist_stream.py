"""
Shared streaming wrapper for specialist (Agents-as-Tools) experts.

Every `*_expert` tool wraps an inner Strands `Agent.stream_async()` and
forwards two kinds of mid-stream events to the orchestrator:

1. `tool_stream_event` slices that carry `{state: ...}` — these become
   STATE_SNAPSHOT events on the AG-UI wire, used by NavigationConsumer.
2. `current_tool_use` events — the names + inputs of tools the inner
   specialist is calling. We forward these as `inner_tool` markers so
   the FE can render a nested timeline under the parent expert pill.

Until step N this was duplicated across five files; that scaled badly
because every prompt-routing fix had to be backported five times.
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Optional


async def stream_specialist(
    inner_agent: Any,
    query: str,
    *,
    expert_name: str,
) -> AsyncIterator[dict]:
    """Drive an inner agent's stream and yield events the orchestrator can
    forward.

    Yielded shapes:
      - `{"state": {...}}`            — forwarded by ag_ui_strands as
                                        STATE_SNAPSHOT.
      - `{"inner_tool": {...}}`       — forwarded as a nested tool_call
                                        marker (extension; see vendor
                                        bridge `inner_tool` branch).
      - `{"status": "...", "content": [...]}` — final result, last yield.

    Inner-tool dedup: Strands fires `current_tool_use` repeatedly while
    the LLM streams the tool's input. We dedupe by `toolUseId` and only
    emit when the input first parses to a complete dict (i.e. once Strands
    has finished assembling the call). This matches what the outer
    ag_ui_strands bridge does for top-level tools.
    """
    final_result = None
    seen_inner: set[str] = set()
    # Map toolUseId → tool name so we can label inner tool RESULTS by the
    # human-readable name when they arrive later in the stream.
    inner_tool_names: dict[str, str] = {}
    # Collected inner-tool results keyed by tool name. Surfaced to the
    # orchestrator via the final yield's `data` field so it has the raw
    # ids / emails / rows that the prose summary discards. Last result
    # per name wins — sufficient for lookup-shaped tools (find / get /
    # list / search) which are the ones the orchestrator needs to
    # forward downstream.
    inner_tool_results: dict[str, Any] = {}

    async for event in inner_agent.stream_async(query):
        if not isinstance(event, dict):
            continue

        # 1. State / nav passthrough (existing contract).
        tool_stream = event.get("tool_stream_event")
        if isinstance(tool_stream, dict):
            data = tool_stream.get("data")
            if isinstance(data, dict) and "state" in data:
                yield {"state": data["state"]}
            continue

        # 2. Inner tool call markers — emit ONCE per tool_use_id, when
        #    the tool's input is fully assembled (a parseable dict). The
        #    `name` and `input` keys come straight from Strands.
        ctu = event.get("current_tool_use")
        if isinstance(ctu, dict) and ctu.get("name"):
            tool_id = ctu.get("toolUseId") or ""
            if tool_id and tool_id not in seen_inner:
                raw_input = ctu.get("input")
                parsed_input = _parse_input(raw_input)
                if parsed_input is not None:
                    seen_inner.add(tool_id)
                    inner_tool_names[tool_id] = ctu.get("name") or ""
                    yield {
                        "inner_tool": {
                            "expert": expert_name,
                            "tool_use_id": tool_id,
                            "name": ctu.get("name"),
                            "input": parsed_input,
                        }
                    }
            continue

        # 2b. Inner tool RESULTS — Strands emits these as a `message`
        #     event with role=user containing toolResult blocks. We
        #     capture the parsed payload keyed by the tool name so the
        #     orchestrator gets concrete ids / emails / rows to forward
        #     into downstream specialists' `context`. Without this, the
        #     orchestrator only sees the prose summary and hallucinates
        #     plausible-but-wrong identifiers.
        msg = event.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, list):
                for item in content:
                    if not isinstance(item, dict) or "toolResult" not in item:
                        continue
                    tr = item["toolResult"]
                    tr_id = tr.get("toolUseId")
                    tr_content = tr.get("content")
                    if not tr_id or not isinstance(tr_content, list):
                        continue
                    tool_name = inner_tool_names.get(tr_id)
                    if not tool_name:
                        continue
                    parsed = _parse_tool_result_content(tr_content)
                    if parsed is not None:
                        inner_tool_results[tool_name] = parsed
            continue

        # 3. Final result.
        if "result" in event:
            final_result = event["result"]

    text = str(final_result) if final_result is not None else ""
    payload: dict[str, Any] = {"result": text}
    if inner_tool_results:
        payload["data"] = inner_tool_results
    yield {
        "status": "success",
        "content": [{"text": json.dumps(payload)}],
    }


def _parse_tool_result_content(content: list) -> Any:
    """Strands toolResult content is a list of `{type, text}` blocks. We
    take the first text block, JSON-parse it if possible, otherwise
    return the raw string. Mirrors the vendor bridge's parsing."""
    for item in content:
        if not isinstance(item, dict) or "text" not in item:
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        try:
            return json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return text
    return None


def _parse_input(raw: Any) -> Optional[dict]:
    """Strands streams partial JSON during the LLM's input-assembly phase.
    Return the parsed dict only when the input is complete."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None
