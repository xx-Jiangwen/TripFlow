"""Deterministic-first Turn Resolver (design §8.3)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from src.agents.json_utils import extract_json
from src.destinations import SUPPORTED_CITIES, province_prefix_conflict, resolve_dest
from src.state.travel_state import TravelState

from .guide_intent import guide_queries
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
_CITIES = tuple(sorted(SUPPORTED_CITIES, key=len, reverse=True))
_CITY_RE = "|".join(re.escape(city) for city in _CITIES)
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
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


@dataclass(frozen=True)
class RouteParse:
    origin: str | None
    destinations: tuple[str, ...]
    mentioned: tuple[str, ...]
    destination_marker: str | None = None
    explicit_replacement: bool = False
    invalid_mentions: tuple[str, ...] = ()

    @property
    def destination(self) -> str | None:
        return self.destinations[-1] if self.destinations else None


def _number(text: str) -> int | None:
    text = text.strip()
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if text.startswith("十"):
        tail = _CN_DIGITS.get(text[1:], 0)
        return 10 + tail
    if len(text) == 2 and text[0] in _CN_DIGITS and text[1] == "十":
        return _CN_DIGITS[text[0]] * 10
    if len(text) == 3 and text[1] == "十":
        return _CN_DIGITS.get(text[0], 0) * 10 + _CN_DIGITS.get(text[2], 0)
    return None


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def parse_date_value(text: str, reference: date) -> date | None:
    """Parse the small, deterministic date vocabulary used by slot answers."""
    raw = (text or "").strip()
    iso = re.search(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", raw)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None

    cn_explicit = re.search(
        r"(?<!\d)(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?(?!\d)",
        raw,
    )
    if cn_explicit:
        try:
            return date(
                int(cn_explicit.group(1)),
                int(cn_explicit.group(2)),
                int(cn_explicit.group(3)),
            )
        except ValueError:
            return None

    relative = re.search(r"(下下|下|这|本)?周([一二三四五六日天])", raw)
    if relative:
        prefix, weekday_text = relative.groups()
        monday = reference - timedelta(days=reference.weekday())
        if prefix in ("下", "下下"):
            weeks = 1 if prefix == "下" else 2
            target = monday + timedelta(weeks=weeks, days=_WEEKDAYS[weekday_text])
        else:
            target = monday + timedelta(days=_WEEKDAYS[weekday_text])
            if target < reference:
                target += timedelta(weeks=1)
        return target

    if "大后天" in raw:
        return reference + timedelta(days=3)
    if "后天" in raw:
        return reference + timedelta(days=2)
    if "明天" in raw:
        return reference + timedelta(days=1)
    if "今天" in raw:
        return reference

    # Narrow start-date range: only 「X号或Y号」/「X号到Y号」 takes the later
    # date. Two unrelated dates (「20号去，21号回」) keep the legacy first-date
    # behaviour below.
    date_range = re.search(
        r"(?:(?P<m1>\d{1,2})\s*月)?\s*(?P<d1>\d{1,2})\s*(?:日|号)\s*"
        r"(?P<sep>或|到)\s*(?:(?P<m2>\d{1,2})\s*月)?\s*"
        r"(?P<d2>\d{1,2})\s*(?:日|号)",
        raw,
    )
    if date_range:
        candidates: list[date] = []
        for month_text, day_text in (
            (date_range.group("m1"), date_range.group("d1")),
            (date_range.group("m2"), date_range.group("d2")),
        ):
            day = int(day_text)
            if month_text:
                month = int(month_text)
                try:
                    candidate = date(reference.year, month, day)
                except ValueError:
                    continue
                if candidate < reference:
                    try:
                        candidate = date(reference.year + 1, month, day)
                    except ValueError:
                        continue
            else:
                try:
                    candidate = date(reference.year, reference.month, day)
                except ValueError:
                    continue
                if candidate < reference:
                    year, month = _next_month(reference.year, reference.month)
                    try:
                        candidate = date(year, month, day)
                    except ValueError:
                        continue
            candidates.append(candidate)
        if candidates:
            first, second = candidates[0], candidates[-1]
            if date_range.group("sep") == "或":
                return max(first, second)
            # 「到」 can introduce a trip span (1月20号到1月25号).  Only an
            # adjacent pair is an alternative date; longer spans fall through
            # to the legacy first-date behaviour below.
            if abs((second - first).days) <= 1:
                return max(first, second)

    month_day = re.search(r"(?<!\d)(\d{1,2})\s*(?:月|[./-])\s*(\d{1,2})\s*(?:日|号)?", raw)
    if month_day:
        month, day = int(month_day.group(1)), int(month_day.group(2))
        try:
            candidate = date(reference.year, month, day)
        except ValueError:
            return None
        if candidate < reference:
            try:
                candidate = date(reference.year + 1, month, day)
            except ValueError:
                return None
        return candidate

    day_only = re.search(r"(?<!\d)(\d{1,2})\s*(?:日|号)", raw)
    if day_only:
        day = int(day_only.group(1))
        try:
            candidate = date(reference.year, reference.month, day)
        except ValueError:
            return None
        if candidate < reference:
            year, month = _next_month(reference.year, reference.month)
            try:
                candidate = date(year, month, day)
            except ValueError:
                return None
        return candidate
    return None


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


def _city_province_conflict(raw: str, city_start: int, city: str) -> str | None:
    """Return the conflicting province-prefixed city token, if any."""
    prov = province_prefix_conflict(raw, city_start, city)
    if prov is None:
        return None
    start = max(0, city_start - len(prov))
    end = city_start + len(city)
    if end < len(raw) and raw[end] == "市":
        end += 1
    return raw[start:end]


def parse_route(text: str) -> RouteParse:
    """Separate departure cities from marked destinations.

    A bare city is only a mention.  This is deliberate: 「从杭州出发」 and
    「我在杭州」 must never become a destination change on a Chengdu trip.
    """
    raw = (text or "").strip()
    if not raw:
        return RouteParse(origin=None, destinations=(), mentioned=())

    raw_mentions = sorted(
        ((match.start(), match.group(0)) for match in re.finditer(_CITY_RE, raw)),
        key=lambda item: item[0],
    )
    invalid_mentions: list[str] = []
    mentioned: list[tuple[int, str]] = []
    for start, city in raw_mentions:
        conflict = _city_province_conflict(raw, start, city)
        if conflict is not None:
            if conflict not in invalid_mentions:
                invalid_mentions.append(conflict)
            continue
        mentioned.append((start, city))
    mentioned_cities = tuple(dict.fromkeys(city for _, city in mentioned))
    origins: list[tuple[int, str]] = []
    destinations: list[tuple[int, str, str]] = []

    # X飞Y / X到Y / X去Y / 从X到Y.  The left city is an origin and the
    # right city is a destination unless a later marker says otherwise.
    for match in re.finditer(
        rf"(?P<origin>{_CITY_RE})\s*(?P<verb>飞往|飞|到|去|前往)\s*(?P<dest>{_CITY_RE})",
        raw,
    ):
        origin_city = match.group("origin")
        if _city_province_conflict(raw, match.start("origin"), origin_city) is None:
            origins.append((match.start("origin"), origin_city))
        dest_city = match.group("dest")
        if _city_province_conflict(raw, match.start("dest"), dest_city) is None:
            destinations.append((match.start("dest"), dest_city, match.group("verb")))

    for pattern in (
        rf"从\s*(?P<city>{_CITY_RE})",
        rf"(?P<city>{_CITY_RE})\s*(?:出发|走)",
        rf"由\s*(?P<city>{_CITY_RE})",
    ):
        for match in re.finditer(pattern, raw):
            city = match.group("city")
            if _city_province_conflict(raw, match.start("city"), city) is not None:
                continue
            origins.append((match.start("city"), city))

    destination_pattern = re.compile(
        rf"(?P<marker>飞往|前往|换成|改去|改成|(?<!不)去|到|往|飞)\s*"
        rf"(?P<city>{_CITY_RE})"
    )
    for match in destination_pattern.finditer(raw):
        city = match.group("city")
        if _city_province_conflict(raw, match.start("city"), city) is not None:
            continue
        destinations.append((
            match.start("city"), city, match.group("marker"),
        ))
    for match in re.finditer(
        rf"(?P<city>{_CITY_RE})\s*(?:玩玩?|旅行|游)", raw,
    ):
        city = match.group("city")
        if _city_province_conflict(raw, match.start("city"), city) is not None:
            continue
        destinations.append((match.start("city"), city, "activity"))

    origins_sorted = sorted(origins)
    destinations_sorted = sorted(destinations)
    origin = origins_sorted[-1][1] if origins_sorted else None
    destination_cities = tuple(dict.fromkeys(city for _, city, _ in destinations_sorted))

    # A city supported only by an origin marker is never a destination.
    if origin and destination_cities == (origin,) and not any(
        marker != "activity" for _, _, marker in destinations_sorted
    ):
        destination_cities = ()

    destination_marker = destinations_sorted[-1][2] if destinations_sorted else None
    explicit_replacement = bool(
        re.search(r"换成|改去|改成", raw)
        or re.search(rf"不去\s*(?:{_CITY_RE})\s*了", raw)
    )
    return RouteParse(
        origin=origin,
        destinations=destination_cities,
        mentioned=mentioned_cities,
        destination_marker=destination_marker,
        explicit_replacement=explicit_replacement,
        invalid_mentions=tuple(invalid_mentions),
    )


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
        "dest", "origin", "start_date", "days", "days_min", "days_max",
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

        if pending_answer:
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
        )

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
            from .route_plan import invalid_date_token_feedback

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

        destination = find_destination(message)
        params = _heuristic_params(message, reference)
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
