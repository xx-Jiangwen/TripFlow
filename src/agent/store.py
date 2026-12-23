"""Conversation persistence in MySQL (design §8.2, §8.8).

MySQL is the single source of truth for conversations.  When it is not
reachable the agent endpoint answers ``503 session_store_unavailable``; there
is deliberately no in-memory fallback, because a "conversation" that silently
forgets everything is worse than an explicit error (§8.8).

Every query filters by ``user_id``.  A conversation id owned by someone else
is indistinguishable from a missing one (404), so ids cannot be probed.

Transactions are always ended (commit or rollback) before a connection goes
back to the pool: an open transaction holding a metadata lock is what made
test runs hang silently before (see tests/conftest.py ``_truncate``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from src.plugin_host.outcome import Artifact
from src.memory.expiry import refresh_trip_item_expiries
from src.memory.store import MemoryStore
from src.state.travel_state import FieldStatus, TravelState
from src.trips.errors import Conflict, NotFound, TripError
from src.state.updates import add_lock, apply_updates
from src.agent.travel_state import (
    AgentTravelState,
    ensure_day_fields,
    normalize_day_params,
)

from .provenance import artifact_is_stale, constraints_fingerprint
from .events import normalize_need_input
from .tianyi_artifact import tianyi_flight_rows, tianyi_hotel_rows
from .turns import TaskAlreadySuspended, TaskConflict

logger = logging.getLogger("tripflow")

HISTORY_TURNS = 40          # rows loaded per turn; the token budget trims further
ACQUIRE_TIMEOUT_S = 5.0


class SessionStoreUnavailable(TripError):
    code = "session_store_unavailable"
    http_status = 503


class ConversationNotFound(NotFound):
    pass


class TurnFenced(TripError):
    code = "turn_fenced"
    http_status = 409


_TASK_SELECT = (
    "SELECT task_id, conversation_id, user_id, "
    "CASE WHEN status='SUSPENDED' AND suspend_deadline <= CURRENT_TIMESTAMP(3) "
    "THEN 'CANCELED' ELSE status END AS status, "
    "origin_turn_index, origin_text, inserted_turn_index, planner, "
    "resume_count, max_resume_count, version, idempotency_key, "
    "suspend_deadline, created_at, updated_at FROM agent_tasks"
)


def _task_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["planner"] = _json_value(out.get("planner"))
    for key in ("suspend_deadline", "created_at", "updated_at"):
        value = out.get(key)
        if getattr(value, "isoformat", None):
            out[key] = value.isoformat()
    return out


def task_payload(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if task is None:
        return None
    return {
        "task_id": task["task_id"],
        "origin_text": task["origin_text"],
        "version": int(task["version"]),
        "status": task["status"],
        "resume_count": int(task["resume_count"]),
        "max_resume_count": int(task["max_resume_count"]),
    }


_turn_index: ContextVar[int | None] = ContextVar("tripflow_store_turn_index", default=None)


@contextmanager
def turn_index_context(turn_index: int):
    """Carry a turn's fence through existing helper call sites."""
    token = _turn_index.set(turn_index)
    try:
        yield
    finally:
        _turn_index.reset(token)


@dataclass
class TurnHandle:
    conversation_id: str
    turn_index: int
    history: list[dict[str, Any]]
    created: bool


@dataclass
class ResolverContext:
    current_topic: dict[str, Any] | None
    topics: list[dict[str, Any]]
    conversation_date: date


def _unavailable_errors() -> tuple[type[BaseException], ...]:
    errs: list[type[BaseException]] = [OSError, asyncio.TimeoutError, TimeoutError, ConnectionError]
    try:
        import aiomysql  # re-exports pymysql's error classes

        errs += [aiomysql.OperationalError, aiomysql.InterfaceError]
    except ImportError:  # pragma: no cover
        pass
    return tuple(errs)


_UNAVAILABLE = _unavailable_errors()


def _is_integrity_error(exc: BaseException) -> bool:
    return type(exc).__name__ == "IntegrityError"


