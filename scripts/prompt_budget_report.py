#!/usr/bin/env python3
"""Compare the old history-only estimate with the whole-prompt guardrail.

This report is fully offline: it loads builtin plugin metadata, constructs the
main agent's system prompt and tool schemas, and never constructs an LLM.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent.loop import (  # noqa: E402
    AgentConfig,
    AgentRunner,
    build_system_prompt,
    fit_prompt_to_budget,
)
from src.agent.transcript import (  # noqa: E402
    estimate_prompt_breakdown,
    estimate_prompt_tokens,
    message_tokens,
    rows_to_messages,
)
from src.plugin_host.registry import PluginRegistry  # noqa: E402
from src.plugin_host.runtime import PluginHost  # noqa: E402

HISTORY_SIZES = (0, 5, 10, 20, 40)


def _repeat_to_width(seed: str, width: int) -> str:
    return (seed * ((width // len(seed)) + 1))[:width]


def _synthetic_turn(turn_index: int) -> list[dict[str, Any]]:
    call_id = f"call_{turn_index}"
    return [
        {
            "turn_index": turn_index, "seq": 0, "role": "user",
            "content": _repeat_to_width("旅行计划与交通住宿景点安排", 60),
            "tool_calls": None,
        },
        {
            "turn_index": turn_index, "seq": 1, "role": "assistant",
            "content": _repeat_to_width("建议从容安排并核对价格时刻", 200),
            "tool_calls": [{
                "id": call_id, "name": "demo__lookup", "arguments": "{}",
            }],
        },
        {
            "turn_index": turn_index, "seq": 2, "role": "tool",
            "content": _repeat_to_width("工具返回景点交通与住宿结果", 300),
            "tool_calls": {
                "call_id": call_id, "name": "demo__lookup", "status": "OK",
            },
        },
    ]


def _history_messages(turn_count: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index in range(1, turn_count + 1):
        result.extend(rows_to_messages(_synthetic_turn(index)))
    return result


def _old_estimate(
    fixed_messages: list[dict[str, Any]],
    schemas: list[dict[str, Any]],
    turn_count: int,
    context_budget_tokens: int,
) -> int:
    """5da8620 rule: cap only history, whole turns newest-first."""
    turns = [
        rows_to_messages(_synthetic_turn(index))
        for index in range(1, turn_count + 1)
    ]
    kept: list[dict[str, Any]] = []
    used = 0
    for turn in reversed(turns):
        cost = sum(message_tokens(message) for message in turn)
        if used + cost > context_budget_tokens:
            break
        kept.extend(turn)
        used += cost
    return estimate_prompt_tokens(fixed_messages, schemas) + sum(
        message_tokens(message) for message in kept
    )


async def _main_agent_parts() -> tuple[AgentConfig, str, list[Any]]:
    config = AgentConfig.load("main")
    registry = await PluginRegistry().load()
    host = PluginHost(registry)
    runner = AgentRunner(None, host, config)
    skills = await runner.skills_for("main")
    delegated = []
    for spec in await runner.available_delegates():
        description = AgentConfig.load(spec.target).description or spec.description
        skill_descriptions = [
            skill_description
            for _, skill_description, _ in registry.skills_for(spec.target)
        ]
        if skill_descriptions:
            description += "；可用能力：" + "；".join(skill_descriptions)
        delegated.append((spec.name, description))
    system_prompt = build_system_prompt(skills, delegated)
    tools = await runner._tools_for("main", include_artifact_get=False)
    return config, system_prompt, tools


async def run() -> None:
    config, system_prompt, tool_entries = await _main_agent_parts()
    schemas = [
        entry.openai_schema() if hasattr(entry, "openai_schema") else entry
        for entry in tool_entries
    ]
    fixed_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": _repeat_to_width("本轮旅行问题", 60)},
        {"role": "system", "content": "TurnIntent：continue"},
    ]

    print(
        f"Main agent budget: whole-prompt={config.prompt_budget_tokens}, "
        f"history-cap={config.context_budget_tokens}, tools={len(schemas)}"
    )
    breakdown = estimate_prompt_breakdown(fixed_messages, schemas)
    print(
        "Fixed prompt breakdown: "
        + ", ".join(f"{key}={value}" for key, value in breakdown.items())
    )
    print()
    print("| history turns | old estimate | new estimate | evicted |")
    print("| ---: | ---: | ---: | :--- |")
    for turn_count in HISTORY_SIZES:
        history = _history_messages(turn_count)
        old = _old_estimate(
            fixed_messages, schemas, turn_count, config.context_budget_tokens,
        )
        messages = [
            fixed_messages[0],
            *history,
            *fixed_messages[1:],
        ]
        fit = fit_prompt_to_budget(
            messages,
            tool_entries,
            prompt_budget_tokens=config.prompt_budget_tokens,
            context_budget_tokens=config.context_budget_tokens,
            history_message_count=1 + len(history),
        )
        new = estimate_prompt_tokens(fit.messages, fit.schemas)
        prefix_count = 0
        while (
            prefix_count < len(fit.messages)
            and fit.messages[prefix_count].get("role") == "system"
        ):
            prefix_count += 1
        retained_history = max(0, fit.history_message_count - prefix_count)
        evicted = retained_history < len(history) or bool(fit.dropped_tools)
        print(f"| {turn_count} | {old} | {new} | {'yes' if evicted else 'no'} |")


if __name__ == "__main__":
    asyncio.run(run())
