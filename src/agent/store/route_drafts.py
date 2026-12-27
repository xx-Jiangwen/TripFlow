"""MySQL conversation-store route drafts operations."""

from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from typing import Any

from src.agent.travel_state import AgentTravelState
from src.memory.store import MemoryStore

from .base import ConversationNotFound, _dumps, _json_value

logger = logging.getLogger("tripflow")


class RouteDraftQueries:
    """Route Drafts persistence methods."""

    async def get_route_draft(
        self, user_id: str, conversation_id: str,
    ) -> dict[str, Any] | None:
        """Return the owner's unfinished route comparison draft."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT route_draft FROM conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            row = await cur.fetchone()
        if not row:
            raise ConversationNotFound("会话不存在")
        draft = _json_value(row.get("route_draft"))
        return draft if isinstance(draft, dict) else None

    async def set_route_draft(
        self,
        user_id: str,
        conversation_id: str,
        draft: dict[str, Any],
        *,
        turn_index: int | None = None,
    ) -> None:
        """Persist a route draft under its conversation owner."""
        async with self._tx() as cur:
            if turn_index is not None:
                await self._fence(cur, user_id, conversation_id, turn_index)
            else:
                await cur.execute(
                    "SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE",
                    (conversation_id, user_id),
                )
                if not await cur.fetchone():
                    raise ConversationNotFound("会话不存在")
            await cur.execute(
                "UPDATE conversations SET route_draft=%s "
                "WHERE id=%s AND user_id=%s",
                (_dumps(draft), conversation_id, user_id),
            )

    async def clear_route_draft(
        self,
        user_id: str,
        conversation_id: str,
        *,
        turn_index: int | None = None,
    ) -> None:
        """Clear a route draft without affecting other conversation state."""
        async with self._tx() as cur:
            if turn_index is not None:
                await self._fence(cur, user_id, conversation_id, turn_index)
            else:
                await cur.execute(
                    "SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE",
                    (conversation_id, user_id),
                )
                if not await cur.fetchone():
                    raise ConversationNotFound("会话不存在")
            await cur.execute(
                "UPDATE conversations SET route_draft=NULL "
                "WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )

    async def apply_semantic_state(
        self,
        user_id: str,
        conversation_id: str,
        topic_id: str | None,
        *,
        expected_version: int,
        travel_state: dict[str, Any],
        route_draft: dict[str, Any] | None,
        pending_need_input: dict[str, Any] | None,
        title: str | None = None,
        turn_index: int | None = None,
    ) -> tuple[bool, int]:
        """Atomically persist reduced topic state under an optimistic version lock.

        Existing JSON columns remain the only storage. The compare-and-swap also
        covers the route draft and pending prompt, preventing a stale proposal
        from mixing values from two concurrent turns.
        """
        async with self._tx() as cur:
            if turn_index is not None:
                await self._fence(cur, user_id, conversation_id, turn_index)
            else:
                await cur.execute(
                    "SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE",
                    (conversation_id, user_id),
                )
                if not await cur.fetchone():
                    raise ConversationNotFound("会话不存在")
            if topic_id is None:
                await cur.execute(
                    "UPDATE conversations SET route_draft=%s, pending_need_input=%s "
                    "WHERE id=%s AND user_id=%s",
                    (_dumps(route_draft), _dumps(pending_need_input),
                     conversation_id, user_id),
                )
                return True, int(expected_version)
            await cur.execute(
                "SELECT ct.topic_id, ct.user_id, ct.trip_id, ct.title, "
                "t.travel_state, t.state_version "
                "FROM conversation_topics ct "
                "LEFT JOIN trips t ON t.trip_id=ct.trip_id "
                "WHERE ct.topic_id=%s AND ct.conversation_id=%s "
                "AND ct.user_id=%s FOR UPDATE",
                (topic_id, conversation_id, user_id),
            )
            topic = await cur.fetchone()
            if not topic:
                raise ConversationNotFound("话题不存在或不属于当前用户")
            current_version = int(topic.get("state_version") or 0)
            if current_version != int(expected_version):
                return False, current_version
            state = AgentTravelState.model_validate(travel_state)
            trip_id = topic.get("trip_id")
            if not trip_id:
                trip_id = str(uuid.uuid4())
                await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
                await cur.execute(
                    "INSERT INTO trips (trip_id, user_id, title, destinations, "
                    "start_date, end_date, status, origin, version, travel_state, "
                    "state_version) VALUES (%s,%s,%s,%s,%s,%s,'draft','topic',1,%s,%s)",
                    (trip_id, user_id, str(topic.get("title") or "旅行计划")[:160],
                     _dumps([]), None, None, _dumps(state.model_dump(mode="json")),
                     current_version),
                )
                await cur.execute(
                    "UPDATE conversation_topics SET trip_id=%s WHERE topic_id=%s",
                    (trip_id, topic_id),
                )
            destinations = state.get("destinations")
            if not isinstance(destinations, list):
                dest = state.get("dest")
                destinations = [dest] if isinstance(dest, str) and dest else []
            start_raw = state.get("start_date")
            end_raw = state.get("end_date")
            start_date = end_date = None
            try:
                start_date = date.fromisoformat(str(start_raw)) if start_raw else None
                if end_raw:
                    end_date = date.fromisoformat(str(end_raw))
                elif start_date and type(state.get("days")) is int:
                    end_date = start_date + timedelta(days=max(0, state.get("days") - 1))
            except ValueError:
                pass
            next_version = current_version + 1
            await cur.execute(
                "UPDATE trips SET travel_state=%s, destinations=%s, start_date=%s, "
                "end_date=%s, state_version=%s, version=version+1 "
                "WHERE trip_id=%s AND user_id=%s",
                (_dumps(state.model_dump(mode="json")), _dumps(destinations),
                 start_date, end_date, next_version, trip_id, user_id),
            )
            if title:
                await cur.execute(
                    "UPDATE conversation_topics SET title=%s WHERE topic_id=%s",
                    (title[:200], topic_id),
                )
            await cur.execute(
                "UPDATE conversations SET current_topic_id=%s, current_trip_id=%s, "
                "route_draft=%s, pending_need_input=%s "
                "WHERE id=%s AND user_id=%s",
                (topic_id, trip_id, _dumps(route_draft), _dumps(pending_need_input),
                 conversation_id, user_id),
            )
            await MemoryStore.enqueue(
                cur, "conv_topics", topic_id, "upsert",
                {"reason": "semantic_state_reduced"},
            )
        return True, next_version
