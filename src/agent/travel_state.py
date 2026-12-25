"""Agent-side TravelState extension and deterministic day-range parsing."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import Field

from src.state.travel_state import FieldValue, TravelState

_CN_DIGITS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_NUM = r"(?:\d+|[一二两三四五六七八九十]+)"
_RANGE = re.compile(
    rf"^\s*({_NUM})\s*(?:天|日游)?\s*(?:至|到|-|~|～)\s*"
    rf"({_NUM})\s*(?:天|日游)?\s*$"
)
_SINGLE = re.compile(rf"^\s*({_NUM})\s*(?:天|日游)?\s*$")
_INLINE_RANGE = re.compile(
    rf"({_NUM})\s*(?:天|日游)?\s*(?:至|到|-|~|～)\s*({_NUM})\s*(?:天|日游)"
)
_INLINE_SINGLE = re.compile(rf"({_NUM})\s*(?:天|日游)")


def parse_day_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 30 else None
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        number = int(text)
    elif text in _CN_DIGITS:
        number = _CN_DIGITS[text]
    elif text.startswith("十"):
        number = 10 + _CN_DIGITS.get(text[1:], 0)
    elif len(text) == 2 and text[0] in _CN_DIGITS and text[1] == "十":
        number = _CN_DIGITS[text[0]] * 10
    elif len(text) == 3 and text[1] == "十":
        number = _CN_DIGITS.get(text[0], 0) * 10 + _CN_DIGITS.get(text[2:], 0)
    else:
        return None
    return number if 1 <= number <= 30 else None


def parse_day_range(value: Any) -> tuple[int, int] | None:
    """Validate int/string/list model input into ``(days_min, days_max)``."""
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            return None
        left, right = parse_day_number(value[0]), parse_day_number(value[1])
        if left is None or right is None:
            return None
        return (min(left, right), max(left, right))
    if isinstance(value, (int, str)) and not isinstance(value, bool):
        if isinstance(value, int):
            number = parse_day_number(value)
            return (number, number) if number else None
        match = _RANGE.match(value)
        if match:
            left, right = parse_day_number(match.group(1)), parse_day_number(match.group(2))
            if left is None or right is None:
                return None
            return (min(left, right), max(left, right))
        match = _SINGLE.match(value)
        if match:
            number = parse_day_number(match.group(1))
            return (number, number) if number else None
    return None


def parse_day_range_from_text(text: str) -> tuple[int, int] | None:
    raw = text or ""
    match = _INLINE_RANGE.search(raw)
    if match:
        left, right = parse_day_number(match.group(1)), parse_day_number(match.group(2))
        if left is not None and right is not None:
            return (min(left, right), max(left, right))
    match = _INLINE_SINGLE.search(raw)
    if match:
        number = parse_day_number(match.group(1))
        return (number, number) if number else None
    return None


def normalize_day_params(params: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return params with validated days/days_min/days_max; flag an invalid days."""
    clean = dict(params)
    if not any(key in clean for key in ("days", "days_min", "days_max")):
        return clean, False
    pair: tuple[int, int] | None = None
    if "days_min" in clean or "days_max" in clean:
        fallback = clean.get("days")
        pair = parse_day_range([
            clean.get("days_min", fallback),
            clean.get("days_max", fallback),
        ])
    elif "days" in clean:
        pair = parse_day_range(clean["days"])
    elif "days_min" in clean and "days_max" in clean:
        pair = parse_day_range([clean["days_min"], clean["days_max"]])
    if pair is None:
        clean.pop("days", None)
        clean.pop("days_min", None)
        clean.pop("days_max", None)
        return clean, True
    clean["days"] = pair[1]
    clean["days_min"] = pair[0]
    clean["days_max"] = pair[1]
    return clean, False


class AgentTravelState(TravelState):
    days_min: FieldValue = Field(default_factory=FieldValue)
    days_max: FieldValue = Field(default_factory=FieldValue)
    end_date: FieldValue = Field(default_factory=FieldValue)
    destinations: FieldValue = Field(default_factory=FieldValue)
    order: FieldValue = Field(default_factory=FieldValue)
    days_per_city: FieldValue = Field(default_factory=FieldValue)
    travelers: FieldValue = Field(default_factory=FieldValue)
    room_type: FieldValue = Field(default_factory=FieldValue)
    party_confirmed: FieldValue = Field(default_factory=FieldValue)


def coerce_travel_state(value: Any) -> AgentTravelState | None:
    """Normalize persisted/context state without dropping agent-side fields."""
    if value is None:
        return None
    if isinstance(value, AgentTravelState):
        return value
    if isinstance(value, TravelState):
        return AgentTravelState.model_validate(value.model_dump(mode="python"))
    if isinstance(value, (str, bytes, bytearray)):
        raw = bytes(value).strip() if isinstance(value, (bytes, bytearray)) else value.strip()
        if not raw:
            return None
        return AgentTravelState.model_validate_json(raw)
    if isinstance(value, Mapping):
        return AgentTravelState.model_validate(dict(value))
    raise TypeError(f"unsupported travel_state type: {type(value).__name__}")


def ensure_day_fields(state: AgentTravelState) -> None:
    days = state.days
    if state.get("days_max") is None and days.is_set():
        state.days_max = days.model_copy()
    if state.get("days_min") is None and days.is_set():
        state.days_min = days.model_copy()


def day_max_value(state: TravelState | dict[str, Any] | None) -> int | None:
    if state is None:
        return None
    if isinstance(state, dict):
        try:
            state = AgentTravelState.model_validate(state)
        except ValueError:
            return None
    value = state.get("days_max") if isinstance(state, AgentTravelState) else None
    if value is None:
        value = state.get("days")
    try:
        number = int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return number if number and number > 0 else None
