"""SSE framing for ``/api/agent/chat`` (design §11.1)."""

from __future__ import annotations

import json
from datetime import date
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

ROOM_TYPE_OPTIONS = ["大床房", "双床房", "家庭房", "三人间", "套房"]
ROOM_TYPE_MAX_LENGTH = 20


def normalize_need_input(data: dict[str, Any]) -> dict[str, Any]:
    """Return the public question shape shared by streaming and persistence."""
    payload = dict(data)
    input_type = payload.get("input_type", "text")
    if input_type not in {"text", "date", "date_range", "party"}:
        input_type = "text"
    payload["input_type"] = input_type
    if input_type == "text":
        payload.pop("min", None)
        payload.pop("max", None)
        for key in ("travelers", "room_type", "max_travelers", "room_types"):
            payload.pop(key, None)
        return payload
    if input_type == "party":
        payload.pop("min", None)
        payload.pop("max", None)
        travelers = payload.get("travelers")
        if isinstance(travelers, bool) or not isinstance(travelers, int):
            travelers = 1
        payload["travelers"] = max(1, min(9, travelers))
        room_type = payload.get("room_type")
        if not isinstance(room_type, str) or not room_type.strip():
            room_type = "大床房"
        payload["room_type"] = room_type.strip()[:ROOM_TYPE_MAX_LENGTH]
        payload["max_travelers"] = 9
        payload["room_types"] = list(ROOM_TYPE_OPTIONS)
        return payload

    bounds: dict[str, date] = {}
    for key in ("min", "max"):
        value = payload.get(key)
        if not isinstance(value, str):
            raise ValueError(f"{input_type} need_input requires ISO {key}")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{input_type} need_input requires ISO {key}") from exc
        if parsed.isoformat() != value:
            raise ValueError(f"{input_type} need_input requires ISO {key}")
        bounds[key] = parsed
    if bounds["min"] > bounds["max"]:
        raise ValueError("need_input min cannot be after max")
    return payload


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
