"""Tool-result row persistence during parallel batches and cancellation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio

from src.agent import events as ev
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import (
    AgentChatRequest,
    _NoopMemoryStore,
    _conversation_payload,
    agent_chat,
)
from src.agent.store import MySQLConversationStore
from src.observability.trace import TurnTraceStore
from src.agent.transcript import TurnRecorder
from src.agent.turns import TURN_REGISTRY
from src.llm import LLMResponse, ToolCall
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus
from tests.agent_fakes import ScriptedLLM, parse_sse

USER = "tool-result-owner"


def _schema(name: str) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        openai_schema=lambda: {
            "type": "function",
            "function": {
                "name": name,
                "parameters": {"type": "object", "properties": {}},
            },
        },
    )


class _BatchHost:
    def __init__(self):
        self.fast_finished = asyncio.Event()
        self.slow_started = asyncio.Event()
        self.slow_cancelled = asyncio.Event()

    def tools_for(self, mount: str):
        if mount != "main":
            return []
        return [_schema("fast__tool"), _schema("slow__tool")]

    def entry(self, name: str):
        return SimpleNamespace(display_name=name, plugin="batch")

    async def call(self, name: str, args: dict, **kwargs):
        if name == "fast__tool":
            self.fast_finished.set()
            artifact = Artifact(
                id="artifact-fast",
                renderer="markdown",
                title="快速结果",
                data={"markdown": "ok"},
                provenance={
                    "plugin": "fast",
                    "tool": "tool",
                    "demo": False,
                    "fallback": False,
                },
            )
            return ToolOutcome(
                ToolStatus.OK,
                "[OK] 快速工具完成 [artifact:artifact-fast 已展示给用户]",
                artifact=artifact,
                duration_ms=5,
                extra={"summary": "快速完成"},
            )
        if name == "slow__tool":
            self.slow_started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                self.slow_cancelled.set()
                raise
        return ToolOutcome(
            ToolStatus.OK,
            "[OK] 慢工具完成",
            extra={"summary": "慢完成"},
        )


class _OrderedHost:
    def tools_for(self, mount: str):
        if mount != "main":
            return []
        return [_schema("p__first"), _schema("p__second")]

    def entry(self, name: str):
        return SimpleNamespace(display_name=name, plugin="ordered")

    async def call(self, name: str, args: dict, **kwargs):
        await asyncio.sleep(0.03 if name == "p__first" else 0.005)
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] {name}",
            duration_ms=3,
            extra={"summary": "ok"},
        )


@pytest_asyncio.fixture(autouse=True)
async def _reset_registry():
    TURN_REGISTRY.clear()
    yield
    TURN_REGISTRY.clear()


async def _call(store: MySQLConversationStore, runner: AgentRunner):
    return await agent_chat(
        AgentChatRequest(message="并行工具"),
        USER,
        store,
        _NoopMemoryStore(),
        runner,
        TurnTraceStore(store.pool),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["stopped", "paused"])
async def test_cancelled_batch_keeps_finished_call_row_and_artifact(trip_pool, reason):
    store = MySQLConversationStore(trip_pool)
    host = _BatchHost()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="fast-call", name="fast__tool", arguments="{}"),
            ToolCall(id="slow-call", name="slow__tool", arguments="{}"),
        ]),
        "这条不应出现",
    ])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=2))
    response = await _call(store, runner)
    iterator = response.body_iterator
    first = parse_sse(await anext(iterator))[0]
    session_id = first[1]["session_id"]
    artifact_seen = asyncio.Event()

    async def collect():
        events = [first]
        async for chunk in iterator:
            parsed = parse_sse(chunk)
            events.extend(parsed)
            if any(
                name == ev.ARTIFACT and data.get("call_id") == "fast-call"
                for name, data in parsed
            ):
                artifact_seen.set()
        return events

    collector = asyncio.create_task(collect())
    await asyncio.wait_for(host.fast_finished.wait(), 2)
    await asyncio.wait_for(host.slow_started.wait(), 2)
    await asyncio.wait_for(artifact_seen.wait(), 2)

    active = TURN_REGISTRY.get(session_id)
    assert active is not None
    TURN_REGISTRY.cancel(active, reason)

    events = await asyncio.wait_for(collector, 2)
    assert events[-1] == (ev.DONE, {"reason": reason})
    assert host.slow_cancelled.is_set()

    raw = await store.get_conversation(USER, session_id)
    tool_rows = [
        row for row in raw["messages"]
        if row["role"] == "tool" and row["tool_calls"].get("call_id") == "fast-call"
    ]
    assert len(tool_rows) == 1
    assert tool_rows[0]["tool_calls"]["artifact_id"] == "artifact-fast"
    assert tool_rows[0]["tool_calls"]["status"] == "OK"

    detail = _conversation_payload(raw)
    steps = [
        (message, step)
        for message in detail["messages"]
        for step in message["tool_steps"]
    ]
    fast = [(message, step) for message, step in steps if step["call_id"] == "fast-call"]
    assert len(fast) == 1
    assert fast[0][0]["role"] == "tool"
    assert fast[0][1]["tool"] == "fast__tool"
    assert fast[0][1]["status"] == "OK"
    assert fast[0][1]["artifact"]["id"] == "artifact-fast"
    assert not any(message["role"] == "artifact" for message in detail["messages"])

    slow = [(message, step) for message, step in steps if step["call_id"] == "slow-call"]
    assert len(slow) == 1
    assert slow[0][0]["role"] == "assistant"
    assert slow[0][1]["status"] == "SKIPPED"


@pytest.mark.asyncio
async def test_completed_parallel_batch_records_rows_in_call_order():
    host = _OrderedHost()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="first-call", name="p__first", arguments="{}"),
            ToolCall(id="second-call", name="p__second", arguments="{}"),
        ]),
        "已完成。",
    ])
    recorder = TurnRecorder()
    runner = AgentRunner(llm, host, AgentConfig(max_steps=2))
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "并行"}],
            recorder,
        )
    ]

    assert events[-1] == (ev.DONE, {"reason": "completed"})
    tool_rows = [row for row in recorder.rows if row["role"] == "tool"]
    assert [row["tool_calls"]["call_id"] for row in tool_rows] == [
        "first-call",
        "second-call",
    ]
    assert recorder.rows[0]["role"] == "assistant"
    sent = llm.calls[1]["messages"]
    assert [
        message["tool_call_id"] for message in sent if message.get("role") == "tool"
    ] == ["first-call", "second-call"]


def test_payload_omits_assistant_step_when_call_has_result_row():
    payload = _conversation_payload({
        "messages": [
            {
                "id": 1,
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "done-call", "name": "p__done", "arguments": "{}"},
                    {
                        "id": "open-call",
                        "name": "p__open",
                        "arguments": "{}",
                        "status": "SKIPPED",
                    },
                ],
            },
            {
                "id": 2,
                "role": "tool",
                "content": "[OK] done",
                "summary": "done",
                "tool_calls": {
                    "call_id": "done-call",
                    "name": "p__done",
                    "args": {},
                    "status": "OK",
                    "duration_ms": 4,
                },
            },
        ],
        "artifacts": [],
    })
    steps = [
        step
        for message in payload["messages"]
        for step in message["tool_steps"]
    ]
    assert [
        (step["call_id"], step["status"]) for step in steps
    ] == [("open-call", "SKIPPED"), ("done-call", "OK")]


@pytest.mark.parametrize(
    ("renderer", "title", "plugin", "tool", "expected_display"),
    [
        ("markdown", "大阪攻略卡片", "guide-search", "search_guides", "大阪攻略卡片"),
        ("poi-list", "成都景点", "poi-search", "search_pois", "景点搜索"),
    ],
)
def test_fallback_artifact_step_uses_producer_and_readable_display(
    renderer, title, plugin, tool, expected_display,
):
    payload = _conversation_payload({
        "messages": [],
        "artifacts": [{
            "id": "orphan-card",
            "tool_call_id": "orphan-call",
            "renderer": renderer,
            "title": title,
            "data": {},
            "provenance": {"plugin": plugin, "tool": tool},
            "turn_index": 1,
        }],
    })
    message = next(row for row in payload["messages"] if row["role"] == "artifact")
    step = message["tool_steps"][0]
    assert step["tool"] == f"{plugin}__{tool}"
    assert step["tool"] != "artifact"
    assert step["display_name"] == expected_display
    assert step["status"] == "OK"
