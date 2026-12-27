"""Deterministic next-question planning from a reduced, typed state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Protocol

from src.agent.travel_state import coerce_travel_state

PREFERENCE_OPTIONS = [
    "经典景点｜第一次去，标志性景点都想看",
    "美食优先｜吃和逛并重",
    "轻松慢游｜少赶路，多留白",
    "人文历史｜博物馆、古迹、老街",
    "自然风光｜山水、公园、徒步",
    "拍照出片｜机位、观景、夜景",
]


class RouteDraftView(Protocol):
    origin: str | None
    destinations: list[str] | None
    days_total: int | None
    start_date: date | None
    preferences: str | None
    days_per_city: list[int] | None
    date_error: str | None
    answer_error: str | None
    destination_error: str | None
    pending: str | None


@dataclass(frozen=True)
class QuestionPlan:
    field: str
    question: str
    input_type: str = "text"
    options: tuple[str, ...] = ()
    min: str | None = None
    max: str | None = None
    kind: str = "state"

    def pending(self, topic_id: str | None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "topic_id": topic_id,
            "slot": self.field,
            "field": self.field,
            "kind": self.kind,
            "question": self.question,
            "options": list(self.options),
            "input_type": self.input_type,
        }
        if self.input_type in {"date", "date_range"}:
            payload.update(min=self.min, max=self.max)
        return payload


def _date_window(today: date) -> tuple[str, str]:
    return today.isoformat(), (today + timedelta(days=365)).isoformat()


def _split_options(destinations: list[str], days: int) -> tuple[str, ...]:
    """Return the established three route-split options without text parsing."""
    count = len(destinations)
    if count < 1 or days < count or count > 3:
        return ()
    base, remainder = divmod(days, count)
    if count == 1:
        return (f"{destinations[0]} {days} 天",)
    last = [base] * count
    last[-1] += remainder
    first = [base] * count
    first[0] += remainder
    spread = [base + (1 if index < remainder else 0) for index in range(count)]
    unique: list[list[int]] = []
    for values in (last, first, spread):
        if values not in unique:
            unique.append(values)
    return tuple(
        " · ".join(
            f"{city} {count_value} 天"
            for city, count_value in zip(destinations, values)
        )
        for values in unique[:3]
    )


def plan_route_question(draft: RouteDraftView, today: date) -> QuestionPlan | None:
    """Preserve the established route-question order and option semantics."""
    minimum, maximum = _date_window(today)

    def dated(field: str, question: str, input_type: str) -> QuestionPlan:
        return QuestionPlan(
            field=field,
            question=question,
            input_type=input_type,
            min=minimum,
            max=maximum,
            kind="route",
        )

    if draft.date_error:
        kind = "date_range" if draft.start_date is None else "start_date"
        return dated(
            "route_date_range" if kind == "date_range" else "route_start_date",
            draft.date_error,
            "date_range" if kind == "date_range" else "date",
        )
    if draft.answer_error:
        return QuestionPlan(
            field=f"route_{draft.pending or 'answer'}",
            question=draft.answer_error,
            kind="route",
        )
    if not draft.origin:
        return QuestionPlan("route_origin", "从哪里出发？", kind="route")
    destinations = list(draft.destinations or [])
    if draft.destination_error or not destinations:
        return QuestionPlan("route_destinations", "想去哪些城市？", kind="route")
    if len(destinations) > 3:
        return QuestionPlan(
            "route_too_many",
            "这次先比较哪 3 个城市？（目前最多比较 3 个）",
            kind="route",
        )
    total = draft.days_total if (
        draft.days_total is not None and 1 <= draft.days_total <= 30
    ) else None
    if draft.start_date is None or draft.start_date < today:
        if total is None:
            return dated("route_date_range", "哪天出发、哪天返程？", "date_range")
        return dated("route_start_date", "哪天出发？", "date")
    if total is None:
        return dated("route_end_date", "哪天返程？", "date")
    if total < len(destinations):
        return QuestionPlan(
            "route_too_few_days",
            f"只有 {total} 天，不够每个城市至少 1 天，要玩几天？",
            kind="route",
        )
    if not (draft.preferences or "").strip():
        return QuestionPlan(
            "route_preferences",
            "这次更想怎么玩？",
            options=tuple(PREFERENCE_OPTIONS),
            kind="route",
        )
    if draft.days_per_city is None:
        return QuestionPlan(
            "route_days_per_city",
            "每个城市各玩几天？",
            options=_split_options(destinations, total),
            kind="route",
        )
    allocated = sum(draft.days_per_city)
    if allocated != total:
        return QuestionPlan(
            "route_days_mismatch",
            f"加起来是 {allocated} 天，和你说的 {total} 天不一致，按哪个？",
            options=(
                f"按 {total} 天｜请重新分配",
                f"按 {allocated} 天｜把总天数改成 {allocated} 天",
            ),
            kind="route",
        )
    return None


def plan_state_question(travel_state: Any, today: date) -> QuestionPlan | None:
    """Single-trip fallback used before a route draft exists."""
    state = coerce_travel_state(travel_state)
    if state is None:
        state = coerce_travel_state({})
    assert state is not None
    minimum, maximum = _date_window(today)
    if not state.get("dest"):
        return QuestionPlan("dest", "想去哪个城市？", kind="travel")
    days = state.get("days")
    if type(days) is not int or not 1 <= days <= 30:
        return QuestionPlan("days", "想玩几天（1–30 天）？", kind="travel")
    start = state.get("start_date")
    if isinstance(start, str):
        try:
            parsed = date.fromisoformat(start)
        except ValueError:
            parsed = None
    else:
        parsed = start if isinstance(start, date) else None
    if parsed is None or parsed < today:
        return QuestionPlan(
            "start_date", "哪天出发？", "date", min=minimum, max=maximum,
            kind="travel",
        )
    return None


def plan_question(
    *,
    travel_state: Any,
    route_draft: Any,
    today: date,
    route_phase: bool,
    validation_reask: dict[str, Any] | None = None,
) -> QuestionPlan | None:
    """Choose exactly one next question, prioritizing an invalid-answer reask."""
    date_min, date_max = _date_window(today)
    if isinstance(validation_reask, dict) and validation_reask.get("question"):
        field = str(validation_reask.get("field") or "message")
        payload = validation_reask
        input_type = str(payload.get("input_type") or "text")
        dated = input_type in {"date", "date_range"}
        kind = "reask"
        return QuestionPlan(
            field=field,
            question=str(payload["question"]),
            input_type=input_type,
            options=tuple(str(item) for item in payload.get("options") or []),
            min=str(payload.get("min")) if payload.get("min") else (
                date_min if dated else None
            ),
            max=str(payload.get("max")) if payload.get("max") else (
                date_max if dated else None
            ),
            kind=kind,
        )
    if route_phase and route_draft is not None:
        # The reducer always hands over its typed RouteDraft. Avoid importing
        # route_plan here: route planning adapts back to this planner, and a
        # reverse dependency would create an import cycle.
        return plan_route_question(route_draft, today)
    return plan_state_question(travel_state, today)
