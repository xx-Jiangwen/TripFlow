"""Conservative prompt-token estimates shared without business dependencies."""

from __future__ import annotations

import json
import math
from typing import Any

_MESSAGE_OVERHEAD = 4
SKILLS_MARKER = "\n\n已安装的能力说明："
BREAKDOWN_KEYS = (
    "system", "skills", "tools", "memory", "history", "tool_results", "current",
)


def estimate_tokens(text: str) -> int:
    """Conservative token estimate without a tokenizer.

    CJK characters are ~1 token each on Qwen/OpenAI BPEs; other text is ~4
    characters per token. Overestimating is the safe side for a budget.
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "⺀" <= ch <= "鿿" or "가" <= ch <= "힯" or "＀" <= ch <= "￯")
    return cjk + math.ceil((len(text) - cjk) / 4)


def message_tokens(msg: dict[str, Any]) -> int:
    total = _MESSAGE_OVERHEAD + estimate_tokens(msg.get("content") or "")
    for call in msg.get("tool_calls") or []:
        fn = call.get("function", {})
        total += estimate_tokens(fn.get("name", "")) + estimate_tokens(fn.get("arguments", ""))
    return total


def estimate_prompt_breakdown(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Estimate the model prompt by component without retaining message text."""
    breakdown = {key: 0 for key in BREAKDOWN_KEYS}
    user_indexes = [
        index for index, message in enumerate(messages)
        if message.get("role") == "user"
    ]
    current_start = user_indexes[-1] if user_indexes else len(messages)
    for index, message in enumerate(messages):
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "system" and index == 0 and SKILLS_MARKER in content:
            system, skills = content.split(SKILLS_MARKER, 1)
            breakdown["system"] += message_tokens({"role": "system", "content": system})
            breakdown["skills"] += message_tokens({
                "role": "system", "content": SKILLS_MARKER + skills,
            })
        elif role == "system":
            category = "memory" if _is_memory_context(content) else "system"
            breakdown[category] += message_tokens(message)
        elif role == "tool":
            breakdown["tool_results"] += message_tokens(message)
        elif index >= current_start:
            breakdown["current"] += message_tokens(message)
        else:
            breakdown["history"] += message_tokens(message)
    if tools:
        breakdown["tools"] = sum(
            estimate_tokens(json.dumps(tool, ensure_ascii=False, separators=(",", ":")))
            + _MESSAGE_OVERHEAD
            for tool in tools
        )
    return breakdown


def estimate_prompt_tokens(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> int:
    return sum(estimate_prompt_breakdown(messages, tools).values())


def _is_memory_context(content: str) -> bool:
    return (
        content.startswith("用户长期记忆")
        or content.startswith("当前话题完整块：")
        or content.startswith("相关话题完整块：")
        or content.startswith("其他话题（仅索引）：")
    )
