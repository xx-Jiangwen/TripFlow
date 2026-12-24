"""MySQL conversation-store conversations operations."""

from __future__ import annotations

import logging
from typing import Any

from src.memory.store import MemoryStore
from src.agent.travel_state import AgentTravelState

from .base import (
    ConversationNotFound,
    _TASK_SELECT,
    _dumps,
    _json_value,
    _task_row,
    task_payload,
)

logger = logging.getLogger("tripflow")


class ConversationQueries:
    """Conversations persistence methods."""

    async def list_conversations(self, user_id: str, query: str = "") -> list[dict[str, Any]]:
        """Return the sidebar projection, newest first.

        The title preference is the first persisted topic, falling back to the
        first user row and finally the conversation's creation title.
        """
        needle = f"%{query.strip()}%"
        async with self._tx() as cur:
            await cur.execute(
                "SELECT * FROM ("
                " SELECT c.id, COALESCE("
                "  (SELECT ct.title FROM conversation_topics ct "
                "   WHERE ct.conversation_id=c.id AND ct.user_id=c.user_id "
                "   ORDER BY ct.created_at, ct.topic_id LIMIT 1),"
                "  (SELECT LEFT(cm.content, 60) FROM conversation_messages cm "
                "   WHERE cm.conversation_id=c.id AND cm.user_id=c.user_id AND cm.role='user' "
                "   ORDER BY cm.turn_index, cm.seq LIMIT 1),"
                "  c.title, '新对话') AS title,"
                " c.updated_at,"
                " (SELECT COUNT(*) FROM conversation_topics ct "
                "  WHERE ct.conversation_id=c.id AND ct.user_id=c.user_id) AS topic_count,"
                " (COALESCE(JSON_LENGTH(c.pending_need_input), 0) > 0"
                "  OR COALESCE(JSON_LENGTH(c.pending_confirm), 0) > 0) AS has_pending"
                " FROM conversations c WHERE c.user_id=%s"
                ") listed WHERE title LIKE %s "
                "ORDER BY updated_at DESC, id DESC",
                (user_id, needle),
            )
            rows = list(await cur.fetchall())
        out = []
        for row in rows:
            updated = row.get("updated_at")
            if getattr(updated, "isoformat", None):
                updated = updated.isoformat()
            out.append({
                "id": row["id"],
                "title": row.get("title") or "新对话",
                "updated_at": updated,
                "topic_count": int(row.get("topic_count") or 0),
                "has_pending": bool(row.get("has_pending")),
            })
        return out

    async def get_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        """Load one owned conversation with messages, raw cards, and pauses."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, title, created_at, updated_at, pending_need_input, pending_confirm, "
                "current_trip_id "
                "FROM conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            conversation = await cur.fetchone()
            if not conversation:
                raise ConversationNotFound("会话不存在")
            await cur.execute(
                "SELECT id, role, content, tool_calls, summary, turn_index, seq, "
                "topic_id, trip_id, intent, created_at "
                "FROM conversation_messages WHERE conversation_id=%s AND user_id=%s "
                "ORDER BY turn_index, seq, id",
                (conversation_id, user_id),
            )
            messages = list(await cur.fetchall())
            await cur.execute(
                "SELECT id, turn_index, tool_call_id, renderer, title, data, provenance, created_at "
                "FROM artifacts WHERE conversation_id=%s AND user_id=%s "
                "ORDER BY turn_index, created_at, id",
                (conversation_id, user_id),
            )
            artifacts = list(await cur.fetchall())
            await cur.execute(
                "SELECT topic_id, title, trip_id, status, created_at "
                "FROM conversation_topics WHERE conversation_id=%s AND user_id=%s "
                "ORDER BY created_at, topic_id",
                (conversation_id, user_id),
            )
            topics = list(await cur.fetchall())
            await cur.execute(
                f"{_TASK_SELECT} WHERE conversation_id=%s AND user_id=%s "
                "AND status='SUSPENDED' AND suspend_deadline > CURRENT_TIMESTAMP(3) "
                "ORDER BY created_at DESC, task_id DESC LIMIT 1",
                (conversation_id, user_id),
            )
            paused_task = _task_row(await cur.fetchone())
            travel_state = None
            if conversation.get("current_trip_id"):
                await cur.execute(
                    "SELECT travel_state FROM trips "
                    "WHERE trip_id=%s AND user_id=%s AND archived_at IS NULL",
                    (conversation["current_trip_id"], user_id),
                )
                trip = await cur.fetchone()
                travel_state = trip.get("travel_state") if trip else None
        for row in messages:
            row["tool_calls"] = _json_value(row.get("tool_calls"))
            row["intent"] = _json_value(row.get("intent"))
            for key in ("created_at",):
                if getattr(row.get(key), "isoformat", None):
                    row[key] = row[key].isoformat()
        for row in artifacts:
            row["data"] = _json_value(row.get("data"))
            row["provenance"] = _json_value(row.get("provenance"))
            if getattr(row.get("created_at"), "isoformat", None):
                row["created_at"] = row["created_at"].isoformat()
        for key in ("pending_need_input", "pending_confirm"):
            conversation[key] = _json_value(conversation.get(key))
        state = _json_value(travel_state) or {}
        locks = [
            {
                "artifact_id": item["detail"]["artifact_id"],
                "item_index": item["detail"]["item_index"],
            }
            for item in state.get("locked_items", [])
            if isinstance(item, dict)
            and isinstance(item.get("detail"), dict)
            and item["detail"].get("artifact_id")
            and isinstance(item["detail"].get("item_index"), int)
        ]
        for row in topics:
            if getattr(row.get("created_at"), "isoformat", None):
                row["created_at"] = row["created_at"].isoformat()
        for key in ("created_at", "updated_at"):
            if getattr(conversation.get(key), "isoformat", None):
                conversation[key] = conversation[key].isoformat()
        return {
            **conversation,
            "messages": messages,
            "artifacts": artifacts,
            "topics": topics,
            "locks": locks,
            "paused_task": task_payload(paused_task),
        }

    async def rename_conversation(self, user_id: str, conversation_id: str, title: str) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id FROM conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            if not await cur.fetchone():
                raise ConversationNotFound("会话不存在")
            await cur.execute(
                "UPDATE conversations SET title=%s, updated_at=CURRENT_TIMESTAMP(3) "
                "WHERE id=%s AND user_id=%s",
                (title, conversation_id, user_id),
            )
        return {"id": conversation_id, "title": title}

    async def delete_conversation(self, user_id: str, conversation_id: str) -> None:
        async with self._tx() as cur:
            await cur.execute(
                "DELETE FROM conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            if cur.rowcount != 1:
                raise ConversationNotFound("会话不存在")

    async def rollback_turn(self, user_id: str, conversation_id: str,
                            turn_index: int) -> None:
        """Delete a turn and everything after it, restoring conversation state."""
        if turn_index < 1:
            raise ValueError("turn_index must be >= 1")
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id FROM conversations "
                "WHERE id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            if not await cur.fetchone():
                raise ConversationNotFound("会话不存在")

            await cur.execute(
                "SELECT id FROM conversation_messages "
                "WHERE conversation_id=%s AND user_id=%s AND turn_index >= %s "
                "ORDER BY turn_index, seq, id",
                (conversation_id, user_id, turn_index),
            )
            doomed_messages = [int(row["id"]) for row in await cur.fetchall()]
            await cur.execute(
                "SELECT id FROM artifacts WHERE conversation_id=%s AND user_id=%s "
                "AND turn_index >= %s",
                (conversation_id, user_id, turn_index),
            )
            doomed_artifacts = [str(row["id"]) for row in await cur.fetchall()]
            if doomed_artifacts:
                await cur.execute(
                    "DELETE FROM artifacts WHERE conversation_id=%s AND user_id=%s "
                    "AND turn_index >= %s",
                    (conversation_id, user_id, turn_index),
                )
            for message_id in doomed_messages:
                await MemoryStore.enqueue(
                    cur, "conv_messages", str(message_id), "delete",
                    {"reason": "rollback"},
                )
            if doomed_messages:
                await cur.execute(
                    "DELETE FROM conversation_messages WHERE conversation_id=%s "
                    "AND user_id=%s AND turn_index >= %s",
                    (conversation_id, user_id, turn_index),
                )

            await cur.execute(
                "SELECT topic_id, last_turn_index, trip_id FROM conversation_topics "
                "WHERE conversation_id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            topics = list(await cur.fetchall())
            await cur.execute(
                "SELECT topic_id, MAX(turn_index) AS max_turn FROM conversation_messages "
                "WHERE conversation_id=%s AND user_id=%s AND topic_id IS NOT NULL "
                "GROUP BY topic_id",
                (conversation_id, user_id),
            )
            remaining_topic_turns = {
                str(row["topic_id"]): int(row["max_turn"])
                for row in await cur.fetchall()
            }
            doomed_trip_ids: list[str] = []
            for topic in topics:
                topic_id = str(topic["topic_id"])
                max_turn = remaining_topic_turns.get(topic_id)
                if max_turn is None:
                    if int(topic.get("last_turn_index") or 0) >= turn_index:
                        await cur.execute(
                            "DELETE FROM conversation_topics "
                            "WHERE topic_id=%s AND conversation_id=%s AND user_id=%s",
                            (topic_id, conversation_id, user_id),
                        )
                        await MemoryStore.enqueue(
                            cur, "conv_topics", topic_id, "delete",
                            {"reason": "rollback"},
                        )
                        if topic.get("trip_id"):
                            doomed_trip_ids.append(str(topic["trip_id"]))
                    continue
                last_turn = int(topic.get("last_turn_index") or 0)
                if last_turn != max_turn:
                    await cur.execute(
                        "UPDATE conversation_topics SET last_turn_index=%s "
                        "WHERE topic_id=%s AND conversation_id=%s AND user_id=%s",
                        (max_turn, topic_id, conversation_id, user_id),
                    )
                    await MemoryStore.enqueue(
                        cur, "conv_topics", topic_id, "upsert",
                        {"reason": "rollback"},
                    )

            await cur.execute(
                "SELECT topic_id, trip_id FROM conversation_messages "
                "WHERE conversation_id=%s AND user_id=%s "
                "AND (topic_id IS NOT NULL OR trip_id IS NOT NULL) "
                "ORDER BY turn_index DESC, seq DESC, id DESC LIMIT 1",
                (conversation_id, user_id),
            )
            latest = await cur.fetchone()
            next_topic_id = latest.get("topic_id") if latest else None
            next_trip_id = latest.get("trip_id") if latest else None
            if next_topic_id and not next_trip_id:
                await cur.execute(
                    "SELECT trip_id FROM conversation_topics "
                    "WHERE topic_id=%s AND conversation_id=%s AND user_id=%s",
                    (next_topic_id, conversation_id, user_id),
                )
                topic_row = await cur.fetchone()
                if topic_row:
                    next_trip_id = topic_row.get("trip_id")
            if next_topic_id is None and next_trip_id is None:
                await cur.execute(
                    "SELECT topic_id, trip_id FROM conversation_topics "
                    "WHERE conversation_id=%s AND user_id=%s "
                    "ORDER BY last_turn_index DESC, updated_at DESC LIMIT 1",
                    (conversation_id, user_id),
                )
                fallback_topic = await cur.fetchone()
                if fallback_topic:
                    next_topic_id = fallback_topic.get("topic_id")
                    next_trip_id = fallback_topic.get("trip_id")
            await cur.execute(
                "SELECT COALESCE(MAX(turn_index), 0) AS t FROM conversation_messages "
                "WHERE conversation_id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            max_turn = int((await cur.fetchone())["t"])
            await cur.execute(
                "DELETE FROM agent_tasks WHERE conversation_id=%s AND user_id=%s "
                "AND (origin_turn_index >= %s "
                "OR (inserted_turn_index IS NOT NULL AND inserted_turn_index >= %s))",
                (conversation_id, user_id, turn_index, turn_index),
            )
            await cur.execute(
                "UPDATE conversations SET current_topic_id=%s, current_trip_id=%s, "
                "pending_confirm=NULL, pending_need_input=NULL, route_draft=NULL, "
                "fence_turn=%s, updated_at=CURRENT_TIMESTAMP(3) "
                "WHERE id=%s AND user_id=%s",
                (next_topic_id, next_trip_id, max_turn, conversation_id, user_id),
            )

            if doomed_trip_ids:
                for trip_id in dict.fromkeys(doomed_trip_ids):
                    await cur.execute(
                        "SELECT 1 FROM conversation_topics WHERE trip_id=%s LIMIT 1",
                        (trip_id,),
                    )
                    if await cur.fetchone():
                        continue
                    await cur.execute(
                        "SELECT 1 FROM conversations WHERE current_trip_id=%s LIMIT 1",
                        (trip_id,),
                    )
                    if await cur.fetchone():
                        continue
                    await cur.execute(
                        "UPDATE trips SET archived_at=COALESCE(archived_at, CURRENT_TIMESTAMP(3)) "
                        "WHERE trip_id=%s AND user_id=%s AND origin='topic' "
                        "AND status='draft' AND archived_at IS NULL",
                        (trip_id, user_id),
                    )

            if next_trip_id and doomed_artifacts:
                await cur.execute(
                    "SELECT travel_state, state_version FROM trips "
                    "WHERE trip_id=%s AND user_id=%s AND archived_at IS NULL FOR UPDATE",
                    (next_trip_id, user_id),
                )
                trip = await cur.fetchone()
                if trip and trip.get("travel_state"):
                    raw_state = trip["travel_state"]
                    if isinstance(raw_state, (str, bytes, bytearray)):
                        state = AgentTravelState.model_validate_json(raw_state)
                    elif isinstance(raw_state, dict):
                        state = AgentTravelState.model_validate(raw_state)
                    else:
                        state = AgentTravelState()
                    doomed_set = set(doomed_artifacts)
                    kept_locks = [
                        item for item in state.locked_items
                        if not (
                            isinstance(item.detail, dict)
                            and str(item.detail.get("artifact_id") or "") in doomed_set
                        )
                    ]
                    if len(kept_locks) != len(state.locked_items):
                        state.locked_items = kept_locks
                        next_version = int(trip.get("state_version") or 0) + 1
                        await cur.execute(
                            "UPDATE trips SET travel_state=%s, state_version=%s, "
                            "version=version+1 WHERE trip_id=%s AND user_id=%s",
                            (_dumps(state.model_dump(mode="json")), next_version,
                             next_trip_id, user_id),
                        )
