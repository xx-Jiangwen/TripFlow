"""MySQL conversation-store tasks operations."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from src.errors import Conflict

from ..turns import TaskAlreadySuspended, TaskConflict
from .base import (
    ConversationNotFound,
    _TASK_SELECT,
    _dumps,
    _is_integrity_error,
    _task_row,
    task_payload,
)

logger = logging.getLogger("tripflow")


class TaskQueries:
    """Tasks persistence methods."""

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
