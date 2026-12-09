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
from src.destinations import SUPPORTED_CITIES, resolve_dest
from src.state.travel_state import TravelState

from .intent import Ambiguity, RelatedTopic, ResolverModelOutput, TurnIntent
from .store import ResolverContext

logger = logging.getLogger("tripflow")

SHANGHAI = ZoneInfo("Asia/Shanghai")
_ANAPHORA = re.compile(r"(那|这个|那个|第二个|也|呢|换|刚才|上面|它|其)")
_CITIES = tuple(sorted(SUPPORTED_CITIES, key=len, reverse=True))
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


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

    if "后天" in raw:
        return reference + timedelta(days=2)
    if "明天" in raw:
        return reference + timedelta(days=1)
    if "今天" in raw:
        return reference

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


def find_destination(text: str) -> str | None:
    named = [city for city in _CITIES if city in text]
    if not named:
        return resolve_dest(text) if text else None
    directional = [
        city for city in named
        if any(marker in text for marker in (f"去{city}", f"到{city}", f"往{city}", f"飞{city}"))
    ]
    return directional[-1] if directional else named[-1]


def _heuristic_params(text: str, reference: date) -> dict[str, Any]:
    params: dict[str, Any] = {}
    destination = find_destination(text)
    if destination:
        params["dest"] = destination
    parsed_date = parse_date_value(text, reference)
    if parsed_date:
        params["start_date"] = parsed_date.isoformat()
    days = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*(?:天|日游)", text)
    if days:
        value = _number(days.group(1))
        if value and 1 <= value <= 30:
            params["days"] = value
    people = _people_value(text)
    if people:
        params["members"] = people
    budget = re.search(r"(?:预算|大概|约)\s*(\d{3,6})\s*(?:元|块)?", text)
    if budget:
        params["budget_cny"] = int(budget.group(1))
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
        parsed = find_destination(text)
        return {"dest": parsed} if parsed else {}
    if slot in ("days", "天数"):
        match = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*(?:天|日游)", text)
        value = _number(match.group(1)) if match else None
        return {"days": value} if value and 1 <= value <= 30 else {}
    return _heuristic_params(text, reference)


def _state_summary(topic: dict[str, Any] | None) -> str:
    if not topic:
        return "无当前话题状态"
    raw = topic.get("travel_state")
    try:
        state = TravelState.model_validate(raw) if isinstance(raw, dict) else (
            TravelState.model_validate_json(raw) if isinstance(raw, str) and raw else TravelState()
        )
    except ValueError:
        state = TravelState()
    values = []
    for name in ("dest", "start_date", "days", "members", "budget_cny", "interests"):
        value = state.get(name)
        if value is not None:
            values.append(f"{name}={json.dumps(value, ensure_ascii=False)}")
    return "；".join(values) or "尚无已确认事实"


def _topic_destination(topic: dict[str, Any] | None) -> str | None:
    if not topic:
        return None
    raw = topic.get("travel_state")
    try:
        state = TravelState.model_validate(raw) if isinstance(raw, dict) else (
            TravelState.model_validate_json(raw) if isinstance(raw, str) and raw else TravelState()
        )
    except ValueError:
        return None
    return state.get("dest")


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
                      history: list[dict[str, Any]]) -> TurnResolution:
        started = time.monotonic()
        ctx = await self.store.resolver_context(user_id, conversation_id)
        pending = await self.store.get_pending_need_input(user_id, conversation_id)
        current = ctx.current_topic
        switched = False

        pending_answer = self._pending_answer(pending, message, ctx.conversation_date)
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
                destination = find_destination(message)
                current_destination = _topic_destination(current)
                is_new_destination = bool(
                    destination and current and destination != current_destination
                    and (current.get("trip_id") or current_destination)
                )
                if is_new_destination:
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
                    topic = await self._resolve_topic(
                        user_id, conversation_id, turn_index, message, intent,
                        current, ctx.topics, ctx.conversation_date,
                    )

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
        destination = find_destination(message)
        for topic in ctx.topics:
            title = str(topic.get("title") or "")
            topic_dest = _topic_destination(topic)
            if (title and title in message) or (destination and destination == topic_dest):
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
            return TurnIntent(
                kind=output.kind, topic_id=topic_id,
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
