"""Deadline enforcement and artifact recovery regressions."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from src.agent import events as ev
from src.agent.loop import AgentConfig, AgentRunner, AgentConfig as LoopConfig
from src.agent.router import get_agent_runner
from src.agent.store import MySQLConversationStore
from src.observability.trace import TurnTrace, use_trace
from src.agent.transcript import TurnRecorder
from src.api import app
from src.llm import LLMResponse, ToolCall
from src.models import DayPlan, Itinerary
from src.state.trip_state import TripState
from src.orchestrator import Orchestrator
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, call, parse_sse
from tests.test_agent_host import FakeHost

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


def test_deadline_config_and_planner_thinking_flag():
    assert LoopConfig.load("main").turn_deadline_s == 420
    assert LoopConfig.load("trip_planner").turn_deadline_s == 420
    assert LoopConfig.load("trip_planner").disable_thinking is True
    assert LoopConfig.load("transport").turn_deadline_s == 120
    assert LoopConfig.load("research").turn_deadline_s == 120


@pytest.mark.asyncio
async def test_disable_thinking_reaches_every_planner_llm_method(monkeypatch):
    from src.llm import LLM

    calls = []

    class Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("stream"):
                async def stream():
                    yield SimpleNamespace(
                        choices=[SimpleNamespace(
                            delta=SimpleNamespace(content="ok", tool_calls=None),
                        )],
                        usage=None,
                    )
                return stream()
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(
                    content="ok", tool_calls=None,
                ))],
                usage=None,
            )

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    llm = LLM(disable_thinking=True)
    llm._openai_client = lambda: SimpleNamespace(
        chat=SimpleNamespace(completions=Completions())
    )
    await llm.chat("s", "u")
    await llm.chat_json("s", "u")
    await llm.chat_with_tools("s", "u")
    await llm.chat_messages([{"role": "user", "content": "u"}])
    assert "".join([part async for part in llm.chat_stream("s", "u")]) == "ok"
    assert len(calls) == 5
    assert all(call["extra_body"]["enable_thinking"] is False for call in calls)


@pytest.mark.asyncio
async def test_orchestrator_propagates_planner_thinking_flag_to_graph_state():
    class CapturingGraph:
        def __init__(self):
            self.initial = None

        async def ainvoke(self, initial):
            self.initial = initial
            return initial.model_dump()

    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.disable_thinking = True
    orchestrator.graph = CapturingGraph()
    await orchestrator.run("成都3天")
    assert orchestrator.graph.initial.disable_thinking is True


@pytest.mark.asyncio
async def test_slow_planner_cancels_at_deadline_and_trace_records_deadline():
    class SlowPlanner:
        cancelled = False

        async def run(self, query, **kwargs):
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            raise AssertionError("slow planner should have been cancelled")

    planner = SlowPlanner()
    runner = AgentRunner(
        ScriptedLLM([
            call("delegate_trip_planner", {"request": "成都3天"}, "plan-1"),
            "这条晚到文本不应出现",
        ]),
        FakeHost(),
        AgentConfig(turn_deadline_s=0.15, max_steps=2),
        orchestrator_factory=lambda: planner,
    )
    trace = TurnTrace("deadline-user", "message")
    started = time.monotonic()
    with use_trace(trace):
        events = [
            item async for item in runner.run(
                [{"role": "user", "content": "成都3天"}], TurnRecorder(),
                context={"user_id": "deadline-user", "conversation_id": "c1"},
            )
        ]
    elapsed = time.monotonic() - started
    done = dict(events)["done"]
    trace.set_outcome_from_reason(done["reason"])

    assert elapsed < 0.8
    assert planner.cancelled is True
    assert events[-1] == ("done", {"reason": "deadline"})
    assert not [data for name, data in events if name == ev.ARTIFACT]
    assert not [
        data for name, data in events
        if name == ev.TEXT_DELTA and "晚到文本" in str(data.get("delta"))
    ]
    result = next(data for name, data in events if name == ev.TOOL_RESULT)
    assert result["status"] == "TIMEOUT"
    assert trace.summarize()["outcome"] == "deadline"


@pytest.mark.asyncio
async def test_router_persists_deadline_trace_for_cancelled_planner(api_db):
    class SlowPlanner:
        async def run(self, query, **kwargs):
            await asyncio.sleep(5)

    runner = AgentRunner(
        ScriptedLLM([
            call("delegate_trip_planner", {"request": "成都3天"}, "plan-deadline"),
            "不应出现",
        ]),
        PluginHost(await PluginRegistry().load()),
        AgentConfig(turn_deadline_s=0.15, max_steps=2),
        orchestrator_factory=lambda: SlowPlanner(),
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    user = "router-deadline-trace"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat",
            headers={**HEADERS, "X-User-Id": user},
            json={"message": "成都3天"},
        )
    assert parse_sse(response.text)[-1] == ("done", {"reason": "deadline"})
    async with api_db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT outcome, error_code FROM agent_turn_traces WHERE user_id=%s",
                (user,),
            )
            rows = list(await cur.fetchall())
        await conn.commit()
    assert len(rows) == 1
    assert rows[0]["outcome"] == "deadline"


@pytest.mark.asyncio
async def test_planner_inside_deadline_completes():
    class FastPlanner:
        async def run(self, query, **kwargs):
            await asyncio.sleep(0.03)
            return TripState(
                request_id=kwargs["request_id"],
                raw_query=query,
                itinerary=Itinerary(
                    title="成都一日",
                    days=[DayPlan(day_index=1, theme="历史文化")],
                    status="ok",
                ),
            )

    trace = TurnTrace("fast-user", "message")
    runner = AgentRunner(
        ScriptedLLM([
            call("delegate_trip_planner", {"request": "成都1天"}, "plan-1"),
            "行程已生成。",
        ]),
        FakeHost(),
        AgentConfig(turn_deadline_s=1.0, max_steps=2),
        orchestrator_factory=lambda: FastPlanner(),
    )
    with use_trace(trace):
        events = [
            item async for item in runner.run(
                [{"role": "user", "content": "成都1天"}], TurnRecorder(),
                context={"user_id": "fast-user", "conversation_id": "c2"},
            )
        ]
    trace.set_outcome_from_reason(dict(events)["done"]["reason"])
    assert events[-1] == ("done", {"reason": "completed"})
    assert any(name == ev.ARTIFACT for name, _ in events)
    assert trace.summarize()["outcome"] == "completed"
    result = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "plan-1"
    )
    assert result["status"] == "OK"
    assert result["duration_ms"] > 0


@pytest.mark.asyncio
async def test_planner_exception_outcome_reports_elapsed_duration():
    class BrokenPlanner:
        async def run(self, query, **kwargs):
            await asyncio.sleep(0.02)
            raise RuntimeError("planner failed")

    runner = AgentRunner(
        ScriptedLLM([
            call("delegate_trip_planner", {"request": "成都1天"}, "plan-error"),
            "行程规划失败。",
        ]),
        FakeHost(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: BrokenPlanner(),
    )
    events = [
        item async for item in runner.run(
            [{"role": "user", "content": "成都1天"}], TurnRecorder(),
            context={"user_id": "planner-error", "conversation_id": "c3"},
        )
    ]
    result = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "plan-error"
    )
    assert result["status"] == "ERROR"
    assert result["duration_ms"] > 0


@pytest.mark.asyncio
async def test_ordinary_tool_is_cancelled_at_turn_deadline():
    class SlowHost(FakeHost):
        cancelled = False

        async def call(self, name, args, **kwargs):
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            raise AssertionError("slow tool should have been cancelled")

    host = SlowHost()
    runner = AgentRunner(
        ScriptedLLM([call("p__t0", {}, "slow-1"), "不应出现"]),
        host, AgentConfig(turn_deadline_s=0.12, max_steps=2),
    )
    events = [
        item async for item in runner.run(
            [{"role": "user", "content": "查询"}], TurnRecorder(),
            context={"user_id": "u", "conversation_id": "c"},
        )
    ]
    assert host.cancelled is True
    assert events[-1] == ("done", {"reason": "deadline"})
    result = next(data for name, data in events if name == ev.TOOL_RESULT)
    assert result["status"] == "TIMEOUT" and result["error_code"] == "turn_timeout"


@pytest_asyncio.fixture
async def api_db(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides.clear()
    try:
        yield trip_pool
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_subagent_artifact_id_is_fetchable_in_same_turn(api_db, monkeypatch):
    from src.models import AttractionResult
    from src.providers import osm_provider

    async def fake_search(self, city, interests=None):
        return [AttractionResult(
            name="武侯祠", category="历史文化", rating=4.8,
            duration_min=90, lat=30.646, lng=104.047,
        )]

    monkeypatch.setattr(osm_provider.OsmOverpassProvider, "search_attractions", fake_search)
    registry = await PluginRegistry().load()
    store = MySQLConversationStore(api_db)
    parent = ScriptedLLM([
        call("delegate_research", {"task": "成都历史文化景点", "context": {}}, "research-1"),
        _artifact_get_from_delegate,
        "已读取景点卡片。",
    ])
    child = ScriptedLLM([
        call("poi_search__search_pois", {"city": "成都", "interests": ["历史文化"]}, "poi-1"),
        json.dumps({
            "status": "OK", "summary": "找到武侯祠", "artifacts": [], "issues": [],
        }, ensure_ascii=False),
    ])
    runner = AgentRunner(
        parent, PluginHost(registry), AgentConfig(max_steps=4, turn_deadline_s=3),
        subagent_llms={"research": child},
        artifact_getter=store.get_artifact_for_conversation,
        artifact_lister=store.artifact_cards,
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat",
            headers={**HEADERS, "X-User-Id": "same-turn-artifact"},
            json={"message": "查成都历史文化景点"},
        )
    assert response.status_code == 200
    events = parse_sse(response.text)
    artifact = dict(events)["artifact"]
    get_result = next(
        data for name, data in events
        if name == "tool_result" and data.get("call_id", "").startswith("get-card")
    )
    assert get_result["status"] == "OK"
    assert any(
        name == "artifact" and data.get("id") == artifact["id"]
        for name, data in events
    )


async def _artifact_get_from_delegate(messages, _tools):
    for message in reversed(messages):
        if message.get("role") != "tool":
            continue
        content = str(message.get("content") or "")
        if not content.startswith("[DELEGATE]"):
            continue
        report = json.loads(content[len("[DELEGATE] "):])
        artifact_id = report["artifacts"][0]
        return LLMResponse(tool_calls=[ToolCall(
            id="get-card", name="artifact_get",
            arguments=json.dumps({"id": artifact_id}),
        )])
    raise AssertionError("delegate report did not contain an artifact id")
