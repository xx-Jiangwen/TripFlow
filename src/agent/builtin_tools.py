"""Host-owned built-in tools that need conversation/user context (design §7.2)."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.agent.tianyi_artifact import tianyi_flight_rows, tianyi_hotel_rows
from src.plugin_host.outcome import ToolOutcome, ToolStatus, failure

logger = logging.getLogger("tripflow")

ARTIFACT_GET_SCHEMA = {
    "type": "function",
    "function": {
        "name": "artifact_get",
        "description": "取回当前会话中一张结果卡片的模型摘要和有大小上限的数据摘录",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "结果卡片 id"},
            },
            "required": ["id"],
        },
    },
}

HISTORY_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "history_search",
        "description": "检索当前用户已被挤出近期窗口的旧对话原文，结果按轮次标注",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "脱离上下文也成立的检索句"},
                "topic_id": {"type": "string", "description": "可选，仅检索某个话题"},
            },
            "required": ["query"],
        },
    },
}

MEMORY_PROPOSE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "memory_propose",
        "description": "提出一条值得记住的用户偏好；只会成为待确认建议，不能直接生效",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "diet/mobility/pace/interest/visited/companion/home/note",
                },
                "value": {"description": "结构化记忆值"},
                "evidence": {"type": "string", "description": "用户原话中的连续片段"},
            },
            "required": ["category", "value", "evidence"],
        },
    },
}

LOAD_SKILL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "load_skill",
        "description": "读取当前挂载技能的完整说明，或读取说明中列出的一个资源文件",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "技能名称"},
                "resource": {
                    "type": "string",
                    "description": "可选：技能目录内的准确资源路径",
                },
            },
            "required": ["name"],
        },
    },
}


def _summary(artifact: dict[str, Any]) -> str:
    data = artifact.get("data")
    if not isinstance(data, dict):
        return f"{artifact.get('renderer')}：{artifact.get('title')}"
    for key, unit in (("flights", "条航班"), ("hotels", "家酒店"),
                      ("pois", "个地点"), ("days", "天行程")):
        if isinstance(data.get(key), list):
            return f"{artifact.get('title')}：{len(data[key])} {unit}"
    markdown = data.get("markdown")
    if isinstance(markdown, str):
        return f"{artifact.get('title')}：{markdown[:300]}"
    return f"{artifact.get('title')}：{artifact.get('renderer')} 数据"


def _artifact_excerpt(artifact: dict[str, Any], max_chars: int) -> str:
    provenance = artifact.get("provenance")
    if (
        artifact.get("renderer") == "markdown"
        and isinstance(provenance, dict)
        and provenance.get("plugin") == "tianyi-travel"
    ):
        flights = tianyi_flight_rows(artifact)
        if flights:
            return (
                f"完整航班列表（共 {len(flights)} 条，列表完整未截断）：\n"
                f"{json.dumps(flights, ensure_ascii=False)}"
            )
        hotels = tianyi_hotel_rows(artifact)
        if hotels:
            return (
                f"完整酒店列表（共 {len(hotels)} 条，列表完整未截断）：\n"
                f"{json.dumps(hotels, ensure_ascii=False)}"
            )
    excerpt = json.dumps(artifact.get("data") or {}, ensure_ascii=False)
    if len(excerpt) > max_chars:
        excerpt = excerpt[:max_chars] + "…（摘录已截断）"
    return f"数据摘录（上限 {max_chars} 字符）：{excerpt}"


async def artifact_get(artifact_id: str, *, user_id: str | None,
                       conversation_id: str | None, getter: Any,
                       max_chars: int = 4000,
                       valid_ids_getter: Any = None) -> ToolOutcome:
    async def available_ids() -> list[str]:
        if valid_ids_getter is None or not user_id or not conversation_id:
            return []
        try:
            cards = await valid_ids_getter(
                user_id, conversation_id, limit=20,
            )
        except Exception:  # noqa: BLE001 - recovery hints must not mask not_found
            return []
        return [
            str(card.get("id")) for card in (cards or [])
            if isinstance(card, dict) and card.get("id")
        ]

    def miss(ids: list[str] | None = None) -> ToolOutcome:
        ids = list(ids or [])
        logger.warning(
            "[agent] artifact_get not_found id=%s conversation_id=%s available=%s",
            artifact_id, conversation_id, ",".join(ids),
        )
        return failure(
            ToolStatus.ERROR,
            f"结果卡片 {artifact_id} 不存在；当前会话没有其他可用的结果卡片。"
            if not ids else
            f"结果卡片 {artifact_id} 不存在。当前会话可用的结果卡片 id："
            f"{'、'.join(ids)}。请改用其中一个 id。",
            code="not_found",
        )

    if not user_id or not conversation_id or getter is None:
        return miss()
    try:
        artifact = await getter(user_id, conversation_id, artifact_id)
    except Exception:  # noqa: BLE001 - missing and foreign ids must be indistinguishable
        return miss(await available_ids())
    if not isinstance(artifact, dict):
        return miss(await available_ids())
    content = (
        f"[OK] {_summary(artifact)}\n"
        f"artifact_id={artifact.get('id')} renderer={artifact.get('renderer')}\n"
        f"{_artifact_excerpt(artifact, max_chars)}"
    )
    if artifact.get("stale"):
        content = f"警告：该结果卡片基于旧需求，已失效，请重新查询。\n{content}"
    return ToolOutcome(
        status=ToolStatus.OK,
        content=content,
        extra={"summary": _summary(artifact)},
    )


async def history_search(
    query: str,
    *,
    user_id: str | None,
    topic_id: str | None,
    searcher: Any,
    limit: int = 10,
) -> ToolOutcome:
    if not user_id or searcher is None:
        return failure(ToolStatus.ERROR, "历史检索不可用", code="search_unavailable")
    try:
        text = await searcher.history_text(
            user_id, query, topic_id=topic_id, limit=limit,
        )
    except Exception:  # noqa: BLE001 - ES failure must not look like "not found"
        return failure(ToolStatus.ERROR, "历史检索暂不可用", code="search_unavailable")
    if text == "没有找到匹配的历史原文。":
        return failure(ToolStatus.EMPTY, text, code="no_results")
    return ToolOutcome(
        ToolStatus.OK, text,
        extra={"summary": "已检索历史原文"},
    )


async def memory_propose(
    category: str,
    value: Any,
    evidence: str,
    *,
    user_id: str | None,
    user_text: str,
    conversation_id: str | None,
    turn_index: int | None,
    trip_id: str | None,
    service: Any,
) -> ToolOutcome:
    if not user_id or service is None:
        return failure(ToolStatus.ERROR, "记忆服务不可用", code="memory_unavailable")
    item = await service.propose(
        user_id, category=category, value=value, evidence=evidence,
        user_text=user_text, conversation_id=conversation_id,
        turn_index=turn_index, trip_id=trip_id,
    )
    if item is None:
        return failure(
            ToolStatus.DENIED,
            "这条敏感信息缺少用户的明确原话，未记录。",
            code="sensitive_without_evidence",
        )
    return ToolOutcome(
        ToolStatus.OK,
        "已提出一条待确认记忆；它不会作为硬约束使用。",
        extra={"summary": "已提出待确认记忆"},
    )
