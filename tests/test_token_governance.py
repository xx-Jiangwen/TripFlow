"""Token governance acceptance: attribution, prompt fitting and the hard cap."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio

from scripts.metrics_report import format_report
from src.agent.loop import (
    AgentConfig,
    AgentRunner,
    build_system_prompt,
    fit_prompt_to_budget,
)
from src.agent.router import get_agent_runner
from src.agent.trace import (
    TurnTrace,
    aggregate_traces,
    use_model_purpose,
    use_trace,
)
from src.agent.transcript import (
    SKILLS_MARKER,
    TurnRecorder,
    estimate_prompt_breakdown,
    estimate_prompt_tokens,
)
from src.api import app
from src.llm import LLMResponse, ToolCall
from src.plugin_host.outcome import ToolOutcome, ToolStatus
from tests.agent_fakes import parse_sse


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
    ])
    breakdown = estimate_prompt_breakdown([{"role": "system", "content": prompt}])

    system_part, skills_part = prompt.split(SKILLS_MARKER, 1)
    assert skill_body in skills_part
    assert skill_body not in system_part
    assert breakdown["skills"] > 0
    assert breakdown["system"] > 0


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


class _UsageLLM:
    def __init__(self):
        self.calls: list[list[dict[str, Any]] | None] = []

    async def chat_messages(self, messages, tools=None, **kwargs):
        self.calls.append(tools)
        if len(self.calls) == 1:
            return LLMResponse(
                tool_calls=[ToolCall(id="c1", name="p__read", arguments="{}")],
                prompt_tokens=39000,
                completion_tokens=1000,
                total_tokens=40000,
            )
        return LLMResponse(content="已达到本轮预算，这是最终回答。")


class _CapHost:
    def tools_for(self, _mount):
        entry = _tool("p__read")
        entry.openai_schema = lambda: {
            "type": "function",
            "function": {
                "name": "p__read",
                "description": "read",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        return [entry]

    def entry(self, name):
        return SimpleNamespace(plugin="p", display_name=name)

    async def call(self, name, _args, *, mount, artifact_id=None):
        return ToolOutcome(ToolStatus.OK, f"{name} result", extra={"summary": "ok"})


@pytest_asyncio.fixture
async def token_api_db(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides.clear()
    try:
        yield trip_pool
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_cap_forces_tool_free_final_answer_and_one_trace_row(token_api_db):
    llm = _UsageLLM()
    runner = AgentRunner(
        llm,
        _CapHost(),
        AgentConfig(max_tokens_per_turn=40000, max_steps=6),
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "X-User-Id": "token-cap-user",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers=headers, json={"message": "读取并回答"},
        )
        metrics = await client.get("/api/agent/metrics?days=1", headers=headers)

    assert response.status_code == 200
    assert parse_sse(response.text)[-1] == ("done", {"reason": "token_budget"})
    assert llm.calls[0] is not None and llm.calls[1] is None
    assert metrics.status_code == 200
    assert "tokens_by_purpose" in metrics.json()
    assert "prompt_breakdown_average" in metrics.json()
    async with token_api_db.acquire() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT outcome FROM agent_turn_traces WHERE user_id=%s",
                ("token-cap-user",),
            )
            rows = await cursor.fetchall()
        await connection.commit()
    assert rows == [{"outcome": "token_budget"}]