def _dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _json_value(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def _topic_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in ("block", "travel_state", "destinations"):
        out[key] = _json_value(out.get(key))
    for key in ("start_date", "end_date"):
        if getattr(out.get(key), "isoformat", None):
            out[key] = out[key].isoformat()
    return out


class MySQLConversationStore:
    def __init__(self, pool: Any):
        if pool is None:
            raise SessionStoreUnavailable("会话存储暂不可用，请稍后重试")
        self.pool = pool

    @asynccontextmanager
    async def _tx(self):
        try:
            ctx = self.pool.acquire()
            conn = await asyncio.wait_for(ctx.__aenter__(), ACQUIRE_TIMEOUT_S)
        except _UNAVAILABLE as exc:
            logger.error("[agent] session store unavailable: %s", type(exc).__name__)
            raise SessionStoreUnavailable("会话存储暂不可用，请稍后重试") from exc
        committed = False
        try:
            async with conn.cursor() as cur:
                yield cur
            await conn.commit()
            committed = True
        except _UNAVAILABLE as exc:
            logger.error("[agent] session store failed mid-transaction: %s", type(exc).__name__)
            raise SessionStoreUnavailable("会话存储暂不可用，请稍后重试") from exc
        finally:
            if not committed:
                try:
                    await conn.rollback()
                except Exception:  # noqa: BLE001 - connection may already be gone
                    pass
            await ctx.__aexit__(None, None, None)

    async def _fence(self, cur: Any, user_id: str, conversation_id: str,
                     turn_index: int | None = None) -> None:
        """Lock the conversation row and reject a stale turn in this transaction."""
        expected = _turn_index.get() if turn_index is None else turn_index
        if expected is None:
            raise TurnFenced("缺少轮次围栏，已拒绝写入")
        await cur.execute(
            "SELECT fence_turn FROM conversations "
            "WHERE id=%s AND user_id=%s FOR SHARE",
            (conversation_id, user_id),
        )
        row = await cur.fetchone()
        if not row:
            raise ConversationNotFound("会话不存在")
        if int(row.get("fence_turn") or 0) != int(expected):
            raise TurnFenced("该轮次已被新消息取代")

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

    async def get_task(
        self, user_id: str, conversation_id: str, task_id: str,
    ) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                f"{_TASK_SELECT} WHERE task_id=%s AND conversation_id=%s AND user_id=%s",
                (task_id, conversation_id, user_id),
            )
            task = _task_row(await cur.fetchone())
        if task is None:
            raise ConversationNotFound("任务不存在")
        return task

    async def get_suspended_task(
        self, user_id: str, conversation_id: str,
    ) -> dict[str, Any] | None:
        async with self._tx() as cur:
            await cur.execute(
                f"{_TASK_SELECT} WHERE conversation_id=%s AND user_id=%s "
                "AND status='SUSPENDED' AND suspend_deadline > CURRENT_TIMESTAMP(3) "
                "ORDER BY created_at DESC, task_id DESC LIMIT 1",
                (conversation_id, user_id),
            )
            return _task_row(await cur.fetchone())

    async def create_task(
        self,
        user_id: str,
        conversation_id: str,
        *,
        origin_turn_index: int,
        origin_text: str,
        planner: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        max_resume_count: int = 3,
    ) -> dict[str, Any]:
        task_id = str(uuid.uuid4())
        key = idempotency_key or f"pause:{task_id}"
        try:
            async with self._tx() as cur:
                await cur.execute(
                    "SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE",
                    (conversation_id, user_id),
                )
                if not await cur.fetchone():
                    raise ConversationNotFound("会话不存在")
                await cur.execute(
                    f"{_TASK_SELECT} WHERE conversation_id=%s AND user_id=%s "
                    "AND status='SUSPENDED' AND suspend_deadline > CURRENT_TIMESTAMP(3) "
                    "ORDER BY created_at DESC, task_id DESC LIMIT 1 FOR UPDATE",
                    (conversation_id, user_id),
                )
                existing = _task_row(await cur.fetchone())
                if existing is not None:
                    raise TaskAlreadySuspended(
                        "该对话已有暂停中的任务",
                        {"task": task_payload(existing)},
                    )
                await cur.execute(
                    "INSERT INTO agent_tasks "
                    "(task_id, conversation_id, user_id, status, origin_turn_index, "
                    "origin_text, planner, resume_count, max_resume_count, version, "
                    "idempotency_key, suspend_deadline) "
                    "VALUES (%s,%s,%s,'SUSPENDED',%s,%s,%s,0,%s,1,%s,"
                    "DATE_ADD(CURRENT_TIMESTAMP(3), INTERVAL 24 HOUR))",
                    (
                        task_id, conversation_id, user_id, origin_turn_index,
                        origin_text, _dumps(planner), int(max_resume_count), key,
                    ),
                )
                await cur.execute(f"{_TASK_SELECT} WHERE task_id=%s", (task_id,))
                task = _task_row(await cur.fetchone())
            return task
        except Exception as exc:
            if not _is_integrity_error(exc):
                raise
            raise Conflict("任务的幂等键已使用") from exc

    async def set_task_inserted_turn(
        self, task_id: str, inserted_turn_index: int,
    ) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                "UPDATE agent_tasks SET inserted_turn_index=%s "
                "WHERE task_id=%s AND status='SUSPENDED'",
                (inserted_turn_index, task_id),
            )
            await cur.execute(f"{_TASK_SELECT} WHERE task_id=%s", (task_id,))
            task = _task_row(await cur.fetchone())
        if task is None:
            raise ConversationNotFound("任务不存在")
        return task

    async def claim_resume(
        self,
        user_id: str,
        conversation_id: str,
        task_id: str,
        version: int,
    ) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                "UPDATE agent_tasks SET status='RESUMING', version=version+1, "
                "resume_count=resume_count+1, updated_at=CURRENT_TIMESTAMP(3) "
                "WHERE task_id=%s AND conversation_id=%s AND user_id=%s "
                "AND status='SUSPENDED' AND version=%s "
                "AND resume_count < max_resume_count "
                "AND suspend_deadline > CURRENT_TIMESTAMP(3)",
                (task_id, conversation_id, user_id, int(version)),
            )
            claimed = cur.rowcount == 1
            await cur.execute(
                f"{_TASK_SELECT} WHERE task_id=%s AND conversation_id=%s AND user_id=%s",
                (task_id, conversation_id, user_id),
            )
            task = _task_row(await cur.fetchone())
            if task is None:
                raise ConversationNotFound("任务不存在")
            if not claimed:
                raise TaskConflict("任务状态已变化", {"task": task_payload(task)})
            return task

    async def discard_task(
        self,
        user_id: str,
        conversation_id: str,
        task_id: str,
        version: int,
    ) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                "UPDATE agent_tasks SET status='CANCELED', version=version+1, "
                "updated_at=CURRENT_TIMESTAMP(3) "
                "WHERE task_id=%s AND conversation_id=%s AND user_id=%s "
                "AND status='SUSPENDED' AND version=%s "
                "AND suspend_deadline > CURRENT_TIMESTAMP(3)",
                (task_id, conversation_id, user_id, int(version)),
            )
            discarded = cur.rowcount == 1
            await cur.execute(
                f"{_TASK_SELECT} WHERE task_id=%s AND conversation_id=%s AND user_id=%s",
                (task_id, conversation_id, user_id),
            )
            task = _task_row(await cur.fetchone())
            if task is None:
                raise ConversationNotFound("任务不存在")
            if not discarded:
                raise TaskConflict("任务状态已变化", {"task": task_payload(task)})
            return task

    async def update_task_planner(
        self, task_id: str, planner: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        async with self._tx() as cur:
            await cur.execute(
                "UPDATE agent_tasks SET planner=%s, version=version+1, "
                "updated_at=CURRENT_TIMESTAMP(3) "
                "WHERE task_id=%s AND status='SUSPENDED'",
                (_dumps(planner), task_id),
            )
            await cur.execute(f"{_TASK_SELECT} WHERE task_id=%s", (task_id,))
            return _task_row(await cur.fetchone())

    async def finish_task(self, task_id: str, status: str) -> dict[str, Any] | None:
        if status not in {"SUSPENDED", "COMPLETED", "FAILED", "CANCELED"}:
            raise ValueError(status)
        async with self._tx() as cur:
            if status == "SUSPENDED":
                await cur.execute(
                    "UPDATE agent_tasks SET status='SUSPENDED', version=version+1, "
                    "suspend_deadline=DATE_ADD(CURRENT_TIMESTAMP(3), INTERVAL 24 HOUR), "
                    "updated_at=CURRENT_TIMESTAMP(3) "
                    "WHERE task_id=%s AND status='RESUMING'",
                    (task_id,),
                )
            else:
                await cur.execute(
                    "UPDATE agent_tasks SET status=%s, version=version+1, "
                    "updated_at=CURRENT_TIMESTAMP(3) "
                    "WHERE task_id=%s AND status='RESUMING'",
                    (status, task_id),
                )
            await cur.execute(f"{_TASK_SELECT} WHERE task_id=%s", (task_id,))
            return _task_row(await cur.fetchone())

    async def begin_turn(self, user_id: str, conversation_id: str | None, text: str) -> TurnHandle:
        """Create/lock the conversation, append the user row, load recent history."""
        created = conversation_id is None
        cid = conversation_id or str(uuid.uuid4())
        async with self._tx() as cur:
            if created:
                await cur.execute("INSERT INTO conversations (id, user_id, title) VALUES (%s, %s, %s)",
                                  (cid, user_id, text.strip()[:60]))
            else:
                # FOR UPDATE serialises concurrent turns of one conversation, so
                # MAX(turn_index)+1 below cannot hand out the same number twice.
                await cur.execute("SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE",
                                  (cid, user_id))
                if not await cur.fetchone():
                    raise ConversationNotFound("会话不存在")
            await cur.execute("SELECT COALESCE(MAX(turn_index), 0) AS t FROM conversation_messages "
                              "WHERE conversation_id=%s AND user_id=%s", (cid, user_id))
            last = int((await cur.fetchone())["t"])
            turn = last + 1
            history: list[dict[str, Any]] = []
            if last:
                await cur.execute(
                    "SELECT turn_index, seq, role, content, tool_calls, summary, "
                    "topic_id, trip_id, intent FROM conversation_messages "
                    "WHERE conversation_id=%s AND user_id=%s AND turn_index > %s "
                    "ORDER BY turn_index, seq", (cid, user_id, max(0, last - HISTORY_TURNS)))
                history = list(await cur.fetchall())
            await cur.execute(
                "INSERT INTO conversation_messages (conversation_id, user_id, role, content, turn_index, seq) "
                "VALUES (%s, %s, 'user', %s, %s, 0)", (cid, user_id, text, turn))
            message_id = cur.lastrowid
            await MemoryStore.enqueue(
                cur, "conv_messages", str(message_id), "upsert",
                {"reason": "begin_turn"},
            )
            await cur.execute(
                "UPDATE conversations SET fence_turn=%s, pending_confirm=NULL "
                "WHERE id=%s AND user_id=%s",
                (turn, cid, user_id),
            )
        return TurnHandle(conversation_id=cid, turn_index=turn, history=history, created=created)

    async def save_artifact(self, user_id: str, conversation_id: str, turn_index: int,
                            tool_call_id: str, artifact: Artifact) -> None:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "INSERT INTO artifacts (id, conversation_id, user_id, turn_index, tool_call_id, renderer, title, "
                "data, provenance) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE data=VALUES(data), title=VALUES(title), "
                "renderer=VALUES(renderer), provenance=VALUES(provenance), "
                "tool_call_id=VALUES(tool_call_id)",
                (artifact.id, conversation_id, user_id, turn_index, tool_call_id, artifact.renderer,
                 artifact.title[:255], _dumps(artifact.data), _dumps(artifact.provenance)))

    async def update_artifact_data(
        self,
        user_id: str,
        conversation_id: str,
        artifact_id: str,
        data: dict[str, Any],
        *,
        turn_index: int | None = None,
    ) -> None:
        """Replace the data of an existing owned artifact in place (same id)."""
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
                "UPDATE artifacts SET data=%s "
                "WHERE id=%s AND user_id=%s AND conversation_id=%s",
                (_dumps(data), artifact_id, user_id, conversation_id),
            )
            if cur.rowcount != 1:
                raise NotFound("结果卡片不存在")

    async def finish_turn(self, user_id: str, conversation_id: str, turn_index: int,
                          rows: list[dict[str, Any]], *,
                          topic_id: str | None = None, trip_id: str | None = None) -> None:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            if not await cur.fetchone():
                raise ConversationNotFound("会话不存在")
            for seq, row in enumerate(rows, start=1):
                await cur.execute(
                    "INSERT INTO conversation_messages (conversation_id, user_id, role, content, tool_calls, "
                    "summary, turn_index, seq, topic_id, trip_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (conversation_id, user_id, row["role"], row.get("content"), _dumps(row.get("tool_calls")),
                     row.get("summary"), turn_index, seq, topic_id, trip_id))
                await MemoryStore.enqueue(
                    cur, "conv_messages", str(cur.lastrowid), "upsert",
                    {"reason": "finish_turn"},
                )
            await cur.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP(3) WHERE id=%s AND user_id=%s",
                              (conversation_id, user_id))

    async def get_artifact(self, user_id: str, artifact_id: str) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute("SELECT id, conversation_id, renderer, title, data, provenance FROM artifacts "
                              "WHERE id=%s AND user_id=%s", (artifact_id, user_id))
            row = await cur.fetchone()
        if not row:
            raise NotFound("结果卡片不存在")
        return {**row, "data": json.loads(row["data"]), "provenance": json.loads(row["provenance"])}

    async def get_artifact_for_conversation(self, user_id: str, conversation_id: str,
                                            artifact_id: str) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, conversation_id, renderer, title, data, provenance FROM artifacts "
                "WHERE id=%s AND user_id=%s AND conversation_id=%s",
                (artifact_id, user_id, conversation_id),
            )
            row = await cur.fetchone()
            if not row:
                raise NotFound("结果卡片不存在")
            await cur.execute(
                "SELECT c.current_trip_id, t.travel_state "
                "FROM conversations c LEFT JOIN trips t ON t.trip_id=c.current_trip_id "
                "WHERE c.id=%s AND c.user_id=%s",
                (conversation_id, user_id),
            )
            context = await cur.fetchone()
        if not row:
            raise NotFound("结果卡片不存在")
        provenance = _json_value(row.get("provenance")) or {}
        state = _json_value((context or {}).get("travel_state"))
        trip_id = (context or {}).get("current_trip_id")
        return {
            **row,
            "data": _json_value(row.get("data")),
            "provenance": provenance,
            "stale": artifact_is_stale(row["renderer"], provenance, trip_id, state),
        }

    async def set_pending_confirm(self, user_id: str, conversation_id: str,
                                  pending: dict[str, Any], *,
                                  turn_index: int | None = None) -> None:
        await self._set_pending(
            user_id, conversation_id, "pending_confirm", pending, turn_index=turn_index,
        )

    async def set_pending_need_input(self, user_id: str, conversation_id: str,
                                     pending: dict[str, Any], *,
                                     turn_index: int | None = None) -> None:
        await self._set_pending(
            user_id, conversation_id, "pending_need_input", pending, turn_index=turn_index,
        )

    async def set_pending_memory_question(self, user_id: str, conversation_id: str,
                                          pending: dict[str, Any]) -> bool:
        """Store a memory question only when no resolver question occupies the slot."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT pending_need_input FROM conversations "
                "WHERE id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound("会话不存在")
            existing = row.get("pending_need_input")
            if isinstance(existing, (str, bytes, bytearray)):
                try:
                    existing = json.loads(existing)
                except (TypeError, ValueError):
                    existing = None
            if isinstance(existing, dict) and existing:
                return False
            payload = normalize_need_input(pending)
            payload["kind"] = "memory"
            await cur.execute(
                "UPDATE conversations SET pending_need_input=%s "
                "WHERE id=%s AND user_id=%s",
                (_dumps(payload), conversation_id, user_id),
            )
            if cur.rowcount != 1:
                raise ConversationNotFound("会话不存在")
        return True

    async def get_pending_memory_question(self, user_id: str,
                                          conversation_id: str) -> dict[str, Any] | None:
        pending = await self.get_pending_need_input(user_id, conversation_id)
        if isinstance(pending, dict) and pending.get("kind") == "memory":
            return pending
        return None

    async def take_pending_memory_question(self, user_id: str,
                                           conversation_id: str) -> dict[str, Any] | None:
        """Consume a memory question: it is asked once and closes on next message."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT pending_need_input FROM conversations "
                "WHERE id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound("会话不存在")
            pending = row.get("pending_need_input")
            if isinstance(pending, (str, bytes, bytearray)):
                try:
                    pending = json.loads(pending)
                except (TypeError, ValueError):
                    pending = None
            if not (isinstance(pending, dict) and pending.get("kind") == "memory"):
                return None
            await cur.execute(
                "UPDATE conversations SET pending_need_input=NULL "
                "WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
        return pending

    async def get_pending_need_input(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT pending_need_input FROM conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            row = await cur.fetchone()
        if not row:
            raise ConversationNotFound("会话不存在")
        pending = row.get("pending_need_input")
        if isinstance(pending, (str, bytes, bytearray)):
            try:
                pending = json.loads(pending)
            except (TypeError, ValueError):
                pending = None
        return pending if isinstance(pending, dict) else None

    async def dismiss_pending_need_input(
        self, user_id: str, conversation_id: str,
    ) -> bool:
        """Clear one user-owned pending question without a turn fence."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT pending_need_input FROM conversations "
                "WHERE id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound("会话不存在")
            if _json_value(row.get("pending_need_input")) is None:
                return False
            await cur.execute(
                "UPDATE conversations SET pending_need_input=NULL "
                "WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            if cur.rowcount != 1:
                raise ConversationNotFound("会话不存在")
        return True

    async def clear_pending_need_input(self, user_id: str, conversation_id: str, *,
                                       turn_index: int | None = None) -> None:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute(
                "UPDATE conversations SET pending_need_input=NULL WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            )
            if cur.rowcount != 1:
                raise ConversationNotFound("会话不存在")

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

    async def _set_pending(self, user_id: str, conversation_id: str, column: str,
                           pending: dict[str, Any], *,
                           turn_index: int | None = None) -> None:
        if column not in ("pending_confirm", "pending_need_input"):
            raise ValueError(column)
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            if column == "pending_need_input":
                await cur.execute(
                    "SELECT pending_need_input FROM conversations "
                    "WHERE id=%s AND user_id=%s FOR UPDATE",
                    (conversation_id, user_id),
                )
                row = await cur.fetchone()
                if not row:
                    raise ConversationNotFound("会话不存在")
                existing = row.get("pending_need_input")
                if isinstance(existing, (str, bytes, bytearray)):
                    try:
                        existing = json.loads(existing)
                    except (TypeError, ValueError):
                        existing = None
                if isinstance(existing, dict) and existing.get("kind") == "memory":
                    # A memory question and a resolver question never clobber
                    # each other; callers check the slot before asking.
                    return
            await cur.execute(
                f"UPDATE conversations SET {column}=%s WHERE id=%s AND user_id=%s",
                (_dumps(pending), conversation_id, user_id),
            )
            if cur.rowcount != 1:
                raise ConversationNotFound("会话不存在")

    async def take_pending_confirm(self, user_id: str, call_id: str,
                                   conversation_id: str | None = None) -> tuple[str, dict[str, Any]]:
        async with self._tx() as cur:
            if conversation_id:
                await cur.execute(
                    "SELECT id, pending_confirm FROM conversations "
                    "WHERE id=%s AND user_id=%s FOR UPDATE",
                    (conversation_id, user_id),
                )
            else:
                await cur.execute(
                    "SELECT id, pending_confirm FROM conversations "
                    "WHERE user_id=%s AND JSON_UNQUOTE(JSON_EXTRACT(pending_confirm, '$.call_id'))=%s "
                    "FOR UPDATE",
                    (user_id, call_id),
                )
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound("会话或待确认操作不存在")
            pending = row["pending_confirm"]
            if isinstance(pending, (str, bytes, bytearray)):
                try:
                    pending = json.loads(pending)
                except (ValueError, TypeError):
                    pending = None
            if not isinstance(pending, dict) or pending.get("call_id") != call_id:
                raise Conflict("确认请求已失效，请重新发起操作")
            await cur.execute(
                "UPDATE conversations SET pending_confirm=NULL WHERE id=%s AND user_id=%s",
                (row["id"], user_id),
            )
        return row["id"], pending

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
            params, invalid_days = normalize_day_params(params)
            outcome = apply_updates(
                state, params, status=FieldStatus.USER_PROVIDED,
                source=source, turn=turn_index,
                explicit_fields=explicit_fields or set(params),
            )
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
            destinations = [state.dest.value] if state.get("dest") else []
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

    async def replace_tool_result(self, user_id: str, conversation_id: str, call_id: str,
                                  *, content: str, summary: str, status: str,
                                  duration_ms: int) -> None:
        """Update the placeholder row left by a confirmation pause."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, tool_calls FROM conversation_messages "
                "WHERE conversation_id=%s AND user_id=%s AND role='tool' "
                "ORDER BY turn_index DESC, seq DESC",
                (conversation_id, user_id),
            )
            rows = list(await cur.fetchall())
            target = None
            for row in rows:
                meta = row["tool_calls"]
                if isinstance(meta, (str, bytes, bytearray)):
                    try:
                        meta = json.loads(meta)
                    except (ValueError, TypeError):
                        meta = {}
                if isinstance(meta, dict) and meta.get("call_id") == call_id:
                    target = (row, meta)
                    break
            if target is None:
                return
            row, meta = target
            meta.update({"status": status, "duration_ms": duration_ms})
            await cur.execute(
                "UPDATE conversation_messages SET content=%s, summary=%s, tool_calls=%s "
                "WHERE id=%s AND user_id=%s",
                (content, summary, _dumps(meta), row["id"], user_id),
            )
            await MemoryStore.enqueue(
                cur, "conv_messages", str(row["id"]), "upsert",
                {"reason": "replace_tool_result"},
            )

    async def lock_artifact(self, user_id: str, conversation_id: str,
                            artifact_id: str, item_index: int) -> dict[str, Any]:
        """Atomically derive one lock from an owned artifact and bump state_version."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, current_trip_id FROM conversations "
                "WHERE id=%s AND user_id=%s FOR UPDATE",
                (conversation_id, user_id),
            )
            conversation = await cur.fetchone()
            if not conversation:
                raise ConversationNotFound("会话不存在")
            current_trip_id = conversation.get("current_trip_id")
            current_state = None
            if current_trip_id:
                await cur.execute(
                    "SELECT travel_state FROM trips "
                    "WHERE trip_id=%s AND user_id=%s AND archived_at IS NULL",
                    (current_trip_id, user_id),
                )
                current_trip = await cur.fetchone()
                current_state = _json_value((current_trip or {}).get("travel_state"))
            await cur.execute(
                "SELECT renderer, title, data, provenance FROM artifacts "
                "WHERE id=%s AND user_id=%s AND conversation_id=%s",
                (artifact_id, user_id, conversation_id),
            )
            artifact = await cur.fetchone()
            if not artifact:
                raise NotFound("结果卡片不存在")
            data = artifact["data"]
            provenance = artifact["provenance"]
            if isinstance(data, (str, bytes, bytearray)):
                data = json.loads(data)
            if isinstance(provenance, (str, bytes, bytearray)):
                provenance = json.loads(provenance)
            renderer = artifact["renderer"]
            if not isinstance(provenance, dict) or not provenance.get("constraints"):
                raise Conflict("该结果卡片缺少需求标记，无法确认是否仍适用，请重新查询")
            if artifact_is_stale(renderer, provenance, current_trip_id, current_state):
                raise Conflict("该结果卡片基于旧需求，已失效，请重新查询")
            rows_key, kind = {
                "flight-list": ("flights", "flight"),
                "hotel-list": ("hotels", "hotel"),
                "poi-list": ("pois", "poi"),
            }.get(renderer, (None, None))
            rows = data.get(rows_key) if rows_key else None
            if (
                rows is None
                and renderer == "markdown"
                and provenance.get("plugin") == "tianyi-travel"
            ):
                artifact_view = {"data": data, "provenance": provenance}
                flights = tianyi_flight_rows(artifact_view)
                if flights:
                    rows, kind = flights, "flight"
                else:
                    hotels = tianyi_hotel_rows(artifact_view)
                    if hotels:
                        rows, kind = hotels, "hotel"
            if not isinstance(rows, list) or not (0 <= item_index < len(rows)):
                raise Conflict("结果卡片中没有这个候选项目")
            item = rows[item_index]
            if not isinstance(item, dict):
                raise Conflict("候选项目格式不正确")
            name = str(item.get("airline") or item.get("name") or f"{artifact['title']} #{item_index + 1}")[:200]
            detail = {
                **item,
                "artifact_id": artifact_id,
                "item_index": item_index,
                "dataClass": "demo" if provenance.get("demo") else "real",
            }
            trip_id = current_trip_id
            if not trip_id:
                trip_id = str(uuid.uuid4())
                await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
                await cur.execute(
                    "INSERT INTO trips (trip_id, user_id, title, destinations, origin, version, travel_state, state_version) "
                    "VALUES (%s,%s,%s,%s,'topic',1,%s,0)",
                    (trip_id, user_id, (artifact["title"] or "旅行计划")[:160], _dumps([]), _dumps(None)),
                )
                await cur.execute(
                    "UPDATE conversations SET current_trip_id=%s WHERE id=%s AND user_id=%s",
                    (trip_id, conversation_id, user_id),
                )
            await cur.execute(
                "SELECT travel_state, state_version FROM trips "
                "WHERE trip_id=%s AND user_id=%s AND archived_at IS NULL FOR UPDATE",
                (trip_id, user_id),
            )
            trip = await cur.fetchone()
            if not trip:
                raise NotFound("当前行程不存在")
            raw_state = trip["travel_state"]
            if isinstance(raw_state, (str, bytes, bytearray)):
                state = AgentTravelState.model_validate_json(raw_state)
            elif isinstance(raw_state, dict):
                state = AgentTravelState.model_validate(raw_state)
            else:
                state = AgentTravelState()
            ensure_day_fields(state)
            add_lock(state, kind, name, detail=detail, source=f"artifact:{artifact_id}")
            next_version = int(trip["state_version"]) + 1
            await cur.execute(
                "UPDATE trips SET travel_state=%s, state_version=%s, version=version+1 "
                "WHERE trip_id=%s AND user_id=%s",
                (_dumps(state.model_dump(mode="json")), next_version, trip_id, user_id),
            )
        return {
            "trip_id": trip_id,
            "state_version": next_version,
            "kind": kind,
            "name": name,
            "dataClass": detail["dataClass"],
        }
