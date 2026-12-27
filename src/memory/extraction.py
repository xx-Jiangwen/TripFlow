"""Retired post-reply memory extraction compatibility surface.

Semantic preferences are produced exactly once by ``SemanticTurnPlan`` and
validated by ``MemoryStore.apply_semantic_preferences``.  No dialogue turn
schedules a second model pass, so this module makes no provider call and cannot
create a memory from an assistant reply.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from src.memory.models import MemoryItem
from src.memory.store import MemoryStore


@dataclass
class ExtractionResult:
    proposals: list[MemoryItem]
    error: str | None = None


async def propose(
    store: MemoryStore,
    user_id: str,
    *,
    category: str,
    value: Any,
    evidence: str,
    user_text: str,
    conversation_id: str | None = None,
    turn_index: int | None = None,
    trip_id: str | None = None,
) -> MemoryItem | None:
    """Strict compatibility wrapper; there is no arbitrary-value tool path."""
    return await store.propose(
        user_id, category=category, value=value, evidence=evidence,
        user_text=user_text, conversation_id=conversation_id,
        turn_index=turn_index, trip_id=trip_id,
    )


async def extract_after_reply(
    store: MemoryStore,
    llm: Any,
    **kwargs: Any,
) -> ExtractionResult:
    """No-op retained so old workers cannot create a second write path."""
    return ExtractionResult([], error="disabled")


def schedule_memory_extraction(
    store: MemoryStore, llm: Any, **kwargs: Any,
) -> asyncio.Task:
    """Schedule only the disabled no-op for rollouts with an imported caller."""
    return asyncio.create_task(extract_after_reply(store, llm, **kwargs))


async def wait_background_extractions() -> None:
    """Compatibility no-op: the retired extractor owns no background tasks."""
    return None
