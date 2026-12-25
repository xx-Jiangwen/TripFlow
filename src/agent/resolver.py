"""Deterministic-first Turn Resolver (design §8.3)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from src.json_utils import extract_json
from src.destinations import SUPPORTED_CITIES, resolve_dest
from src.state.travel_state import TravelState

from .guide_intent import guide_queries
from .route_parsing import (
    RouteParse,  # noqa: F401 - compatibility re-export
    _CITIES,
    _number,
    invalid_date_token_feedback,
    parse_date_value,
    parse_date_range_value,
    parse_route,
)
from .travel_state import (
    AgentTravelState,
    day_max_value,
    ensure_day_fields,
    parse_day_range_from_text,
)
from .intent import Ambiguity, RelatedTopic, ResolverModelOutput, TurnIntent
from .store import ResolverContext

logger = logging.getLogger("tripflow")

SHANGHAI = ZoneInfo("Asia/Shanghai")
_ANAPHORA = re.compile(r"(那|这个|那个|第二个|也|呢|换|刚才|上面|它|其)")
_PLANNING_INTENT_RE = re.compile(r"规划|安排|行程|攻略|旅游|旅行|玩")
_DATE_SLOTS = frozenset({
    "start_date", "end_date", "date", "date_range", "出发日期", "返程日期", "日期",
})


@dataclass(frozen=True)
class ResolverConfig:
    confidence_threshold: float = 0.5
    timeout_s: float = 8.0
    max_topics: int = 20


@dataclass
class TurnResolution:
    intent: TurnIntent
    topic: dict[str, Any] | None
    topics: list[dict[str, Any]]
    switched: bool = False
    paused: bool = False
    route_retry_artifact_id: str | None = None

    @property
    def topic_id(self) -> str | None:
        return self.topic.get("topic_id") if self.topic else self.intent.topic_id

    @property
    def trip_id(self) -> str | None:
        return self.topic.get("trip_id") if self.topic else None

    def event(self) -> dict[str, Any]:
        return {
            "kind": self.intent.kind,
            "topic_id": self.topic_id,
            "topic_title": self.topic.get("title") if self.topic else None,
            "switched": self.switched,
        }


def _people_value(text: str) -> list[str] | None:
    match = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*(?:个)?人", text)
    if not match:
        if "一家三口" in text:
            return ["成人", "成人", "儿童"]
        return None
    count = _number(match.group(1))
    if not count or count < 1:
        return None
    n = min(count, 20)
    return ["成人"] * n if n <= 3 else ["成人", "儿童"] + ["成人"] * (n - 2)






def find_destination(text: str) -> str | None:
    """Return a destination only when the text contains a destination marker."""
    return parse_route(text).destination


def find_mentioned_city(text: str) -> str | None:
    """Return the last supported city, regardless of route role."""
    route = parse_route(text)
    if route.mentioned:
        return route.mentioned[-1]
    return resolve_dest(text) if text and text.strip() in SUPPORTED_CITIES else None


def _heuristic_params(text: str, reference: date) -> dict[str, Any]:
    params: dict[str, Any] = {}
    route = parse_route(text)
    if route.destination:
        params["dest"] = route.destination
    elif _PLANNING_INTENT_RE.search(text):
        candidates = tuple(dict.fromkeys(
            city for city in route.mentioned if city != route.origin
        ))
        if len(candidates) == 1:
            params["dest"] = candidates[0]
    if route.origin:
        params["origin"] = route.origin
    parsed_date = parse_date_value(text, reference)
    if parsed_date:
        params["start_date"] = parsed_date.isoformat()
    day_range = parse_day_range_from_text(text)
    if day_range:
        params["days"] = day_range[1]
        if day_range[0] != day_range[1]:
            params["days_min"], params["days_max"] = day_range
    people = _people_value(text)
    if people:
        params["members"] = people
    budget = re.search(
        r"(?:预算|大概|约)\s*(\d+(?:\.\d+)?)\s*(k|千|元|块)?",
        text, flags=re.IGNORECASE,
    )
    if budget:
        value = float(budget.group(1))
        if (budget.group(2) or "").lower() in ("k", "千"):
            value *= 1000
        params["budget_cny"] = int(value)
    return params


def _parse_slot(slot: str, text: str, reference: date) -> dict[str, Any]:
    slot = (slot or "").strip()
    if slot in ("date_range", "入住和退房日期", "住宿日期"):
        parsed_range = parse_date_range_value(text, reference)
        if parsed_range is None:
            return {}
        return {
            "start_date": parsed_range[0].isoformat(),
            "end_date": parsed_range[1].isoformat(),
        }
    if slot in ("start_date", "date", "出发日期", "日期"):
        parsed = parse_date_value(text, reference)
        return {"start_date": parsed.isoformat()} if parsed else {}
    if slot in ("members", "people", "人数", "同行人"):
        parsed = _people_value(text)
        return {"members": parsed} if parsed else {}
    if slot in ("dest", "destination", "city", "目的地"):
        parsed = find_destination(text) or find_mentioned_city(text)
        return {"dest": parsed} if parsed else {}
    if slot in ("origin", "出发地", "出发城市", "起点", "from"):
        parsed_params = _heuristic_params(text, reference)
        route_values = {
            key: parsed_params[key]
            for key in ("origin", "dest") if key in parsed_params
        }
        if route_values:
            return route_values
        parsed = find_destination(text) or find_mentioned_city(text)
        return {"origin": parsed} if parsed else {}
    if slot in ("days", "天数"):
        day_range = parse_day_range_from_text(text)
        if not day_range:
            return {}
        parsed = {"days": day_range[1]}
        if day_range[0] != day_range[1]:
            parsed["days_min"], parsed["days_max"] = day_range
        return parsed
    return _heuristic_params(text, reference)


def _state_summary(topic: dict[str, Any] | None) -> str:
    if not topic:
        return "无当前话题状态"
    state = _topic_state(topic)
    values = []
    for name in (
        "dest", "destinations", "origin", "start_date", "end_date",
        "days", "days_min", "days_max", "order", "days_per_city",
        "travelers", "room_type", "party_confirmed",
        "members", "budget_cny", "interests",
    ):
        value = state.get(name)
        if value is not None:
            values.append(f"{name}={json.dumps(value, ensure_ascii=False)}")
    return "；".join(values) or "尚无已确认事实"


def _topic_state(topic: dict[str, Any] | None) -> TravelState:
    if not topic:
        return AgentTravelState()
    raw = topic.get("travel_state")
    try:
        state = AgentTravelState.model_validate(raw) if isinstance(raw, dict) else (
            AgentTravelState.model_validate_json(raw)
            if isinstance(raw, str) and raw else AgentTravelState()
        )
        ensure_day_fields(state)
        return state
    except ValueError:
        return AgentTravelState()


def _topic_destination(topic: dict[str, Any] | None) -> str | None:
    return _topic_state(topic).get("dest")


def _topic_date_range(topic: dict[str, Any] | None) -> tuple[date | None, date | None]:
    if not topic:
        return None, None
    state = _topic_state(topic)
    raw_start = state.get("start_date") or topic.get("start_date")
    try:
        start = date.fromisoformat(str(raw_start)) if raw_start else None
    except ValueError:
        start = None
    raw_end = topic.get("end_date")
    try:
        end = date.fromisoformat(str(raw_end)) if raw_end else None
    except ValueError:
        end = None
    if start and end is None:
        try:
            end = start + timedelta(days=max(0, int(day_max_value(state) or 1) - 1))
        except (TypeError, ValueError):
            end = start
    return start, end


def _dates_overlap_or_missing(topic: dict[str, Any] | None,
                              new_params: dict[str, Any]) -> bool:
    current_start, current_end = _topic_date_range(topic)
    if current_start is None:
        return True
    raw_new = new_params.get("start_date")
    if not raw_new:
        return True
    try:
        new_start = date.fromisoformat(str(raw_new))
        new_max = new_params.get("days_max") or new_params.get("days", 1)
        new_end = new_start + timedelta(days=max(0, int(new_max or 1) - 1))
    except (TypeError, ValueError):
        return True
    current_end = current_end or current_start
    return new_start <= current_end and new_end >= current_start


def _model_keeps_current(intent: TurnIntent, current_destination: str | None,
                         threshold: float) -> bool:
    if intent.kind != "continue" or intent.confidence < threshold:
        return False
    if not current_destination or current_destination not in (intent.rewritten or ""):
        return False
    rewritten_destination = find_destination(intent.rewritten or "")
    return rewritten_destination in (None, current_destination)


def _topic_index(ctx: ResolverContext, message: str, limit: int) -> list[dict[str, Any]]:
    if len(ctx.topics) <= limit:
        return list(ctx.topics)
    selected = list(ctx.topics[:limit])
    ids = {str(topic["topic_id"]) for topic in selected}
    for topic in ctx.topics[limit:]:
        title = str(topic.get("title") or "")
        destination = _topic_destination(topic) or ""
        if (title and title in message) or (destination and destination in message):
            if str(topic["topic_id"]) not in ids:
                selected.append(topic)
                ids.add(str(topic["topic_id"]))
    return selected


def _raw_tail(history: list[dict[str, Any]], turns: int = 2) -> list[dict[str, Any]]:
    indexes = sorted({int(row.get("turn_index", 0)) for row in history})[-turns:]
    return [row for row in history if int(row.get("turn_index", 0)) in indexes]


def _allowed_facts(history: list[dict[str, Any]], topics: list[dict[str, Any]]) -> str:
    parts = [
        str(row.get("content") or "")
        for row in _raw_tail(history)
    ]
    for topic in topics:
        parts.append(str(topic.get("title") or ""))
        parts.append(json.dumps(topic.get("travel_state"), ensure_ascii=False, default=str))
    return "\n".join(parts)


def guard_rewrite(rewritten: str, original: str, history: list[dict[str, Any]],
                  topics: list[dict[str, Any]], reference: date) -> tuple[str, list[str]]:
    """Reject a rewrite that introduces a city, date, or number from nowhere."""
    if not rewritten or rewritten == original:
        return rewritten, []
    allowed = f"{original}\n{_allowed_facts(history, topics)}"
    offending: list[str] = []

    for city in _CITIES:
        if city in rewritten and city not in allowed:
            offending.append(city)

    rewritten_dates = {parsed.isoformat() for parsed in
                       [parse_date_value(rewritten, reference)] if parsed is not None}
    allowed_dates = {parsed.isoformat() for parsed in
                     [parse_date_value(allowed, reference)] if parsed is not None}
    offending.extend(sorted(d for d in rewritten_dates if d not in allowed_dates))

    date_pattern = re.compile(
        r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}\s*(?:月|[./-])\s*\d{1,2}\s*(?:日|号)?|"
        r"\d{1,2}\s*(?:日|号)|[下下本周]{0,2}周[一二三四五六日天]"
    )
    rewrite_numbers = re.findall(r"\d+", date_pattern.sub(" ", rewritten))
    allowed_numbers = re.findall(r"\d+", date_pattern.sub(" ", allowed))
    allowed_set = set(allowed_numbers)
    offending.extend(n for n in rewrite_numbers if n not in allowed_set)

    unique = list(dict.fromkeys(offending))
    if unique:
        logger.info("[resolver] rewrite_rejected entity=%s", unique[0])
        return original, unique
    return rewritten, []


class TurnResolver:
    def __init__(self, store: Any, llm: Any = None,
                 config: ResolverConfig | None = None, history_index: Any = None):
        self.store = store
        self.llm = llm
        self.config = config or ResolverConfig()
        self.history_index = history_index

    async def resolve(self, user_id: str, conversation_id: str, *,
                      message: str, turn_index: int,
                      history: list[dict[str, Any]],
                      answer_to: str | None = None) -> TurnResolution:
        started = time.monotonic()
        ctx = await self.store.resolver_context(user_id, conversation_id)
        pending = await self.store.get_pending_need_input(user_id, conversation_id)
        if isinstance(pending, dict) and pending.get("kind") == "memory":
            # Memory questions live in the same slot but are host work.
            pending = None
        current = ctx.current_topic
        pending_slot = str(
            (pending or {}).get("slot") or (pending or {}).get("field") or ""
        )
        if pending_slot.startswith("route_"):
            # Route answers are parsed by the route state machine from its
            # persisted draft. The generic resolver must not reinterpret a
            # city split such as "3 3 4" as travel-state edits or a new topic.
            intent = TurnIntent(
                kind="answer_pending",
                topic_id=current.get("topic_id") if current else None,
                trip_ref=current.get("trip_id") if current else None,
                rewritten=message,
                slot_answers={},
                source="rule",
                confidence=1.0,
                trace={"route_pending": pending_slot},
            )
            await self.store.record_turn_intent(
                user_id, conversation_id, turn_index,
                topic_id=current.get("topic_id") if current else None,
                trip_id=current.get("trip_id") if current else None,
                intent=intent.model_dump(mode="json"),
            )
            await self.store.clear_pending_need_input(user_id, conversation_id)
            return TurnResolution(
                intent=intent,
                topic=current,
                topics=ctx.topics,
                switched=False,
                paused=False,
            )
        pending_answer = self._pending_answer(pending, message, ctx.conversation_date)
        answer_matches = bool(
            pending and self._answer_target_matches(pending, answer_to)
        )
        past_date_feedback = (
            self._past_date_answer_feedback(
                pending, pending_answer, ctx.conversation_date,
            )
            if answer_matches and pending_answer is not None
            else None
        )
        if (
            pending
            and answer_matches
            and (pending_answer is None or past_date_feedback is not None)
        ):
            reply, need_input = self._answer_rejection(
                pending, message, ctx.conversation_date,
                reply_override=past_date_feedback,
            )
            intent = TurnIntent(
                kind="answer_rejected",
                topic_id=current.get("topic_id") if current else None,
                trip_ref=current.get("trip_id") if current else None,
                rewritten=message,
                source="rule",
                confidence=1.0,
                trace={
                    "rejected_answer": message[:500],
                    "slot": pending_slot,
                    "reply": reply,
                    "need_input": need_input,
                },
            )
            await self.store.record_turn_intent(
                user_id, conversation_id, turn_index,
                topic_id=current.get("topic_id") if current else None,
                trip_id=current.get("trip_id") if current else None,
                intent=intent.model_dump(mode="json"),
            )
            return TurnResolution(
                intent=intent,
                topic=current,
                topics=ctx.topics,
                switched=False,
                paused=False,
            )
        switched = False
        planned_queries = guide_queries(message)
        retry_artifact_id = (
            await self.recent_route_retry_artifact(
                user_id, conversation_id, message,
            )
            if not pending and not pending_answer else None
        )

        if retry_artifact_id:
            intent = TurnIntent(
                kind="continue",
                topic_id=current.get("topic_id") if current else None,
                trip_ref=current.get("trip_id") if current else None,
                rewritten=message,
                source="rule",
                confidence=1.0,
                trace={
                    "route_retry_artifact_id": retry_artifact_id,
                    "model_used": False,
                },
            )
            topic = current
        elif pending_answer:
            intent, topic = await self._answer_pending(
                user_id, conversation_id, turn_index, message, pending or {},
                pending_answer, current, ctx.conversation_date,
            )
            switched = bool(current and topic and topic["topic_id"] != current["topic_id"])
        else:
            switch_topic = self._match_switch(ctx, message)
            if switch_topic is not None:
                topic = await self.store.switch_topic(
                    user_id, conversation_id, str(switch_topic["topic_id"]),
                )
                switched = bool(current and topic["topic_id"] != current["topic_id"])
                intent = TurnIntent(
                    kind="switch_topic", topic_id=topic["topic_id"],
                    trip_ref=topic.get("trip_id"), rewritten=message,
                    source="rule", confidence=1.0,
                )
            else:
                model_intent = await self._model_intent(
                    user_id, message, current, ctx, pending, history,
                )
                intent = model_intent
                route = parse_route(message)
                destination = route.destination
                current_destination = _topic_destination(current)
                params = _heuristic_params(message, ctx.conversation_date)

                # A departure city or bare location mention is not a route
                # destination. Keep the model from splitting/renaming a topic
                # merely because such a city appeared.
                if current and route.mentioned and not route.destinations:
                    intent.kind = "continue"
                    intent.topic_id = current["topic_id"]
                    intent.trace["destination_marker"] = None

                explicit_replace = bool(
                    current and current_destination and route.explicit_replacement
                    and len(route.destinations) == 1
                )
                if explicit_replace:
                    applied, rejected, _ = await self.store.apply_topic_state(
                        user_id, conversation_id, current["topic_id"],
                        params=params, turn_index=turn_index,
                        source=f"resolver explicit replacement turn {turn_index}",
                        explicit_fields={"dest"},
                    )
                    intent.kind = "continue"
                    intent.topic_id = current["topic_id"]
                    intent.slot_answers.update({
                        key: params[key] for key in applied if key in params
                    })
                    intent.trace["deterministic_replacement"] = destination
                    intent.trace["state_rejected"] = rejected
                    topic = current
                else:
                    candidate_change = bool(
                        destination and current_destination
                        and destination != current_destination
                    )
                    ask_ambiguity = bool(
                        candidate_change
                        and _dates_overlap_or_missing(current, params)
                        and not _model_keeps_current(
                            intent, current_destination,
                            self.config.confidence_threshold,
                        )
                    )
                    if ask_ambiguity:
                        question = f"换成{destination}，还是另开一趟？"
                        intent.kind = "new_topic"
                        intent.topic_id = current["topic_id"] if current else None
                        intent.ambiguity = Ambiguity(question=question, options=["替换", "另开"])
                        await self.store.set_pending_need_input(user_id, conversation_id, {
                            "topic_id": current["topic_id"] if current else None,
                            "slot": "topic_mode",
                            "question": question,
                            "options": ["替换", "另开"],
                            "new_destination": destination,
                        })
                        topic = current
                    else:
                        if candidate_change and not _dates_overlap_or_missing(current, params):
                            # Non-overlapping dates make this a separate trip;
                            # never write the new city into the current topic.
                            intent.kind = "new_topic"
                            intent.topic_id = None
                            intent.trace["non_overlapping_new_trip"] = destination
                        topic = await self._resolve_topic(
                            user_id, conversation_id, turn_index, message, intent,
                            current, ctx.topics, ctx.conversation_date,
                        )

        intent.guide_queries = planned_queries
        if not pending_answer:
            rewrite, rejected = guard_rewrite(
                intent.rewritten, message, history,
                [t for t in [current, topic] if t], ctx.conversation_date,
            )
            intent.rewritten = rewrite
            if rejected:
                intent.trace["rewrite_rejected"] = rejected

        if topic is not None:
            intent.topic_id = topic.get("topic_id")
            intent.trip_ref = topic.get("trip_id")
        if intent.needs_history:
            # history_search belongs to step 3; persist/trace the demand now.
            intent.trace["needs_history"] = True
        intent.trace["resolver_latency_ms"] = int((time.monotonic() - started) * 1000)
        intent.trace["model_used"] = bool(intent.trace.get("model_used"))

        paused = intent.ambiguity is not None
        await self.store.record_turn_intent(
            user_id, conversation_id, turn_index,
            topic_id=topic.get("topic_id") if topic else None,
            trip_id=topic.get("trip_id") if topic else None,
            intent=intent.model_dump(mode="json"),
        )
        if pending and not paused:
            await self.store.clear_pending_need_input(user_id, conversation_id)
        return TurnResolution(
            intent=intent, topic=topic, topics=ctx.topics,
            switched=switched, paused=paused,
            route_retry_artifact_id=retry_artifact_id,
        )

    async def recent_route_retry_artifact(
        self,
        user_id: str,
        conversation_id: str,
        message: str,
    ) -> str | None:
        """Map a short retry command to the newest retryable route artifact."""
        compact = re.sub(r"[\s，。,.！!？?]", "", message or "").casefold()
        if compact not in {
            "重试查询", "重试", "再查航班", "重试航班",
            "重新查询航班", "重新查询", "再查一次",
        }:
            return None
        from .route.actions import _itinerary_city_order, _retryable_route_legs

        lister = getattr(self.store, "artifact_cards", None)
        if callable(lister):
            cards = await lister(user_id, conversation_id, limit=30)
        else:
            raw = getattr(self.store, "artifacts", [])
            cards = sorted(
                (
                    card for card in raw
                    if card.get("user_id") == user_id
                    and card.get("conversation_id") == conversation_id
                ),
                key=lambda card: int(card.get("turn_index") or 0),
                reverse=True,
            )[:30]
        for card in cards:
            renderer = card.get("renderer")
            provenance = card.get("provenance")
            provenance = provenance if isinstance(provenance, dict) else {}
            if renderer == "itinerary" and provenance.get("stage") != "final":
                continue
            if renderer not in {"route-compare", "itinerary"}:
                continue
            try:
                entry = await self.store.get_artifact_for_conversation(
                    user_id, conversation_id, str(card.get("id") or ""),
                )
            except Exception:  # noqa: BLE001 - try the next recent card
                continue
            entry_provenance = entry.get("provenance")
            entry_provenance = (
                entry_provenance if isinstance(entry_provenance, dict) else {}
            )
            if renderer == "route-compare":
                if _retryable_route_legs(entry.get("data")):
                    return str(entry.get("id") or card.get("id"))
                continue
            route_id = entry_provenance.get("route_artifact_id")
            route_index = entry_provenance.get("route_index")
            if not isinstance(route_id, str) or not route_id:
                try:
                    draft = await self.store.get_artifact_for_conversation(
                        user_id, conversation_id,
                        str(entry_provenance.get("itinerary_artifact_id") or ""),
                    )
                except Exception:  # noqa: BLE001
                    draft = {}
                draft_provenance = draft.get("provenance")
                draft_provenance = (
                    draft_provenance
                    if isinstance(draft_provenance, dict) else {}
                )
                route_id = draft_provenance.get("route_artifact_id")
                route_index = draft_provenance.get("route_index")
            if not isinstance(route_id, str) or not route_id:
                continue
            try:
                route_artifact = await self.store.get_artifact_for_conversation(
                    user_id, conversation_id, route_id,
                )
            except Exception:  # noqa: BLE001
                continue
            if route_artifact.get("renderer") != "route-compare":
                continue
            order = _itinerary_city_order(entry.get("data"))
            if _retryable_route_legs(
                route_artifact.get("data"),
                route_index if type(route_index) is int else None,
                order,
            ):
                return str(entry.get("id") or card.get("id"))
        return None

    @staticmethod
    def _pending_answer(pending: dict[str, Any] | None, message: str,
                        reference: date) -> dict[str, Any] | str | None:
        if not pending:
            return None
        options = [str(option) for option in pending.get("options") or []]
        for option in options:
            if option and option in message:
                return option
        slot = str(pending.get("slot") or pending.get("field") or "")
        if pending.get("input_type") == "date_range":
            parsed_range = parse_date_range_value(message, reference)
            if parsed_range is not None:
                return {
                    "start_date": parsed_range[0].isoformat(),
                    "end_date": parsed_range[1].isoformat(),
                }
        parsed = _parse_slot(slot, message, reference)
        if parsed:
            return parsed
        return message if message.strip() in options else None

    @staticmethod
    def _answer_target_matches(
        pending: dict[str, Any],
        answer_to: str | None,
    ) -> bool:
        if not isinstance(answer_to, str) or not answer_to:
            return False
        pending_slot = str(
            pending.get("slot") or pending.get("field") or ""
        )
        return bool(
            pending_slot
            and answer_to.removeprefix("route_")
            == pending_slot.removeprefix("route_")
        )

    @staticmethod
    def _answer_rejection(
        pending: dict[str, Any],
        message: str,
        reference: date,
        *,
        reply_override: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        slot = str(pending.get("slot") or pending.get("field") or "")
        question = str(pending.get("question") or "请补充信息").strip()
        if reply_override:
            reply = reply_override
        elif slot in _DATE_SLOTS:
            reply = (
                invalid_date_token_feedback(message, reference)
                or "没认出这个日期，请重新输入"
            )
        else:
            reply = f"没看懂这个回答，请按「{question}」再答一次"
        if slot == "date_range":
            input_type = "date_range"
        else:
            input_type = str(
                pending.get("input_type")
                or ("date" if slot in _DATE_SLOTS else "text")
            )
        need_input: dict[str, Any] = {
            "question": question,
            "options": [str(option) for option in pending.get("options") or []],
            "field": slot,
            "input_type": input_type,
        }
        if input_type in {"date", "date_range"}:
            need_input["min"] = pending.get("min") or reference.isoformat()
            need_input["max"] = pending.get("max") or (
                reference + timedelta(days=365)
            ).isoformat()
        return reply.rstrip("。") + "。", need_input

    @staticmethod
    def _past_date_answer_feedback(
        pending: dict[str, Any],
        answer: dict[str, Any] | str,
        reference: date,
    ) -> str | None:
        slot = str(pending.get("slot") or pending.get("field") or "")
        input_type = str(pending.get("input_type") or "")
        if slot not in _DATE_SLOTS and input_type not in {"date", "date_range"}:
            return None
        if not isinstance(answer, dict):
            return None
        for key in ("start_date", "end_date"):
            raw = answer.get(key)
            if not raw:
                continue
            try:
                parsed = date.fromisoformat(str(raw))
            except ValueError:
                continue
            if parsed < reference:
                return "这个日期已经过了，请换一个今天之后的日期"
        return None

    async def _answer_pending(
        self,
        user_id: str,
        conversation_id: str,
        turn_index: int,
        message: str,
        pending: dict[str, Any],
        answer: dict[str, Any] | str,
        current: dict[str, Any] | None,
        reference: date,
    ) -> tuple[TurnIntent, dict[str, Any] | None]:
        if isinstance(answer, str) and answer in ("替换", "另开"):
            destination = str(pending.get("new_destination") or find_destination(message) or "")
            if answer == "另开":
                title = f"{destination}旅行" if destination else "新话题"
                topic = await self.store.create_topic(
                    user_id, conversation_id, turn_index=turn_index,
                    title=title, destination=destination or None,
                )
                intent = TurnIntent(
                    kind="answer_pending", topic_id=topic["topic_id"],
                    trip_ref=topic.get("trip_id"),
                    rewritten=f"我想开一趟去{destination}的新行程" if destination else message,
                    slot_answers={"topic_mode": "另开", **(
                        {"dest": destination} if destination else {}
                    )},
                    source="rule", confidence=1.0,
                )
                return intent, topic
            if current is None:
                raise ValueError("没有可替换的当前话题")
            applied, rejected, state = await self.store.apply_topic_state(
                user_id, conversation_id, current["topic_id"],
                params={"dest": destination}, turn_index=turn_index,
                source=f"resolver pending turn {turn_index}",
                explicit_fields={"dest"},
            )
            intent = TurnIntent(
                kind="answer_pending", topic_id=current["topic_id"],
                trip_ref=current.get("trip_id"),
                rewritten=f"我想把当前行程改去{destination}" if destination else message,
                slot_answers={"topic_mode": "替换", **(
                    {"dest": destination} if destination else {}
                )},
                source="rule", confidence=1.0,
                trace={"state_applied": applied, "state_rejected": rejected},
            )
            return intent, current

        params = answer if isinstance(answer, dict) else {}
        topic = current
        if topic is None:
            destination = params.get("dest")
            topic = await self.store.create_topic(
                user_id, conversation_id, turn_index=turn_index,
                title=f"{destination}旅行" if destination else "旅行话题",
                destination=destination,
                start_date=params.get("start_date"),
            )
        elif params:
            applied, rejected, state = await self.store.apply_topic_state(
                user_id, conversation_id, str(topic["topic_id"]),
                params=params, turn_index=turn_index,
                source=f"resolver pending turn {turn_index}",
                explicit_fields=set(params),
            )
            params = {**params, "_applied": applied, "_rejected": rejected}
        destination = _topic_destination(topic)
        start = params.get("start_date")
        if start and destination:
            rewritten = f"我想 {start} 出发去{destination}"
        elif start:
            rewritten = f"我想 {start} 出发"
        else:
            rewritten = message
        intent = TurnIntent(
            kind="answer_pending",
            topic_id=topic["topic_id"] if topic else None,
            trip_ref=topic.get("trip_id") if topic else None,
            rewritten=rewritten,
            slot_answers={k: v for k, v in params.items() if not k.startswith("_")},
            source="rule", confidence=1.0,
            trace={k: v for k, v in params.items() if k.startswith("_")},
        )
        return intent, topic

    @staticmethod
    def _match_switch(ctx: ResolverContext, message: str) -> dict[str, Any] | None:
        mentioned = find_mentioned_city(message)
        for topic in ctx.topics:
            title = str(topic.get("title") or "")
            topic_dest = _topic_destination(topic)
            if (title and title in message) or (mentioned and mentioned == topic_dest):
                if ctx.current_topic and topic["topic_id"] == ctx.current_topic["topic_id"]:
                    return None
                return topic
        if any(token in message for token in ("刚才那趟", "上一个", "上一趟")):
            current_id = ctx.current_topic.get("topic_id") if ctx.current_topic else None
            for topic in ctx.topics:
                if topic["topic_id"] != current_id:
                    return topic
        return None

    async def _recalled_topics(self, user_id: str, query: str,
                               ctx: ResolverContext) -> list[dict[str, Any]]:
        if len(ctx.topics) <= self.config.max_topics:
            return list(ctx.topics)
        if self.history_index is None:
            return _topic_index(ctx, query, self.config.max_topics)
        try:
            hits = await self.history_index.topic_candidates(
                user_id, query, limit=self.config.max_topics,
            )
            by_id = {str(topic["topic_id"]): topic for topic in ctx.topics}
            recalled = [
                by_id[str(hit.get("topic_id"))]
                for hit in hits if str(hit.get("topic_id")) in by_id
            ]
            if recalled:
                return recalled
        except Exception as exc:  # noqa: BLE001 - deterministic 2b fallback
            logger.warning("[resolver] topic recall fallback: %s", type(exc).__name__)
        return _topic_index(ctx, query, self.config.max_topics)

    async def _model_intent(self, user_id: str, message: str,
                            current: dict[str, Any] | None,
                            ctx: ResolverContext, pending: dict[str, Any] | None,
                            history: list[dict[str, Any]]) -> TurnIntent:
        if self.llm is None:
            destination = find_destination(message)
            if current is None and not destination:
                destination = find_mentioned_city(message)
            if current is None:
                kind = "chitchat" if not destination and "?" not in message and "？" not in message else "new_topic"
            else:
                kind = "continue"
            return TurnIntent(
                kind=kind, topic_id=current["topic_id"] if current else None,
                rewritten=message, source="rule", confidence=1.0,
                trace={"model_used": False},
            )

        topics = await self._recalled_topics(user_id, message, ctx)
        index_text = "\n".join(
            f"- {topic['topic_id']} | {topic.get('title')} | "
            f"{_topic_destination(topic) or '-'} | "
            f"{topic.get('start_date') or '-'}~{topic.get('end_date') or '-'} | {topic.get('status')}"
            for topic in topics
        ) or "（无历史话题）"
        system = (
            "你是对话话题解析器。只输出一个 JSON 对象，字段为 "
            "kind(continue|switch_topic|new_topic|chitchat)、topic_id、rewritten、"
            "related([{topic_id,why}])、needs_history、confidence(0..1)。"
            "改写必须自洽，但不得引入原文、最近两轮、当前或相关话题状态中没有的城市、日期、数字。"
            "从X、由X、X出发表示出发地；只有去/到/往/飞往/前往/换成/改去/改成等标记后的城市才是目的地。"
            "不要把出发地当作新目的地，也不要在没有目的地标记时改写出一个新目的地。"
            "明确属于另一个已有话题时 kind=switch_topic；出现新旅程时 new_topic；闲聊 chitchat。"
        )
        payload = {
            "message": message,
            "last_two_raw_turns": [
                {"role": row.get("role"), "content": row.get("content")}
                for row in _raw_tail(history)
            ],
            "topic_index": index_text,
            "current_travel_state": _state_summary(current),
            "pending_question": pending,
        }
        try:
            response = await asyncio.wait_for(
                self.llm.chat_messages(
                    [{"role": "system", "content": system},
                     {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                    stream=False,
                    disable_thinking=True,
                    response_format={"type": "json_object"},
                ),
                self.config.timeout_s,
            )
            raw = extract_json(response.content or "")
            output = ResolverModelOutput.model_validate(raw)
            if len(ctx.topics) > self.config.max_topics:
                try:
                    await self.history_index.topic_candidates(
                        user_id, output.rewritten or message,
                        limit=self.config.max_topics,
                    )
                except Exception:  # noqa: BLE001 - post-rewrite recall is best effort
                    pass
            related: list[RelatedTopic] = []
            known = {str(topic["topic_id"]) for topic in ctx.topics}
            for item in output.related:
                related_item = RelatedTopic(topic_id=item, why="") if isinstance(item, str) else item
                if related_item.topic_id in known:
                    related.append(related_item)
            if output.confidence < self.config.confidence_threshold:
                raise ValueError("low confidence")
            topic_id = output.topic_id
            if topic_id is None and current is not None and output.kind in ("continue", "switch_topic"):
                topic_id = current["topic_id"]
            kind = output.kind
            if (
                kind == "switch_topic"
                and current is not None
                and topic_id == current["topic_id"]
            ):
                kind = "continue"
            return TurnIntent(
                kind=kind, topic_id=topic_id,
                rewritten=output.rewritten or message,
                related=related, needs_history=output.needs_history,
                confidence=output.confidence, source="model",
                trace={"model_used": True},
            )
        except Exception as exc:  # noqa: BLE001 - fallback is the contract
            logger.warning("[resolver] model fallback: %s", type(exc).__name__)
            return TurnIntent(
                kind="continue", topic_id=current["topic_id"] if current else None,
                rewritten=message, source="fallback", confidence=0.0,
                trace={"model_used": self.llm is not None, "fallback_reason": type(exc).__name__},
            )

    async def _resolve_topic(
        self,
        user_id: str,
        conversation_id: str,
        turn_index: int,
        message: str,
        intent: TurnIntent,
        current: dict[str, Any] | None,
        topics: list[dict[str, Any]],
        reference: date,
    ) -> dict[str, Any] | None:
        if intent.kind == "chitchat":
            return await self.store.create_topic(
                user_id, conversation_id, turn_index=turn_index,
                title="闲聊", reuse_chitchat=True,
            )
        if intent.kind == "switch_topic" and intent.topic_id:
            selected = next((topic for topic in topics if topic["topic_id"] == intent.topic_id), None)
            if selected is not None:
                return await self.store.switch_topic(
                    user_id, conversation_id, selected["topic_id"],
                )
        if intent.kind == "continue" and current is not None:
            params = _heuristic_params(message, reference)
            current_destination = _topic_destination(current)
            proposed_destination = params.get("dest")
            if (
                current_destination and proposed_destination
                and proposed_destination != current_destination
            ):
                # Destination changes are allowed only via explicit replacement
                # or the preceding ambiguity rule, never a silent heuristic write.
                params.pop("dest", None)
                intent.trace["destination_ignored"] = proposed_destination
            if params:
                applied, rejected, _ = await self.store.apply_topic_state(
                    user_id, conversation_id, current["topic_id"],
                    params=params, turn_index=turn_index,
                    source=f"resolver turn {turn_index}",
                )
                intent.slot_answers.update(
                    {key: params[key] for key in applied if key in params}
                )
                intent.trace["state_rejected"] = rejected
            return current

        params = _heuristic_params(message, reference)
        destination = params.get("dest") or find_destination(message)
        title = (
            "签证问题" if "签证" in message else
            f"{destination}旅行" if destination else
            message.strip().splitlines()[0][:30] or "新话题"
        )
        topic = await self.store.create_topic(
            user_id, conversation_id, turn_index=turn_index,
            title=title, destination=destination,
            start_date=params.get("start_date"),
        )
        params.pop("dest", None)
        params.pop("start_date", None)
        if params:
            await self.store.apply_topic_state(
                user_id, conversation_id, topic["topic_id"],
                params=params, turn_index=turn_index,
                source=f"resolver turn {turn_index}",
                explicit_fields=set(params),
            )
        return topic
