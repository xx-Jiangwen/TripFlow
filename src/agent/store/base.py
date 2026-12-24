"""Shared MySQL conversation-store transactions, fences, and row helpers."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from typing import Any

from src.errors import NotFound, TripError

logger = logging.getLogger("tripflow")

HISTORY_TURNS = 40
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



class StoreBase:
    """Connection acquisition and optimistic turn fencing."""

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
