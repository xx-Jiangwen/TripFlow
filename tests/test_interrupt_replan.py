"""Interrupt, cancellation, database fence, and result provenance acceptance."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest
import pytest_asyncio

from src.agent import events as ev
from src.agent.intent import TurnIntent
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.provenance import constraints_fingerprint
from src.agent.router import (
    AgentChatRequest,
    CancelTurnRequest,
    _NoopMemoryStore,
    _pumped_stream,
    agent_chat,
    cancel_agent_turn,
)
from src.agent.store import MySQLConversationStore, TurnFenced
from src.observability.trace import TurnTrace, TurnTraceStore
from src.agent.transcript import TurnRecorder, assemble_topic_context
from src.agent.turns import TURN_REGISTRY, TurnInProgress
from src.llm import LLMResponse
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus
from src.state import FieldStatus, TravelState, apply_updates
from src.trips.errors import Conflict
from tests.agent_fakes import ScriptedLLM, call, parse_sse


class _Runner:
    """Minimal AgentRunner surface with one scripted event-list per request."""

    def __init__(self, scripts: list[list[tuple[str, dict[str, Any]]]] | None = None):
        self.config = AgentConfig(max_steps=2)
        self.mount = "main"
        self.host = object()
        self.resolver_llm = None
        self.memory_llm = None
        self.history_searcher = None
        self.scripts = scripts or []
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.started_turns: list[int | None] = []

    async def skills_for(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def available_delegates(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def run(
        self,
        _messages: list[dict[str, Any]],
        recorder: TurnRecorder,
        *,
        context: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        self.started.set()
        self.started_turns.append((context or {}).get("turn_index"))
        script = self.scripts.pop(0) if self.scripts else [
            (ev.DONE, {"reason": "completed"}),
        ]
        for event, data in script:
            if event == "WAIT":
                self.started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            if event == "SWALLOW_WAIT":
                self.started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    await self.release.wait()
            if event == ev.TEXT_DELTA:
                recorder.assistant(str(data.get("delta") or ""))
            yield event, data


class _SlowToolHost:
    """Host with one tool that only ends by completing or being cancelled."""

    def __init__(self, *, delay: float = 0.45, mounts: tuple[str, ...] = ("main",)):
        self.delay = delay
        self.mounts = mounts
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.finished = asyncio.Event()

    def tools_for(self, mount: str):
        if mount not in self.mounts:
            return []
        return [SimpleNamespace(
            name="slow__wait",
            openai_schema=lambda: {
                "type": "function",
                "function": {
                    "name": "slow__wait",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        )]

    def entry(self, name: str):
        return SimpleNamespace(display_name="慢工具", plugin="slow")

    async def call(self, name: str, args: dict[str, Any], **kwargs: Any):
        self.started.set()
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        self.finished.set()
        return ToolOutcome(
            ToolStatus.OK,
            "[OK] 慢工具完成",
            extra={"summary": "慢工具完成"},
        )


@pytest_asyncio.fixture(autouse=True)
async def _reset_registry():
    TURN_REGISTRY.clear()
    yield
    TURN_REGISTRY.clear()


async def _response(body: dict[str, Any], store: MySQLConversationStore, runner: _Runner, user: str):
    return await agent_chat(
        AgentChatRequest(**body),
        user,
        store,
        _NoopMemoryStore(),
        runner,
        TurnTraceStore(store.pool),
    )


async def _collect(response: Any) -> list[tuple[str, dict[str, Any]]]:
    raw = []
    source = getattr(response, "body_iterator", response)
    async for item in source:
        raw.append(item)
    return parse_sse("".join(raw))


@pytest.mark.asyncio
async def test_interrupt_registry_fence_and_cancel_acceptance(trip_pool):
    store = MySQLConversationStore(trip_pool)
    runner = _Runner([
        [("WAIT", {})],
        [(ev.ARTIFACT, {
            "id": "new-card",
            "call_id": "new-call",
            "renderer": "poi-list",
            "title": "新结果",
            "data": {"pois": []},
            "provenance": {"plugin": "fake"},
        }), (ev.DONE, {"reason": "completed"})],
    ])
    first = await _response({"message": "成都行程"}, store, runner, "interrupt-owner")
    iterator = first.body_iterator
    first_event = parse_sse(await anext(iterator))[0]
    session_id = first_event[1]["session_id"]
    first_task = asyncio.create_task(_collect(iterator))
    await asyncio.wait_for(runner.started.wait(), 1)

    with pytest.raises(TurnInProgress):
        await _response(
            {"session_id": session_id, "message": "x"},
            store, runner, "interrupt-owner",
        )

    second = await _response(
        {"session_id": session_id, "message": "改去西安", "interrupt": True},
        store, runner, "interrupt-owner",
    )
    old_events = [first_event, *await asyncio.wait_for(first_task, 2)]
    new_events = await _collect(second)
    assert runner.cancelled.is_set()
    assert old_events[-1] == (ev.DONE, {"reason": "interrupted"})
    assert not any(name in {ev.ARTIFACT, ev.TEXT_DELTA} for name, _ in old_events[1:])
    assert new_events[-1] == (ev.DONE, {"reason": "completed"})
    assert runner.started_turns == [1, 2]
    trace_rows = await TurnTraceStore(trip_pool).rows(
        user_id="interrupt-owner", days=1,
    )
    assert [row["outcome"] for row in trace_rows] == ["interrupted", "completed"]

    late = Artifact(
        id="late-after-interrupt", renderer="poi-list", title="late",
        data={"pois": []}, provenance={},
    )
    with pytest.raises(TurnFenced):
        await store.save_artifact(
            "interrupt-owner", session_id, 1, "late", late,
        )
    detail = await store.get_conversation("interrupt-owner", session_id)
    assert not any(card["id"] == "late-after-interrupt" for card in detail["artifacts"])
    timeline = [
        ("turn-1", "slow tool started"),
        ("request-2", "interrupt=true"),
        ("turn-1", old_events[-1][1]["reason"]),
        ("turn-2", new_events[-1][1]["reason"]),
        ("turn-1", "late artifact refused"),
        ("conversation", "no late artifact"),
    ]
    print("INTERRUPT_TIMELINE", timeline)


@pytest.mark.asyncio
async def test_cancel_endpoint_stops_without_disconnect(trip_pool):
    store = MySQLConversationStore(trip_pool)
    runner = _Runner([[("WAIT", {})]])
    response = await _response({"message": "慢任务"}, store, runner, "stop-owner")
    iterator = response.body_iterator
    first_event = parse_sse(await anext(iterator))[0]
    events_task = asyncio.create_task(_collect(iterator))
    await asyncio.wait_for(runner.started.wait(), 1)
    session_id = first_event[1]["session_id"]
    assert session_id
    result = await cancel_agent_turn(
        CancelTurnRequest(session_id=session_id), "stop-owner", store,
    )
    assert result == {"cancelled": True, "turn_index": 1}
    events = [first_event, *await asyncio.wait_for(events_task, 2)]
    assert events[-1] == (ev.DONE, {"reason": "stopped"})
    assert runner.cancelled.is_set()
    trace_rows = await TurnTraceStore(trip_pool).rows(user_id="stop-owner", days=1)
    assert [row["outcome"] for row in trace_rows] == ["stopped"]


@pytest.mark.parametrize(
    ("reason", "done_reason"),
    [
        ("paused", "paused"),
        ("stopped", "stopped"),
        ("superseded", "interrupted"),
    ],
)
@pytest.mark.asyncio
async def test_turn_cancellation_cancels_inflight_tool(
    trip_pool, reason, done_reason,
):
    user = f"tool-cancel-{reason}"
    store = MySQLConversationStore(trip_pool)
    host = _SlowToolHost()
    runner = AgentRunner(
        ScriptedLLM([call("slow__wait", {}, "slow-1"), "这条不应出现"]),
        host,
        AgentConfig(max_steps=2),
    )
    response = await _response({"message": "慢工具"}, store, runner, user)
    iterator = response.body_iterator
    first_event = parse_sse(await anext(iterator))[0]
    session_id = first_event[1]["session_id"]
    collector = asyncio.create_task(_collect(iterator))
    await asyncio.wait_for(host.started.wait(), 2)

    active = TURN_REGISTRY.get(session_id)
    assert active is not None
    TURN_REGISTRY.cancel(active, reason)

    await asyncio.wait_for(host.cancelled.wait(), 0.3)
    old_events = [first_event, *await asyncio.wait_for(collector, 2)]
    assert old_events[-1] == (ev.DONE, {"reason": done_reason})
    assert not host.finished.is_set()

    newer = await _response(
        {"session_id": session_id, "message": "新一轮"},
        store,
        _Runner([[(ev.DONE, {"reason": "completed"})]]),
        user,
    )
    assert (await _collect(newer))[-1] == (ev.DONE, {"reason": "completed"})
    await asyncio.sleep(0.5)
    assert not host.finished.is_set()


@pytest.mark.asyncio
async def test_turn_cancellation_cancels_subagent_inflight_tool(trip_pool):
    user = "subagent-tool-cancel"
    store = MySQLConversationStore(trip_pool)
    host = _SlowToolHost(mounts=("research",))
    runner = AgentRunner(
        ScriptedLLM([
            call("delegate_research", {"task": "查一下慢工具"}, "delegate-1"),
            "这条不应出现",
        ]),
        host,
        AgentConfig(max_steps=2),
        subagent_llms={
            "research": ScriptedLLM([
                call("slow__wait", {}, "child-slow-1"),
                "这条也不应出现",
            ]),
        },
    )
    response = await _response({"message": "查一下"}, store, runner, user)
    iterator = response.body_iterator
    first_event = parse_sse(await anext(iterator))[0]
    session_id = first_event[1]["session_id"]
    collector = asyncio.create_task(_collect(iterator))
    await asyncio.wait_for(host.started.wait(), 2)

    active = TURN_REGISTRY.get(session_id)
    assert active is not None
    TURN_REGISTRY.cancel(active, "stopped")

    await asyncio.wait_for(host.cancelled.wait(), 0.3)
    events = [first_event, *await asyncio.wait_for(collector, 2)]
    assert events[-1] == (ev.DONE, {"reason": "stopped"})
    assert not host.finished.is_set()
    await asyncio.sleep(0.5)
    assert not host.finished.is_set()


@pytest.mark.asyncio
async def test_late_writes_are_fenced_but_interrupted_rows_survive(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "fence-owner"
    old = await store.begin_turn(user, None, "old")
    topic = await store.create_topic(
        user, old.conversation_id, turn_index=old.turn_index,
        title="成都行程", destination="成都",
    )
    new = await store.begin_turn(user, old.conversation_id, "new")
    assert new.turn_index == old.turn_index + 1

    late = Artifact(
        id="late-fenced", renderer="poi-list", title="late",
        data={"pois": []}, provenance={},
    )
    with pytest.raises(TurnFenced):
        await store.save_artifact(
            user, old.conversation_id, old.turn_index, "late", late,
        )
    with pytest.raises(TurnFenced):
        await store.set_pending_confirm(
            user, old.conversation_id,
            {"call_id": "late", "plugin": "p", "tool": "t", "args": {}},
            turn_index=old.turn_index,
        )
    with pytest.raises(TurnFenced):
        await store.apply_topic_state(
            user, old.conversation_id, topic["topic_id"],
            params={"dest": "西安"}, turn_index=old.turn_index, source="old",
        )

    # finish_turn is exempt: an interrupted turn still keeps its own messages.
    await store.finish_turn(
        user, old.conversation_id, old.turn_index,
        [{"role": "assistant", "content": "partial", "tool_calls": None}],
    )
    detail = await store.get_conversation(user, old.conversation_id)
    assert not any(card["id"] == "late-fenced" for card in detail["artifacts"])
    assert any(
        row["turn_index"] == old.turn_index and row["content"] == "partial"
        for row in detail["messages"]
    )


@pytest.mark.asyncio
async def test_provenance_marks_and_refuses_changed_requirements(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "provenance-owner"
    turn = await store.begin_turn(user, None, "成都景点")
    topic = await store.create_topic(
        user, turn.conversation_id, turn_index=turn.turn_index,
        title="成都行程", destination="成都",
    )
    current = await store.current_context(user, turn.conversation_id)
    prop = {
        "trip_id": current["current_trip_id"],
        "state_version": current["state_version"],
        "constraints": constraints_fingerprint("hotel-list", current["travel_state"]),
    }
    itinerary_prop = {
        **prop,
        "constraints": constraints_fingerprint("itinerary", current["travel_state"]),
    }
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "itinerary-call",
        Artifact(
            id="old-itinerary", renderer="itinerary", title="成都行程",
            data={"itinerary": {"title": "成都行程", "days": []}},
            provenance=itinerary_prop,
        ),
    )
    card = Artifact(
        id="old-hotel", renderer="hotel-list", title="成都酒店",
        data={"hotels": [{"name": "武侯祠酒店"}]}, provenance=prop,
    )
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "poi-call", card,
    )
    current = await store.current_context(user, turn.conversation_id)
    assert current["previous_itinerary"]["title"] == "成都行程"
    assert await store.lock_artifact(user, turn.conversation_id, card.id, 0)

    cards = await store.artifact_cards(user, turn.conversation_id)
    assert cards[0]["stale"] is False
    context = assemble_topic_context(
        [],
        system_prompt="system",
        user_message="继续",
        current_topic=None,
        artifact_cards=cards,
        intent=TurnIntent(kind="continue", rewritten="继续"),
    )
    assert "旧需求下的结果" not in context.messages[1]["content"]

    next_turn = await store.begin_turn(user, turn.conversation_id, "改去西安")
    await store.apply_topic_state(
        user, turn.conversation_id, topic["topic_id"],
        params={"dest": "西安"}, turn_index=next_turn.turn_index,
        source="user",
    )
    current = await store.current_context(user, turn.conversation_id)
    assert current["previous_itinerary"] is None
    cards = await store.artifact_cards(user, turn.conversation_id)
    assert cards[0]["stale"] is True
    with pytest.raises(Conflict, match="旧需求"):
        await store.lock_artifact(user, turn.conversation_id, card.id, 0)
    context = assemble_topic_context(
        [],
        system_prompt="system",
        user_message="继续",
        current_topic=None,
        artifact_cards=cards,
        intent=TurnIntent(kind="continue", rewritten="继续"),
    )
    assert "旧需求下的结果" in context.messages[1]["content"]


def test_constraint_fingerprints_ignore_field_metadata_rewrites():
    state = TravelState()
    apply_updates(
        state,
        {
            "dest": "成都", "origin": "杭州", "start_date": "2026-12-20",
            "days": 3, "members": ["成人"], "budget_cny": 6000,
            "interests": ["美食"],
        },
        status=FieldStatus.USER_PROVIDED,
        source="turn one",
        turn=1,
    )
    renderers = ("itinerary", "flight-list", "hotel-list", "poi-list", "other")
    before = {renderer: constraints_fingerprint(renderer, state) for renderer in renderers}

    apply_updates(
        state,
        {"days": 3, "members": ["成人"]},
        status=FieldStatus.USER_PROVIDED,
        source="restated on turn two",
        turn=2,
    )
    assert state.days.updated_turn == 2
    assert state.members.updated_turn == 2
    assert {
        renderer: constraints_fingerprint(renderer, state) for renderer in renderers
    } == before


@pytest.mark.asyncio
async def test_poi_card_is_stale_after_destination_change_and_unmarked_is_rejected(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "poi-provenance-owner"
    turn = await store.begin_turn(user, None, "成都景点")
    topic = await store.create_topic(
        user, turn.conversation_id, turn_index=turn.turn_index,
        title="成都行程", destination="成都",
    )
    current = await store.current_context(user, turn.conversation_id)
    unmarked = Artifact(
        id="unmarked-poi", renderer="poi-list", title="无需求标记",
        data={"pois": [{"name": "武侯祠"}]}, provenance={},
    )
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "unmarked", unmarked,
    )
    with pytest.raises(Conflict, match="缺少需求标记"):
        await store.lock_artifact(user, turn.conversation_id, unmarked.id, 0)

    poi = Artifact(
        id="chengdu-poi", renderer="poi-list", title="成都景点",
        data={"pois": [{"name": "武侯祠"}]},
        provenance={
            "trip_id": current["current_trip_id"],
            "state_version": current["state_version"],
            "constraints": constraints_fingerprint("poi-list", current["travel_state"]),
        },
    )
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "poi", poi,
    )
    next_turn = await store.begin_turn(user, turn.conversation_id, "改去西安")
    await store.apply_topic_state(
        user, turn.conversation_id, topic["topic_id"],
        params={"dest": "西安"}, turn_index=next_turn.turn_index, source="user",
    )
    cards = await store.artifact_cards(user, turn.conversation_id)
    assert next(card for card in cards if card["id"] == poi.id)["stale"] is True
    with pytest.raises(Conflict, match="旧需求"):
        await store.lock_artifact(user, turn.conversation_id, poi.id, 0)


class _QueuedResolverLLM:
    def __init__(self):
        self.started = asyncio.Event()
        self.calls = 0

    async def chat_messages(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await asyncio.sleep(60)
        return LLMResponse(content=json.dumps({
            "intent": "continue",
            "topic_target": "current",
            "rewritten": "改去西安",
            "patches": [],
            "clarification": None,
            "evidence": [],
            "guide_queries": [],
            "related": [],
            "needs_history": False,
            "confidence": 0.99,
        }, ensure_ascii=False))


@pytest.mark.asyncio
async def test_interrupt_cancels_resolver_before_stream(trip_pool):
    store = MySQLConversationStore(trip_pool)
    resolver_llm = _QueuedResolverLLM()
    runner = _Runner([[(ev.DONE, {"reason": "completed"})]])
    runner.resolver_llm = resolver_llm

    first_task = asyncio.create_task(
        _response({"message": "先去成都"}, store, runner, "resolver-interrupt")
    )
    await asyncio.wait_for(resolver_llm.started.wait(), 1)
    session_id = next(iter(TURN_REGISTRY._turns))
    second = await _response(
        {"session_id": session_id, "message": "改去西安", "interrupt": True},
        store, runner, "resolver-interrupt",
    )
    first = await asyncio.wait_for(first_task, 2)
    old_events = await _collect(first)
    new_events = await _collect(second)
    assert old_events[-1] == (ev.DONE, {"reason": "interrupted"})
    assert [name for name, _ in old_events].count(ev.DONE) == 1
    assert new_events[-1] == (ev.DONE, {"reason": "completed"})
    assert resolver_llm.calls == 2


@pytest.mark.asyncio
async def test_cancellation_swallowing_tool_cannot_write_after_next_turn(
    trip_pool, monkeypatch,
):
    from src.agent import turn_service

    monkeypatch.setattr(turn_service, "_INTERRUPT_WAIT_S", 0.1)
    store = MySQLConversationStore(trip_pool)
    runner = _Runner([
        [("SWALLOW_WAIT", {}), (ev.ARTIFACT, {
            "id": "straggler-card", "call_id": "straggler", "renderer": "poi-list",
            "title": "stale", "data": {"pois": []}, "provenance": {},
        }), (ev.DONE, {"reason": "completed"})],
        [(ev.DONE, {"reason": "completed"})],
    ])
    first = await _response({"message": "慢工具"}, store, runner, "straggler-owner")
    iterator = first.body_iterator
    first_event = parse_sse(await anext(iterator))[0]
    session_id = first_event[1]["session_id"]
    first_collect = asyncio.create_task(_collect(iterator))
    await asyncio.wait_for(runner.started.wait(), 1)

    second = await _response(
        {"session_id": session_id, "message": "新需求", "interrupt": True},
        store, runner, "straggler-owner",
    )
    new_events = await _collect(second)
    assert new_events[-1] == (ev.DONE, {"reason": "completed"})
    runner.release.set()
    old_events = [first_event, *await asyncio.wait_for(first_collect, 2)]
    assert runner.cancelled.is_set()
    assert old_events[-1] == (ev.DONE, {"reason": "interrupted"})
    detail = await store.get_conversation("straggler-owner", session_id)
    assert not any(card["id"] == "straggler-card" for card in detail["artifacts"])


@pytest.mark.asyncio
async def test_pump_cancel_with_full_queue_persists_and_terminates(
    trip_pool, monkeypatch,
):
    from src.agent import router as agent_router

    monkeypatch.setattr(agent_router, "_PUMP_QUEUE_SIZE", 1)
    store = MySQLConversationStore(trip_pool)
    user = "full-queue-pump"
    runner = _Runner([[
        (ev.TEXT_DELTA, {"agent": "main", "delta": f"chunk-{index};"})
        for index in range(20)
    ]])
    response = await _response({"message": "慢读者"}, store, runner, user)
    iterator = response.body_iterator
    first_event = parse_sse(await anext(iterator))[0]
    session_id = first_event[1]["session_id"]
    await asyncio.wait_for(runner.started.wait(), 1)
    await asyncio.sleep(0.01)

    active = TURN_REGISTRY.get(session_id)
    assert active is not None
    TURN_REGISTRY.cancel(active, "superseded")

    async def read_slowly():
        items = []
        async for item in iterator:
            items.append(item)
            await asyncio.sleep(0.005)
        return parse_sse("".join(items))

    rest = await asyncio.wait_for(read_slowly(), 2)
    events = [first_event, *rest]
    assert events[-1] == (ev.DONE, {"reason": "interrupted"})
    detail = await store.get_conversation(user, session_id)
    assistant_text = "".join(
        row["content"] or "" for row in detail["messages"] if row["role"] == "assistant"
    )
    assert "chunk-" in assistant_text
    traces = await TurnTraceStore(trip_pool).rows(user_id=user, days=1)
    assert [row["outcome"] for row in traces] == ["interrupted"]


@pytest.mark.asyncio
async def test_pump_cancelled_before_first_step_still_writes_trace(trip_pool):
    started = asyncio.Event()

    async def source():
        started.set()
        yield ev.sse(ev.TEXT_DELTA, {"agent": "main", "delta": "unreachable"})

    turn = TURN_REGISTRY.open("prestart-conversation")
    turn.turn_index = 1
    trace = TurnTrace("prestart-trace-owner", "message")
    trace.bind_turn("prestart-conversation", 1)
    response = _pumped_stream(
        source(), turn, trace, TurnTraceStore(trip_pool),
    )
    TURN_REGISTRY.cancel(turn, "superseded")

    events = await asyncio.wait_for(_collect(response), 2)
    assert not started.is_set()
    assert events == [(ev.DONE, {"reason": "interrupted"})]
    traces = await TurnTraceStore(trip_pool).rows(
        user_id="prestart-trace-owner", days=1,
    )
    assert [row["outcome"] for row in traces] == ["interrupted"]


@pytest.mark.asyncio
async def test_cancelled_paused_stream_uses_shared_persistence(
    trip_pool, monkeypatch,
):
    from src.agent.intent import Ambiguity
    from src.agent.resolver import TurnResolution
    from src.agent.turn_service import TurnResolver

    async def paused(_self, *_args, **_kwargs):
        return TurnResolution(
            intent=TurnIntent(
                kind="new_topic",
                rewritten="杭州还是东京",
                confidence=0.4,
                source="fallback",
                ambiguity=Ambiguity(question="去哪里？", options=["杭州", "东京"]),
            ),
            topic=None,
            topics=[],
            paused=True,
        )

    monkeypatch.setattr(TurnResolver, "resolve", paused)
    from src.agent import router as agent_router

    monkeypatch.setattr(agent_router, "_PUMP_QUEUE_SIZE", 1)
    store = MySQLConversationStore(trip_pool)
    runner = _Runner()
    runner.resolver_llm = ScriptedLLM([])
    response = await _response(
        {"message": "杭州还是东京"}, store, runner, "paused-cancel-owner",
    )
    turn = next(iter(TURN_REGISTRY._turns.values()))
    TURN_REGISTRY.cancel(turn, "stopped")
    events = await asyncio.wait_for(_collect(response), 2)
    assert events[-1] == (ev.DONE, {"reason": "stopped"})
    traces = await TurnTraceStore(trip_pool).rows(
        user_id="paused-cancel-owner", days=1,
    )
    assert [row["outcome"] for row in traces] == ["stopped"]
