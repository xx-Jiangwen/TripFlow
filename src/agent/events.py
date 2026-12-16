"""SSE framing for ``/api/agent/chat`` (design §11.1)."""

from __future__ import annotations

import json
from typing import Any

# Event names, in the order a normal turn emits them.
SESSION = "session"
INTENT = "intent"
TEXT_DELTA = "text_delta"
TOOL_CALL = "tool_call"
TOOL_RESULT = "tool_result"
ARTIFACT = "artifact"
PROGRESS = "progress"
NEED_INPUT = "need_input"
MEMORY_APPLIED = "memory_applied"
CONFIRM_REQUIRED = "confirm_required"
AUTH_REQUIRED = "auth_required"
DONE = "done"
ERROR = "error"

AgentEvent = tuple[str, dict[str, Any]]


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
