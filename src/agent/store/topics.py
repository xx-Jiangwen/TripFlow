"""MySQL conversation-store topics operations."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date, timedelta
from typing import Any

from src.expiry import refresh_trip_item_expiries
from src.memory.store import MemoryStore
from src.state.travel_state import FieldStatus, FieldValue
from src.errors import NotFound
from src.state.updates import apply_updates, should_accept
from src.agent.travel_state import (
    AgentTravelState,
    ensure_day_fields,
    normalize_day_params,
)

from ..provenance import artifact_is_stale
from .base import (
    ConversationNotFound,
    ResolverContext,
    _dumps,
    _json_value,
    _topic_row,
)

logger = logging.getLogger("tripflow")


class TopicQueries:
    """Topics persistence methods."""

    async def current_context(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT c.current_trip_id, c.current_topic_id, "
                "t.travel_state, t.state_version, t.title, t.destinations, t.start_date, t.end_date "
                "FROM conversations c LEFT JOIN trips t ON t.trip_id=c.current_trip_id "
                "WHERE c.id=%s AND c.user_id=%s",
                (conversation_id, user_id),
            )
            row = await cur.fetchone()
            await cur.execute(
                "SELECT data, provenance FROM artifacts WHERE conversation_id=%s AND user_id=%s "
                "AND renderer='itinerary' ORDER BY turn_index DESC, created_at DESC LIMIT 1",
                (conversation_id, user_id),
            )
            itinerary_row = await cur.fetchone()
        if not row:
            raise ConversationNotFound("会话不存在")
        raw_state = row.get("travel_state")
        if isinstance(raw_state, (str, bytes, bytearray)):
            try:
                raw_state = json.loads(raw_state)
            except (ValueError, TypeError):
                raw_state = None
        previous_itinerary = None
        provenance = _json_value(itinerary_row.get("provenance")) if itinerary_row else None
        current_trip = row.get("current_trip_id")
        if itinerary_row and not artifact_is_stale(
            "itinerary", provenance, current_trip, raw_state,
        ):
            raw_itinerary = itinerary_row["data"]
            if isinstance(raw_itinerary, (str, bytes, bytearray)):
                try:
                    raw_itinerary = json.loads(raw_itinerary)
                except (ValueError, TypeError):
                    raw_itinerary = None
            if isinstance(raw_itinerary, dict):
                previous_itinerary = raw_itinerary.get("itinerary") or raw_itinerary
        return {
            "current_trip_id": current_trip,
            "current_topic_id": row.get("current_topic_id"),
            "travel_state": raw_state,
            "state_version": int(row.get("state_version") or 0),
            "trip_title": row.get("title"),
            "trip_destinations": _json_value(row.get("destinations")),
            "trip_start_date": row.get("start_date"),
            "trip_end_date": row.get("end_date"),
            "previous_itinerary": previous_itinerary,
        }

    async def resolver_context(self, user_id: str, conversation_id: str) -> ResolverContext:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT current_topic_id, created_at FROM conversations "
                "WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            conversation = await cur.fetchone()
            if not conversation:
                raise ConversationNotFound("会话不存在")
            await cur.execute(
                "SELECT ct.topic_id, ct.conversation_id, ct.user_id, ct.title, ct.trip_id, "
                "ct.status, ct.block, ct.summary_version, ct.last_turn_index, "
                "t.travel_state, t.destinations, t.start_date, t.end_date, t.status AS trip_status "
                "FROM conversation_topics ct LEFT JOIN trips t ON t.trip_id=ct.trip_id "
                "WHERE ct.conversation_id=%s AND ct.user_id=%s "
                "ORDER BY ct.last_turn_index DESC, ct.updated_at DESC",
                (conversation_id, user_id),
            )
            topics = [_topic_row(row) for row in await cur.fetchall()]
        current_id = conversation.get("current_topic_id")
        current = next((topic for topic in topics if topic["topic_id"] == current_id), None)
        created = conversation.get("created_at")
        conversation_date = created.date() if getattr(created, "date", None) else date.today()
        return ResolverContext(current_topic=current, topics=topics,
                               conversation_date=conversation_date)

    async def artifact_cards(self, user_id: str, conversation_id: str,
                             *, limit: int = 20) -> list[dict[str, Any]]:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, renderer, title, turn_index, provenance FROM artifacts "
                "WHERE conversation_id=%s AND user_id=%s "
                "ORDER BY turn_index DESC, created_at DESC LIMIT %s",
                (conversation_id, user_id, limit),
            )
            rows = list(await cur.fetchall())
            await cur.execute(
                "SELECT c.current_trip_id, t.travel_state "
                "FROM conversations c LEFT JOIN trips t ON t.trip_id=c.current_trip_id "
                "WHERE c.id=%s AND c.user_id=%s",
                (conversation_id, user_id),
            )
            context = await cur.fetchone()
        state = _json_value((context or {}).get("travel_state"))
        trip_id = (context or {}).get("current_trip_id")
        cards = []
        for row in rows:
            provenance = _json_value(row.get("provenance")) or {}
            cards.append({
                **row,
                "provenance": provenance,
                "stale": artifact_is_stale(row["renderer"], provenance, trip_id, state),
            })
        return cards

    async def create_topic(self, user_id: str, conversation_id: str, *,
                           turn_index: int, title: str, destination: str | None = None,
                           start_date: str | None = None,
                           reuse_chitchat: bool = False) -> dict[str, Any]:
        """Create a topic and, for a destination, its draft trip atomically."""
        topic_id = str(uuid.uuid4())
        trip_id: str | None = None
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            if reuse_chitchat:
                await cur.execute(
                    "SELECT topic_id, trip_id FROM conversation_topics "
                    "WHERE conversation_id=%s AND user_id=%s AND title='闲聊' "
                    "ORDER BY last_turn_index DESC LIMIT 1",
                    (conversation_id, user_id),
                )
                existing = await cur.fetchone()
                if existing:
                    topic_id = existing["topic_id"]
                    trip_id = existing.get("trip_id")
                    await cur.execute(
                        "UPDATE conversations SET current_topic_id=%s, current_trip_id=%s "
                        "WHERE id=%s AND user_id=%s",
                        (topic_id, trip_id, conversation_id, user_id),
                    )
                    return {
                        "topic_id": topic_id, "conversation_id": conversation_id,
                        "user_id": user_id, "title": "闲聊", "trip_id": trip_id,
                        "status": "active", "block": None, "summary_version": 0,
                        "last_turn_index": turn_index,
                    }
            await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
            if destination:
                trip_id = str(uuid.uuid4())
                state = AgentTravelState()
                apply_updates(
                    state, {"dest": destination, **({"start_date": start_date} if start_date else {})},
                    status=FieldStatus.USER_PROVIDED,
                    source=f"resolver turn {turn_index}",
                    turn=turn_index,
                )
                await cur.execute(
                    "INSERT INTO trips (trip_id, user_id, title, destinations, start_date, end_date, "
                    "status, origin, version, travel_state, state_version) "
                    "VALUES (%s,%s,%s,%s,%s,%s,'draft','topic',1,%s,1)",
                    (trip_id, user_id, title[:160], _dumps([destination]), start_date,
                     None, _dumps(state.model_dump(mode="json"))),
                )
            await cur.execute(
                "INSERT INTO conversation_topics "
                "(topic_id, conversation_id, user_id, title, trip_id, status, block, "
                "summary_version, last_turn_index) VALUES (%s,%s,%s,%s,%s,'active',%s,0,%s)",
                (topic_id, conversation_id, user_id, title[:200], trip_id,
                 _dumps({
                     "topic_id": topic_id, "title": title[:200], "trip_id": trip_id,
                     "turn_ranges": [], "decisions": [], "rejected": [],
                     "open_questions": [], "artifacts": [], "summary_version": 0,
                 }), turn_index),
            )
            await MemoryStore.enqueue(
                cur, "conv_topics", topic_id, "upsert",
                {"reason": "create_topic"},
            )
            await cur.execute(
                "UPDATE conversations SET current_topic_id=%s, current_trip_id=%s "
                "WHERE id=%s AND user_id=%s",
                (topic_id, trip_id, conversation_id, user_id),
            )
        return {
            "topic_id": topic_id, "conversation_id": conversation_id,
            "user_id": user_id, "title": title[:200], "trip_id": trip_id,
            "status": "active", "block": None, "summary_version": 0,
            "last_turn_index": turn_index,
        }

    async def switch_topic(self, user_id: str, conversation_id: str,
                           topic_id: str, *, turn_index: int | None = None) -> dict[str, Any]:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "SELECT ct.topic_id, ct.conversation_id, ct.user_id, ct.title, ct.trip_id, "
                "ct.status, ct.block, ct.summary_version, ct.last_turn_index, "
                "t.travel_state, t.destinations, t.start_date, t.end_date, t.status AS trip_status "
                "FROM conversation_topics ct LEFT JOIN trips t ON t.trip_id=ct.trip_id "
                "WHERE ct.topic_id=%s AND ct.conversation_id=%s AND ct.user_id=%s",
                (topic_id, conversation_id, user_id),
            )
            row = await cur.fetchone()
            if not row:
                raise NotFound("话题不存在")
            await cur.execute(
                "UPDATE conversations SET current_topic_id=%s, current_trip_id=%s "
                "WHERE id=%s AND user_id=%s",
                (topic_id, row.get("trip_id"), conversation_id, user_id),
            )
        return _topic_row(row)

    async def apply_topic_state(self, user_id: str, conversation_id: str, topic_id: str, *,
                                params: dict[str, Any], turn_index: int,
                                source: str,
                                explicit_fields: set[str] | None = None
                                ) -> tuple[dict[str, str], dict[str, str], dict[str, Any]]:
        """Apply USER_PROVIDED facts to the topic's trip under lock protection."""
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "SELECT ct.topic_id, ct.trip_id, ct.title, t.travel_state, t.state_version "
                "FROM conversation_topics ct LEFT JOIN trips t ON t.trip_id=ct.trip_id "
                "WHERE ct.topic_id=%s AND ct.conversation_id=%s AND ct.user_id=%s FOR UPDATE",
                (topic_id, conversation_id, user_id),
            )
            topic = await cur.fetchone()
            if not topic:
                raise NotFound("话题不存在")
            trip_id = topic.get("trip_id")
            if not trip_id:
                # A fact cannot live outside a trip. A destination/date answer
                # legitimately upgrades a non-travel topic into one.
                trip_id = str(uuid.uuid4())
                await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
                await cur.execute(
                    "INSERT INTO trips (trip_id, user_id, title, destinations, status, origin, version, "
                    "travel_state, state_version) VALUES (%s,%s,%s,%s,'draft','topic',1,%s,0)",
                    (trip_id, user_id, str(topic.get("title") or "旅行计划")[:160],
                     _dumps([]), _dumps(None)),
                )
                await cur.execute(
                    "UPDATE conversation_topics SET trip_id=%s WHERE topic_id=%s",
                    (trip_id, topic_id),
                )
                topic["travel_state"] = None
                topic["state_version"] = 0
            raw = topic.get("travel_state")
            if isinstance(raw, (str, bytes, bytearray)):
                state = AgentTravelState.model_validate_json(raw) if raw else AgentTravelState()
            elif isinstance(raw, dict):
                state = AgentTravelState.model_validate(raw)
            else:
                state = AgentTravelState()
            ensure_day_fields(state)
            params = dict(params)
            raw_start = params.get("start_date")
            raw_end = params.get("end_date")
            if isinstance(raw_start, str) and isinstance(raw_end, str):
                try:
                    range_days = (
                        date.fromisoformat(raw_end) - date.fromisoformat(raw_start)
                    ).days + 1
                except ValueError:
                    range_days = None
                if range_days and range_days > 0:
                    params.setdefault("days", range_days)
            params, invalid_days = normalize_day_params(params)
            outcome = apply_updates(
                state, params, status=FieldStatus.USER_PROVIDED,
                source=source, turn=turn_index,
                explicit_fields=(
                    set(params) if explicit_fields is None else explicit_fields
                ),
            )
            route_fields = (
                "end_date", "destinations", "order", "days_per_city",
                "travelers", "room_type", "party_confirmed",
            )
            for name in route_fields:
                if name not in params:
                    continue
                value = params[name]
                current = getattr(state, name)
                accepted, reason = should_accept(
                    current,
                    value,
                    FieldStatus.USER_PROVIDED,
                    explicit=name in (explicit_fields or set()),
                )
                if not accepted:
                    outcome.rejected[name] = reason
                    continue
                setattr(state, name, FieldValue(
                    value=value,
                    status=FieldStatus.USER_PROVIDED,
                    source=source,
                    updated_turn=turn_index,
                ))
                outcome.applied[name] = str(value)
            if invalid_days:
                outcome.rejected["days"] = "无效天数"
            if "days" in outcome.applied:
                pair = (
                    int(params["days_min"]), int(params["days_max"]),
                )
                source_field = state.days
                state.days_min = source_field.model_copy(update={"value": pair[0]})
                state.days_max = source_field.model_copy(update={"value": pair[1]})
                state.days = source_field.model_copy(update={"value": pair[1]})
            synced_destinations = state.get("destinations")
            destinations = (
                list(synced_destinations)
                if isinstance(synced_destinations, list) and synced_destinations
                else ([state.dest.value] if state.get("dest") else [])
            )
            start_date = state.get("start_date")
            end_date = None
            if start_date:
                try:
                    start = date.fromisoformat(str(start_date))
                    days_max = state.get("days_max") or state.get("days", 1)
                    end_date = (start + timedelta(days=max(0, int(days_max) - 1))).isoformat()
                except (ValueError, TypeError):
                    end_date = None
            await cur.execute(
                "UPDATE trips SET travel_state=%s, destinations=%s, start_date=%s, end_date=%s, "
                "state_version=state_version+1, version=version+1 "
                "WHERE trip_id=%s AND user_id=%s",
                (_dumps(state.model_dump(mode="json")), _dumps(destinations),
                 start_date, end_date, trip_id, user_id),
            )
            await cur.execute(
                "UPDATE conversation_topics SET last_turn_index=%s WHERE topic_id=%s",
                (turn_index, topic_id),
            )
            await MemoryStore.enqueue(
                cur, "conv_topics", topic_id, "upsert",
                {"reason": "apply_topic_state"},
            )
            await refresh_trip_item_expiries(cur, user_id, trip_id)
            await cur.execute(
                "UPDATE conversations SET current_topic_id=%s, current_trip_id=%s "
                "WHERE id=%s AND user_id=%s",
                (topic_id, trip_id, conversation_id, user_id),
            )
        return outcome.applied, outcome.rejected, state.model_dump(mode="json")

    async def record_turn_intent(self, user_id: str, conversation_id: str, turn_index: int, *,
                                 topic_id: str | None, trip_id: str | None,
                                 intent: dict[str, Any]) -> None:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "UPDATE conversation_messages SET topic_id=%s, trip_id=%s, intent=%s "
                "WHERE conversation_id=%s AND user_id=%s AND turn_index=%s AND seq=0",
                (topic_id, trip_id, _dumps(intent), conversation_id, user_id, turn_index),
            )
            if cur.rowcount != 1:
                raise ConversationNotFound("会话轮次不存在")
            if topic_id:
                await cur.execute(
                    "UPDATE conversation_topics SET last_turn_index=%s "
                    "WHERE topic_id=%s AND conversation_id=%s AND user_id=%s",
                    (turn_index, topic_id, conversation_id, user_id),
                )
                if cur.rowcount == 1:
                    await MemoryStore.enqueue(
                        cur, "conv_topics", topic_id, "upsert",
                        {"reason": "record_turn_intent"},
                    )
            await cur.execute(
                "SELECT id FROM conversation_messages WHERE conversation_id=%s "
                "AND user_id=%s AND turn_index=%s AND seq=0",
                (conversation_id, user_id, turn_index),
            )
            message = await cur.fetchone()
            if message:
                await MemoryStore.enqueue(
                    cur, "conv_messages", str(message["id"]), "upsert",
                    {"reason": "record_turn_intent"},
                )

    async def save_topic_block(self, user_id: str, conversation_id: str, topic_id: str,
                               block: dict[str, Any], *, expected_version: int,
                               turn_index: int | None = None) -> bool:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "UPDATE conversation_topics SET block=%s, summary_version=%s "
                "WHERE topic_id=%s AND conversation_id=%s AND user_id=%s "
                "AND summary_version=%s",
                (_dumps(block), expected_version + 1, topic_id, conversation_id,
                 user_id, expected_version),
            )
            applied = cur.rowcount == 1
            if applied:
                await MemoryStore.enqueue(
                    cur, "conv_topics", topic_id, "upsert",
                    {"reason": "save_topic_block"},
                )
            return applied

    async def save_topic_index(self, user_id: str, conversation_id: str, topic_id: str,
                               block: dict[str, Any], *,
                               turn_index: int | None = None) -> bool:
        """Persist a failed segment as a degraded index; version stays unchanged."""
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "UPDATE conversation_topics SET block=%s "
                "WHERE topic_id=%s AND conversation_id=%s AND user_id=%s",
                (_dumps(block), topic_id, conversation_id, user_id),
            )
            applied = cur.rowcount == 1
            if applied:
                await MemoryStore.enqueue(
                    cur, "conv_topics", topic_id, "upsert",
                    {"reason": "save_topic_index"},
                )
            return applied
