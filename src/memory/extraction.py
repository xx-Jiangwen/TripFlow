"""Post-reply memory extraction using the fast model (design §8.6)."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from src.agents.json_utils import extract_json
from src.memory.models import MemoryItem, MemoryProposal
from src.memory.store import MemoryStore

logger = logging.getLogger("tripflow")
_BACKGROUND: set[asyncio.Task] = set()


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
    """Host-internal implementation of the model-facing ``memory_propose`` tool."""
    return await store.propose(
        user_id, category=category, value=value, evidence=evidence,
        user_text=user_text, conversation_id=conversation_id,
        turn_index=turn_index, trip_id=trip_id,
    )


async def extract_after_reply(
    store: MemoryStore,
    llm: Any,
    *,
    user_id: str,
    user_text: str,
    assistant_text: str,
    conversation_id: str,
    turn_index: int,
    trip_id: str | None,
) -> ExtractionResult:
    """Ask for candidate memories; every model proposal remains ``proposed``."""
    if llm is None:
        return ExtractionResult([])
    system = (
        "从一轮旅行对话中抽取值得跨会话记住的用户偏好或事实。只输出 JSON："
        '{"memories":[{"category":"diet|mobility|pace|interest|visited|companion|home|note",'
        '"value":任意JSON,"evidence":"用户原话的连续片段"}]}。'
        "只抽取用户明确表达或可由用户原话直接支持的内容；不要推断敏感的行动能力或宗教饮食。"
        "没有可记内容时返回 {\"memories\":[]}。"
    )
    payload = {
        "user": user_text,
        "assistant": assistant_text[:2000],
    }
    try:
        response = await llm.chat_messages(
            [{"role": "system", "content": system},
             {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            stream=False,
            disable_thinking=True,
            response_format={"type": "json_object"},
        )
        raw = extract_json(response.content or "")
        entries = raw.get("memories") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            entries = []
        proposals: list[MemoryItem] = []
        for entry in entries[:12]:
            if not isinstance(entry, dict):
                continue
            proposal = MemoryProposal.model_validate(entry)
            item = await propose(
                store, user_id,
                category=proposal.category,
                value=proposal.value,
                evidence=proposal.evidence,
                user_text=user_text,
                conversation_id=conversation_id,
                turn_index=turn_index,
                trip_id=trip_id,
            )
            if item is not None:
                proposals.append(item)
        return ExtractionResult(proposals)
    except Exception as exc:  # noqa: BLE001 - extraction never affects the turn
        logger.warning("[memory] extraction failed: %s", type(exc).__name__)
        return ExtractionResult([], error=type(exc).__name__)


def schedule_memory_extraction(store: MemoryStore, llm: Any, **kwargs: Any) -> asyncio.Task:
    task = asyncio.create_task(extract_after_reply(store, llm, **kwargs))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


async def wait_background_extractions() -> None:
    while _BACKGROUND:
        await asyncio.gather(*list(_BACKGROUND), return_exceptions=True)

