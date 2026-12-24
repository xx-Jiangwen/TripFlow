"""MySQL conversation-store route drafts operations."""

from __future__ import annotations

import logging
from typing import Any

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
