"""Conversation persistence facade composed from focused store mixins."""

from __future__ import annotations

from .base import (
    ConversationNotFound,
    ResolverContext,
    SessionStoreUnavailable,
    StoreBase,
    TurnFenced,
    TurnHandle,
    task_payload,
    turn_index_context,
)
from .conversations import ConversationQueries
from .route_drafts import RouteDraftQueries
from .tasks import TaskQueries
from .topics import TopicQueries
from .turns import TurnQueries


class MySQLConversationStore(
    ConversationQueries,
    TaskQueries,
    TurnQueries,
    RouteDraftQueries,
    TopicQueries,
    StoreBase,
):
    """Public store preserving the original method surface."""


__all__ = [
    "ConversationNotFound",
    "MySQLConversationStore",
    "ResolverContext",
    "SessionStoreUnavailable",
    "TurnFenced",
    "TurnHandle",
    "task_payload",
    "turn_index_context",
]
