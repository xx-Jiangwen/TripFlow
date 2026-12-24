"""Token governance acceptance: attribution and prompt fitting."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.metrics_report import format_report
from src.agent.loop import (
    build_system_prompt,
    fit_prompt_to_budget,
)
from src.observability.trace import (
    TurnTrace,
    aggregate_traces,
    use_model_purpose,
    use_trace,
)
from src.agent.transcript import (
    SKILLS_MARKER,
    estimate_prompt_breakdown,
    estimate_prompt_tokens,
)


def _tool(name: str, *, idempotent: bool = False, confirm: bool = False) -> Any:
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": "optional tool " * 120,
            "parameters": {"type": "object", "properties": {}},
        },
    }
    return SimpleNamespace(
        name=name,
        spec=SimpleNamespace(idempotent=idempotent, confirm=confirm),
        openai_schema=lambda: schema,
    )


def test_purpose_breakdown_cache_and_report_aggregation():
    trace = TurnTrace("purpose-user", "message")
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        prompt_tokens_details=SimpleNamespace(cached_tokens=40),
    )
    breakdown = {
        "system": 10, "skills": 20, "tools": 30, "memory": 5,
        "history": 25, "tool_results": 7, "current": 3,
    }
    with use_trace(trace):
        trace.record_llm("fake", 1, usage, prompt_breakdown=breakdown)
        with use_model_purpose("resolver"):
            trace.record_llm("fake", 1, usage, prompt_breakdown=breakdown)
    summary = aggregate_traces([trace.summarize()])

    assert summary["tokens_by_purpose"] == {
        "main": {"calls": 1, "total_tokens": 120},
        "resolver": {"calls": 1, "total_tokens": 120},
    }
    assert summary["prompt_breakdown_average"]["skills"] == 40
    assert summary["prompt_breakdown_average"]["current"] == 6
    span = trace.summarize()["spans"][0]
    assert span["purpose"] == "main" and span["cached_tokens"] == 40
    report = format_report(summary, days=1, user="purpose-user")
    assert "Tokens by purpose:" in report and "resolver: calls=1" in report
    assert "Prompt breakdown average per turn:" in report


def test_skill_body_is_attributed_separately_from_system_prompt():
    skill_body = "这是仅属于插件技能的长篇说明，用于验证技能 token 归因。" * 8
    prompt = build_system_prompt([
        ("示例技能", "适合处理测试场景", skill_body),
    ], preloaded=("示例技能",))
    breakdown = estimate_prompt_breakdown([{"role": "system", "content": prompt}])

    system_part, skills_part = prompt.split(SKILLS_MARKER, 1)
    assert skill_body in skills_part
    assert skill_body not in system_part
    assert breakdown["skills"] > 0
    assert breakdown["system"] > 0


def test_removed_per_turn_cap_is_not_a_supported_turn_outcome():
    trace = TurnTrace("outcome-user", "message")

    with pytest.raises(ValueError):
        trace.set_outcome("token_" + "budget")


def test_prompt_fitting_evicts_in_order_and_keeps_newest_turn(caplog):
    other = "其他话题（仅索引）：\n" + ("其他话题索引 " * 300)
    related = "相关话题完整块：\n" + ("相关话题内容 " * 300)
    messages = [
        {"role": "system", "content": "SYSTEM " + ("规则 " * 300)},
        {"role": "system", "content": f"当前话题完整块：\n{related}\n{other}"},
        {"role": "system", "content": "用户长期记忆\n" + ("偏好 " * 900)},
    ]
    for index in range(12):
        messages.extend([
            {"role": "user", "content": f"OLD-{index} " + ("历史 " * 500)},
            {"role": "assistant", "content": "旧回答 " * 300},
        ])
    history_count = len(messages)
    messages.extend([
        {"role": "user", "content": "NEWEST-TURN"},
        {"role": "system", "content": "TurnIntent: continue"},
    ])
    tools = [
        *[_tool(f"idem_{index}", idempotent=True) for index in range(5)],
        *[_tool(f"regular_{index}") for index in range(5)],
        _tool("write_tool", confirm=True),
    ]

    with caplog.at_level(logging.DEBUG, logger="tripflow"):
        fit = fit_prompt_to_budget(
            messages,
            tools,
            prompt_budget_tokens=7000,
            context_budget_tokens=6000,
            history_message_count=history_count,
        )

    assert estimate_prompt_tokens(fit.messages, fit.schemas) <= 7000
    assert any(message.get("content") == "NEWEST-TURN" for message in fit.messages)
    assert any(_schema_name(schema) == "write_tool" for schema in fit.schemas)
    assert fit.dropped_tools[0].startswith("idem_")
    first_regular = next(
        (index for index, name in enumerate(fit.dropped_tools)
         if name.startswith("regular_")),
        len(fit.dropped_tools),
    )
    assert all(name.startswith("idem_") for name in fit.dropped_tools[:first_regular])
    logs = [record.getMessage() for record in caplog.records]
    stages = [
        next(index for index, text in enumerate(logs) if marker in text)
        for marker in (
            "evicted other-topic index",
            "evicted related topic block",
            "halved memory context",
            "evicted optional tool",
        )
    ]
    assert stages == sorted(stages)


def _schema_name(schema: dict[str, Any]) -> str:
    return str(schema.get("function", {}).get("name") or "")
