"""Backend pause / insert / resume contracts and planner checkpoints."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest
import pytest_asyncio
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import StateGraph

from src.agent import events as ev
from src.agent.intent import TurnIntent
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import (
    AgentChatRequest,
    CancelTurnRequest,
    _NoopMemoryStore,
    _conversation_payload,
    agent_chat,
    cancel_agent_turn,
)
from src.agent.store import MySQLConversationStore
from src.observability.trace import TurnTrace, TurnTraceStore, use_trace
from src.agent.transcript import TurnRecorder
from src.agent.turns import (
    TURN_REGISTRY,
    TaskAlreadySuspended,
    TaskConflict,
)
from src.models import DayPlan, Itinerary
from src.state.trip_state import TripState
from src.orchestrator import Orchestrator, PlannerCheckpointMissing
from src.state import TravelState
from src.trips.errors import NotFound
from tests.agent_fakes import ScriptedLLM, call, parse_sse

USER = "pause-owner"


class _Runner:
    def __init__(self, scripts: list[list[tuple[str, dict[str, Any]]]] | None = None):
        self.config = AgentConfig(max_steps=2)
        self.host = SimpleNamespace()
        self.mount = "main"
        self.resolver_llm = None
        self.memory_llm = None
        self.history_searcher = None
        self.scripts = scripts or []
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.messages_seen: list[list[dict[str, Any]]] = []
        self.contexts: list[dict[str, Any]] = []

    async def skills_for(self, *_args, **_kwargs):
        return []

    async def available_delegates(self, *_args, **_kwargs):
        return []

    async def run(self, messages, recorder, *, context=None, **_kwargs) -> AsyncIterator:
        self.messages_seen.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        self.contexts.append(dict(context or {}))
        script = self.scripts.pop(0) if self.scripts else [(ev.DONE, {"reason": "completed"})]
        for event, data in script:
            if event == "WAIT":
                self.started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            if event == ev.TEXT_DELTA:
                recorder.assistant(str(data.get("delta") or ""))
            yield event, data


class _PendingToolRunner(_Runner):
    async def run(self, messages, recorder, *, context=None, **_kwargs) -> AsyncIterator:
        self.messages_seen.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        self.contexts.append(dict(context or {}))
        recorder.assistant("", [{
            "id": "pending-call",
            "name": "slow__tool",
            "arguments": "{}",
        }])
        recorder.child_tool_call(
            call_id="pending-call:child",
            parent_call_id="pending-call",
            name="child__tool",
            display_name="子工具",
            args_preview="{}",
        )
        yield ev.TOOL_CALL, {
            "call_id": "pending-call",
            "parent_call_id": None,
            "agent": "main",
            "tool": "slow__tool",
            "display_name": "慢工具",
            "args_preview": "{}",
        }
        self.started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class _BlockingBeginStore(MySQLConversationStore):
    def __init__(self, pool):
        super().__init__(pool)
        self.block_next = True
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def begin_turn(self, user_id, conversation_id, text):
        if self.block_next and conversation_id is not None:
            self.block_next = False
            self.entered.set()
            await self.release.wait()
        return await super().begin_turn(user_id, conversation_id, text)


class _FailBeginOnceStore(MySQLConversationStore):
    def __init__(self, pool):
        super().__init__(pool)
        self.fail_next = True

    async def begin_turn(self, user_id, conversation_id, text):
        if self.fail_next and conversation_id is not None:
            self.fail_next = False
            raise RuntimeError("begin failed")
        return await super().begin_turn(user_id, conversation_id, text)


class _BlockingAnswerLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def chat_messages(self, *_args, **_kwargs):
        self.started.set()
        await asyncio.sleep(60)


@pytest_asyncio.fixture(autouse=True)
async def _registry():
    TURN_REGISTRY.clear()
    yield
    TURN_REGISTRY.clear()


async def _call(body: dict[str, Any], store: MySQLConversationStore, runner: _Runner):
    return await agent_chat(
        AgentChatRequest(**body),
        USER,
        store,
        _NoopMemoryStore(),
        runner,
        TurnTraceStore(store.pool),
    )


async def _events(iterator_or_response) -> list[tuple[str, dict[str, Any]]]:
    source = getattr(iterator_or_response, "body_iterator", iterator_or_response)
    chunks = [chunk async for chunk in source]
    return parse_sse("".join(chunks))


async def _agent_events(source) -> list[tuple[str, dict[str, Any]]]:
    return [item async for item in source]


async def _start(body: dict[str, Any], store: MySQLConversationStore, runner: _Runner):
    response = await _call(body, store, runner)
    iterator = response.body_iterator
    first = parse_sse(await anext(iterator))[0]
    return response, iterator, first


async def _seed_conversation(
    store: MySQLConversationStore, *, planner: dict[str, Any] | None = None,
    max_resume_count: int = 3,
) -> tuple[str, dict[str, Any]]:
    turn = await store.begin_turn(USER, None, "原始任务")
    await store.finish_turn(
        USER, turn.conversation_id, turn.turn_index,
        [{"role": "assistant", "content": "已收到", "tool_calls": None}],
    )
    task = await store.create_task(
        USER,
        turn.conversation_id,
        origin_turn_index=turn.turn_index,
        origin_text="原始任务",
        planner=planner,
        max_resume_count=max_resume_count,
    )
    return turn.conversation_id, task


@pytest.mark.asyncio
async def test_pause_active_turn_inserts_and_returns_suspended_task(trip_pool):
    store = MySQLConversationStore(trip_pool)
    old_runner = _Runner([[("WAIT", {})]])
    new_runner = _Runner([[(
        ev.TEXT_DELTA, {"agent": "main", "delta": "插入轮完成"},
    ), (ev.DONE, {"reason": "completed"})]])

    _, old_iterator, first = await _start(
        {"message": "原始任务"}, store, old_runner,
    )
    session_id = first[1]["session_id"]
    old_collector = asyncio.create_task(_events(old_iterator))
    await asyncio.wait_for(old_runner.started.wait(), 2)
    snapshot = {
        "thread_id": "planner-thread-1",
        "request": "原始任务",
        "constraints": {"days": 3},
        "previous_itinerary": None,
        "travel_state": None,
        "skip_transport": True,
        "disable_thinking": True,
    }
    active = TURN_REGISTRY.get(session_id)
    assert active is not None
    active.planner_checkpoint.update(snapshot)

    inserted = await _call(
        {"session_id": session_id, "message": "插入一轮", "pause": True},
        store,
        new_runner,
    )
    inserted_events = await _events(inserted)
    old_events = [first, *await asyncio.wait_for(old_collector, 2)]

    assert old_runner.cancelled.is_set()
    assert old_events[-1] == (ev.DONE, {"reason": "paused"})
    assert inserted_events[-1][0] == ev.DONE
    done = inserted_events[-1][1]
    assert done["reason"] == "completed"
    assert set(done["paused_task"]) == {
        "task_id", "origin_text", "version", "status",
        "resume_count", "max_resume_count",
    }
    assert done["paused_task"]["origin_text"] == "原始任务"
    assert done["paused_task"]["status"] == "SUSPENDED"
    task = await store.get_task(USER, session_id, done["paused_task"]["task_id"])
    assert task["origin_turn_index"] == 1
    assert task["inserted_turn_index"] == 2
    assert task["planner"] == snapshot
    detail = await store.get_conversation(USER, session_id)
    assert detail["paused_task"] == done["paused_task"]
    traces = await TurnTraceStore(trip_pool).rows(user_id=USER, days=1)
    assert [row["outcome"] for row in traces[:2]] == ["paused", "completed"]


@pytest.mark.asyncio
async def test_pause_without_active_turn_creates_no_task(trip_pool):
    store = MySQLConversationStore(trip_pool)
    runner = _Runner()
    response = await _call({"message": "普通第一轮"}, store, runner)
    events = await _events(response)
    session_id = dict(events)["session"]["session_id"]
    assert (await store.get_suspended_task(USER, session_id)) is None
    paused = await _call(
        {"session_id": session_id, "message": "普通插入", "pause": True},
        store,
        _Runner(),
    )
    events = await _events(paused)
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    assert (await store.get_suspended_task(USER, session_id)) is None


def test_paused_is_a_valid_trace_outcome():
    first = TurnTrace(USER, "message")
    first.set_outcome("paused")
    assert first.summarize()["outcome"] == "paused"
    second = TurnTrace(USER, "message")
    second.set_outcome_from_reason("paused")
    assert second.summarize()["outcome"] == "paused"


@pytest.mark.asyncio
async def test_paused_turn_detail_marks_unfinished_tool_calls_skipped(trip_pool):
    store = MySQLConversationStore(trip_pool)
    runner = _PendingToolRunner()
    response = await _call({"message": "开始慢工具"}, store, runner)
    iterator = response.body_iterator
    first = parse_sse(await anext(iterator))[0]
    session_id = first[1]["session_id"]
    collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(runner.started.wait(), 2)

    inserted = await _call(
        {"session_id": session_id, "message": "插入的问题", "pause": True},
        store,
        _Runner(),
    )
    await _events(inserted)
    old_events = [first, *await asyncio.wait_for(collector, 2)]
    assert old_events[-1] == (ev.DONE, {"reason": "paused"})

    detail = _conversation_payload(
        await store.get_conversation(USER, session_id),
    )
    steps = {
        step["call_id"]: step["status"]
        for message in detail["messages"]
        if message["turn_index"] == 1
        for step in message["tool_steps"]
    }
    assert steps["pending-call"] == "SKIPPED"
    assert steps["pending-call:child"] == "SKIPPED"


@pytest.mark.asyncio
async def test_stopped_turn_detail_marks_unfinished_tool_calls_skipped(trip_pool):
    store = MySQLConversationStore(trip_pool)
    runner = _PendingToolRunner()
    response = await _call({"message": "开始慢工具"}, store, runner)
    iterator = response.body_iterator
    first = parse_sse(await anext(iterator))[0]
    session_id = first[1]["session_id"]
    collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(runner.started.wait(), 2)

    result = await cancel_agent_turn(
        CancelTurnRequest(session_id=session_id), USER, store,
    )
    assert result == {"cancelled": True, "turn_index": 1}
    events = [first, *await asyncio.wait_for(collector, 2)]
    assert events[-1] == (ev.DONE, {"reason": "stopped"})

    detail = _conversation_payload(
        await store.get_conversation(USER, session_id),
    )
    steps = {
        step["call_id"]: step["status"]
        for message in detail["messages"]
        for step in message["tool_steps"]
    }
    assert steps["pending-call"] == "SKIPPED"
    assert steps["pending-call:child"] == "SKIPPED"


@pytest.mark.asyncio
async def test_second_pause_while_task_suspended_is_refused(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    with pytest.raises(TaskAlreadySuspended) as raised:
        await _call(
            {"session_id": cid, "message": "再插一轮", "pause": True},
            store,
            _Runner(),
        )
    assert raised.value.details["task"]["task_id"] == task["task_id"]


@pytest.mark.asyncio
async def test_pause_during_resume_before_turn_begin_reuses_single_task(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    blocking = _BlockingBeginStore(trip_pool)
    resume_call = asyncio.create_task(_call(
        {
            "session_id": cid,
            "message": "补充说明",
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        blocking,
        _Runner(),
    ))
    await asyncio.wait_for(blocking.entered.wait(), 2)

    pause_call = asyncio.create_task(_call(
        {"session_id": cid, "message": "插入新任务", "pause": True},
        store,
        _Runner(),
    ))
    active = None
    for _ in range(50):
        active = TURN_REGISTRY.get(cid)
        if active is not None and active.reason == "paused":
            break
        await asyncio.sleep(0)
    assert active is not None and active.reason == "paused"
    assert active.resume_task_id == task["task_id"]
    blocking.release.set()

    resume_response = await asyncio.wait_for(resume_call, 2)
    resume_events = await _events(resume_response)
    inserted_response = await asyncio.wait_for(pause_call, 2)
    inserted_events = await _events(inserted_response)
    assert resume_events[-1] == (ev.DONE, {"reason": "paused"})
    assert inserted_events[-1][1]["paused_task"]["task_id"] == task["task_id"]

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT task_id, origin_text FROM agent_tasks WHERE conversation_id=%s",
                (cid,),
            )
            rows = list(await cur.fetchall())
        await conn.commit()
    assert rows == [{"task_id": task["task_id"], "origin_text": "原始任务"}]


@pytest.mark.asyncio
async def test_resume_claims_task_runs_new_turn_and_completes(trip_pool):
    store = MySQLConversationStore(trip_pool)
    snapshot = {
        "thread_id": "resume-planner-thread",
        "request": "原始任务",
        "constraints": {"days": 3},
        "previous_itinerary": None,
        "travel_state": None,
        "skip_transport": True,
        "disable_thinking": True,
    }
    cid, task = await _seed_conversation(store, planner=snapshot)
    runner = _Runner([[(
        ev.TEXT_DELTA, {"agent": "main", "delta": "继续完成"},
    ), (ev.DONE, {"reason": "completed"})]])

    response = await _call(
        {
            "session_id": cid,
            "message": "补充：改成三天",
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        store,
        runner,
    )
    events = await _events(response)
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    finished = await store.get_task(USER, cid, task["task_id"])
    assert finished["status"] == "COMPLETED"
    assert finished["resume_count"] == 1
    assert finished["inserted_turn_index"] is None
    assert finished["idempotency_key"] == task["idempotency_key"]
    prompt = "\n".join(
        str(message.get("content") or "")
        for message in runner.messages_seen[0] if message.get("role") == "system"
    )
    assert '继续已暂停的任务“原始任务”' in prompt
    assert "先前的工具调用与结果已在上文" in prompt
    assert "不要重复已完成的搜索" in prompt
    assert any(
        message.get("role") == "user" and message.get("content") == "补充：改成三天"
        for message in runner.messages_seen[0]
    )
    assert runner.contexts[0]["resume_task"]["note"] == "补充：改成三天"
    assert runner.contexts[0]["resume_task"]["planner"] == snapshot


@pytest.mark.asyncio
async def test_resume_without_note_uses_synthetic_user_row(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    runner = _Runner()
    response = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        store,
        runner,
    )
    await _events(response)
    detail = await store.get_conversation(USER, cid)
    latest = [row for row in detail["messages"] if row["turn_index"] == 2]
    assert any(
        row["role"] == "user" and "继续已暂停的任务" in row["content"] for row in latest
    )


@pytest.mark.asyncio
async def test_failed_prestream_resume_returns_task_to_suspended(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    failing = _FailBeginOnceStore(trip_pool)
    with pytest.raises(RuntimeError, match="begin failed"):
        await _call(
            {
                "session_id": cid,
                "resume": {
                    "task_id": task["task_id"],
                    "version": task["version"],
                },
            },
            failing,
            _Runner(),
        )
    restored = await store.get_task(USER, cid, task["task_id"])
    assert restored["status"] == "SUSPENDED"
    assert restored["version"] > task["version"]
    assert TURN_REGISTRY.get(cid) is None

    response = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": restored["version"],
            },
        },
        store,
        _Runner(),
    )
    events = await _events(response)
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    assert (await store.get_task(USER, cid, task["task_id"]))["status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_failed_registry_open_returns_claimed_task_to_suspended(
    trip_pool, monkeypatch,
):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    original_open = TURN_REGISTRY.open
    attempts = 0

    def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("open failed")
        return original_open(*args, **kwargs)

    monkeypatch.setattr(TURN_REGISTRY, "open", fail_once)
    with pytest.raises(RuntimeError, match="open failed"):
        await _call(
            {
                "session_id": cid,
                "resume": {
                    "task_id": task["task_id"],
                    "version": task["version"],
                },
            },
            store,
            _Runner(),
        )
    restored = await store.get_task(USER, cid, task["task_id"])
    assert restored["status"] == "SUSPENDED"

    response = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": restored["version"],
            },
        },
        store,
        _Runner(),
    )
    events = await _events(response)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_resume_cas_stale_version_limit_expiry_discard_and_ownership(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store, max_resume_count=1)

    with pytest.raises(TaskConflict) as stale:
        await store.claim_resume(
            USER, cid, task["task_id"], task["version"] + 1,
        )
    assert stale.value.details["task"]["status"] == "SUSPENDED"
    with pytest.raises(NotFound):
        await store.claim_resume(
            "other-user", cid, task["task_id"], task["version"],
        )

    claimed = await store.claim_resume(
        USER, cid, task["task_id"], task["version"],
    )
    assert claimed["status"] == "RESUMING"
    assert claimed["resume_count"] == 1
    with pytest.raises(TaskConflict):
        await store.claim_resume(
            USER, cid, task["task_id"], task["version"],
        )
    finished = await store.finish_task(task["task_id"], "FAILED")
    assert finished["status"] == "FAILED"
    with pytest.raises(TaskConflict):
        await store.claim_resume(
            USER, cid, task["task_id"], claimed["version"],
        )

    cid2, expiring = await _seed_conversation(store)
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE agent_tasks SET suspend_deadline=DATE_SUB(CURRENT_TIMESTAMP(3), INTERVAL 1 HOUR) "
                "WHERE task_id=%s", (expiring["task_id"],),
            )
        await conn.commit()
    expired = await store.get_task(USER, cid2, expiring["task_id"])
    assert expired["status"] == "CANCELED"
    assert (await store.get_conversation(USER, cid2))["paused_task"] is None
    with pytest.raises(TaskConflict) as expired_claim:
        await store.claim_resume(
            USER, cid2, expiring["task_id"], expiring["version"],
        )
    assert expired_claim.value.details["task"]["status"] == "CANCELED"

    cid3, discarding = await _seed_conversation(store)
    discarded = await _call(
        {
            "session_id": cid3,
            "resume": {
                "task_id": discarding["task_id"],
                "version": discarding["version"],
                "discard": True,
            },
        },
        store,
        _Runner(),
    )
    assert discarded["status"] == "CANCELED"
    assert TURN_REGISTRY.get(cid3) is None


@pytest.mark.asyncio
async def test_concurrent_resume_claim_allows_exactly_one(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    results = await asyncio.gather(
        store.claim_resume(
            USER, cid, task["task_id"], task["version"],
        ),
        store.claim_resume(
            USER, cid, task["task_id"], task["version"],
        ),
        return_exceptions=True,
    )
    successes = [result for result in results if isinstance(result, dict)]
    conflicts = [result for result in results if isinstance(result, TaskConflict)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert successes[0]["status"] == "RESUMING"
    assert successes[0]["resume_count"] == 1
    assert conflicts[0].details["task"]["status"] == "RESUMING"


@pytest.mark.asyncio
async def test_task_idempotency_key_is_unique_within_conversation(trip_pool):
    store = MySQLConversationStore(trip_pool)
    turn = await store.begin_turn(USER, None, "任务")
    await store.finish_turn(
        USER, turn.conversation_id, turn.turn_index,
        [{"role": "assistant", "content": "好", "tool_calls": None}],
    )
    first = await store.create_task(
        USER,
        turn.conversation_id,
        origin_turn_index=1,
        origin_text="任务",
        idempotency_key="same-key",
    )
    claimed = await store.claim_resume(
        USER, turn.conversation_id, first["task_id"], first["version"],
    )
    await store.finish_task(first["task_id"], "COMPLETED")
    with pytest.raises(Exception) as duplicate:
        await store.create_task(
            USER,
            turn.conversation_id,
            origin_turn_index=1,
            origin_text="任务",
            idempotency_key="same-key",
        )
    assert "幂等键" in str(duplicate.value)


@pytest.mark.asyncio
async def test_resume_count_limit_allows_completed_turn_but_refuses_another_resume(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store, max_resume_count=1)
    response = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        store,
        _Runner(),
    )
    events = await _events(response)
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    current = await store.get_task(USER, cid, task["task_id"])
    assert current["status"] == "COMPLETED"
    assert current["resume_count"] == current["max_resume_count"] == 1
    with pytest.raises(TaskConflict):
        await _call(
            {
                "session_id": cid,
                "resume": {
                    "task_id": task["task_id"],
                    "version": current["version"],
                },
            },
            store,
            _Runner(),
        )


async def _start_resume(
    store: MySQLConversationStore,
    cid: str,
    task: dict[str, Any],
    runner: _Runner,
):
    response = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        store,
        runner,
    )
    iterator = response.body_iterator
    first = parse_sse(await anext(iterator))[0]
    return first, iterator


@pytest.mark.asyncio
async def test_resumed_turn_paused_again_returns_same_task_to_suspended(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    resumed = _Runner([[("WAIT", {})]])
    first, iterator = await _start_resume(store, cid, task, resumed)
    old_collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(resumed.started.wait(), 2)

    inserted = await _call(
        {"session_id": cid, "message": "再插入", "pause": True},
        store,
        _Runner(),
    )
    inserted_events = await _events(inserted)
    old_events = [first, *await asyncio.wait_for(old_collector, 2)]

    assert old_events[-1] == (ev.DONE, {"reason": "paused"})
    done = inserted_events[-1][1]
    assert done["paused_task"]["task_id"] == task["task_id"]
    assert done["paused_task"]["status"] == "SUSPENDED"
    current = await store.get_task(USER, cid, task["task_id"])
    assert current["status"] == "SUSPENDED"
    assert current["inserted_turn_index"] == 3
    assert current["resume_count"] == 1


@pytest.mark.asyncio
async def test_resumed_turn_paused_again_at_limit_marks_task_failed(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store, max_resume_count=1)
    resumed = _Runner([[("WAIT", {})]])
    first, iterator = await _start_resume(store, cid, task, resumed)
    collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(resumed.started.wait(), 2)

    inserted = await _call(
        {"session_id": cid, "message": "插入", "pause": True},
        store,
        _Runner(),
    )
    inserted_events = await _events(inserted)
    await asyncio.wait_for(collector, 2)
    done = inserted_events[-1][1]
    assert done["paused_task"]["task_id"] == task["task_id"]
    assert done["paused_task"]["status"] == "FAILED"
    assert (await store.get_task(USER, cid, task["task_id"]))["status"] == "FAILED"


@pytest.mark.asyncio
async def test_repausing_after_planner_finishes_clears_snapshot(trip_pool):
    store = MySQLConversationStore(trip_pool)
    orch, counters, _, contexts, _ = _checkpoint_graph(block_first=False)
    thread_id = "finished-planner-thread"
    await orch.run("已完成规划", thread_id=thread_id)
    snapshot = {
        "thread_id": thread_id,
        "request": "已完成规划",
        "constraints": {},
        "previous_itinerary": None,
        "travel_state": None,
        "skip_transport": True,
        "disable_thinking": True,
    }
    cid, task = await _seed_conversation(store, planner=snapshot)
    answer_llm = _BlockingAnswerLLM()
    resuming = AgentRunner(
        answer_llm,
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    response = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        store,
        resuming,
    )
    collector = asyncio.create_task(_events(response))
    await asyncio.wait_for(answer_llm.started.wait(), 2)
    assert counters["plan"] == 1  # the seeded checkpoint already completed planning

    inserted = await _call(
        {"session_id": cid, "message": "插入", "pause": True},
        store,
        _Runner(),
    )
    inserted_events = await _events(inserted)
    await asyncio.wait_for(collector, 2)
    assert inserted_events[-1][1]["paused_task"]["task_id"] == task["task_id"]
    paused = await store.get_task(USER, cid, task["task_id"])
    assert paused["planner"] is None

    planner_called = False

    def planner_factory():
        nonlocal planner_called
        planner_called = True
        raise AssertionError("completed planner snapshot must stay cleared")

    llm = ScriptedLLM(["无需再次规划。"])
    resumed_again = AgentRunner(
        llm,
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=planner_factory,
    )
    final = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": paused["version"],
            },
        },
        store,
        resumed_again,
    )
    final_events = await _events(final)
    assert final_events[-1] == (ev.DONE, {"reason": "completed"})
    assert planner_called is False
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_resumed_turn_stopped_cancels_task(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    resumed = _Runner([[("WAIT", {})]])
    first, iterator = await _start_resume(store, cid, task, resumed)
    collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(resumed.started.wait(), 2)
    result = await cancel_agent_turn(
        CancelTurnRequest(session_id=cid),
        USER,
        store,
    )
    assert result == {"cancelled": True, "turn_index": 2}
    events = [first, *await asyncio.wait_for(collector, 2)]
    assert events[-1] == (ev.DONE, {"reason": "stopped"})
    assert (await store.get_task(USER, cid, task["task_id"]))["status"] == "CANCELED"


@pytest.mark.asyncio
async def test_resumed_turn_superseded_cancels_task(trip_pool):
    store = MySQLConversationStore(trip_pool)
    cid, task = await _seed_conversation(store)
    resumed = _Runner([[("WAIT", {})]])
    first, iterator = await _start_resume(store, cid, task, resumed)
    collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(resumed.started.wait(), 2)
    newer = await _call(
        {"session_id": cid, "message": "新需求", "interrupt": True},
        store,
        _Runner(),
    )
    newer_events = await _events(newer)
    old_events = [first, *await asyncio.wait_for(collector, 2)]
    assert old_events[-1] == (ev.DONE, {"reason": "interrupted"})
    assert newer_events[-1] == (ev.DONE, {"reason": "completed"})
    assert (await store.get_task(USER, cid, task["task_id"]))["status"] == "CANCELED"


def _checkpoint_graph(*, block_first: bool = True, block_times: int = 1):
    counters = {"first": 0, "wait": 0, "plan": 0}
    started = asyncio.Event()
    contexts: list[str | None] = []
    queries: list[str] = []

    async def first(state: TripState):
        counters["first"] += 1
        return {}

    async def wait(state: TripState):
        counters["wait"] += 1
        if block_first and counters["wait"] <= block_times:
            started.set()
            await asyncio.sleep(60)
        return {}

    async def plan(state: TripState):
        counters["plan"] += 1
        contexts.append(state.context)
        queries.append(state.raw_query)
        return {
            "itinerary": Itinerary(
                title="恢复后的行程",
                days=[DayPlan(day_index=1, theme="恢复")],
            ),
        }

    builder = StateGraph(TripState)
    builder.add_node("first", first)
    builder.add_node("wait", wait)
    builder.add_node("plan", plan)
    builder.set_entry_point("first")
    builder.add_edge("first", "wait")
    builder.add_edge("wait", "plan")
    builder.add_edge("plan", "__end__")
    graph = builder.compile(checkpointer=InMemorySaver())
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.disable_thinking = True
    orchestrator.graph = graph
    return orchestrator, counters, started, contexts, queries


@pytest.mark.asyncio
async def test_orchestrator_resume_skips_finished_nodes_and_applies_note():
    orch, counters, started, contexts, _ = _checkpoint_graph()
    thread_id = "checkpoint-direct"
    task = asyncio.create_task(orch.run("成都三天", thread_id=thread_id))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert counters == {"first": 1, "wait": 1, "plan": 0}

    result = await orch.resume(
        thread_id=thread_id,
        note="加入亲子活动",
        request_id="resume-progress-id",
    )

    assert counters == {"first": 1, "wait": 2, "plan": 1}
    assert result.itinerary is not None
    assert result.request_id == "resume-progress-id"
    assert contexts == ["用户补充：加入亲子活动"]
    with pytest.raises(PlannerCheckpointMissing):
        await orch.resume(thread_id="missing-thread")


@pytest.mark.asyncio
async def test_resume_note_is_not_appended_twice_after_second_pause():
    orch, counters, started, contexts, _ = _checkpoint_graph(block_times=2)
    thread_id = "checkpoint-note-once"
    original = asyncio.create_task(orch.run("成都三天", thread_id=thread_id))
    await asyncio.wait_for(started.wait(), 2)
    original.cancel()
    with pytest.raises(asyncio.CancelledError):
        await original

    started.clear()
    first_resume = asyncio.create_task(orch.resume(
        thread_id=thread_id,
        note="加入亲子活动",
        request_id="resume-note-one",
    ))
    await asyncio.wait_for(started.wait(), 2)
    first_resume.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first_resume

    result = await orch.resume(
        thread_id=thread_id,
        note="加入亲子活动",
        request_id="resume-note-two",
    )

    assert counters["first"] == 1
    assert counters["wait"] == 3
    assert counters["plan"] == 1
    assert contexts == ["用户补充：加入亲子活动"]
    assert result.context == "用户补充：加入亲子活动"


@pytest.mark.asyncio
async def test_paused_planner_reuses_resume_note_without_duplicating_it():
    orch, counters, started, contexts, _ = _checkpoint_graph(block_times=2)
    thread_holder: dict[str, Any] = {}
    first_runner = AgentRunner(
        ScriptedLLM([
            call(
                "delegate_trip_planner",
                {"request": "成都亲子三天", "constraints": {"days": 3}},
                "plan-original",
            ),
        ]),
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    first = asyncio.create_task(_agent_events(first_runner.run(
        [{"role": "user", "content": "成都亲子三天"}],
        TurnRecorder(),
        context={
            "user_id": USER,
            "conversation_id": "checkpoint-note-job",
            "planner_checkpoint": thread_holder,
        },
    )))
    await asyncio.wait_for(started.wait(), 2)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    original_snapshot = dict(thread_holder)

    resume_holder: dict[str, Any] = {}
    resume_runner = AgentRunner(
        ScriptedLLM(["这条不应出现"]),
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    started.clear()
    resumed = asyncio.create_task(_agent_events(resume_runner.run(
        [{"role": "user", "content": "增加一天"}],
        TurnRecorder(),
        context={
            "user_id": USER,
            "conversation_id": "checkpoint-note-job",
            "resume_task": {
                "task_id": "task-note",
                "origin_text": "成都亲子三天",
                "note": "增加一天",
                "planner": original_snapshot,
            },
            "planner_checkpoint": resume_holder,
        },
    )))
    await asyncio.wait_for(started.wait(), 2)
    resumed.cancel()
    with pytest.raises(asyncio.CancelledError):
        await resumed
    paused_snapshot = dict(resume_holder)
    assert paused_snapshot["resume_note"] == "增加一天"

    final_llm = ScriptedLLM(["已经恢复并完成规划。"])
    final_runner = AgentRunner(
        final_llm,
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    events = await _agent_events(final_runner.run(
        [{"role": "user", "content": "继续"}],
        TurnRecorder(),
        context={
            "user_id": USER,
            "conversation_id": "checkpoint-note-job",
            "resume_task": {
                "task_id": "task-note",
                "origin_text": "成都亲子三天",
                "note": None,
                "planner": paused_snapshot,
            },
            "planner_checkpoint": {},
        },
    ))

    assert counters == {"first": 1, "wait": 3, "plan": 1}
    assert contexts == ["用户补充：增加一天"]
    assert len(final_llm.calls) == 1
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_cancelled_planner_captures_snapshot_and_resumed_turn_host_resumes_it():
    orch, counters, started, contexts, _ = _checkpoint_graph()
    holder: dict[str, Any] = {}
    first_llm = ScriptedLLM([
        call(
            "delegate_trip_planner",
            {"request": "成都亲子三天", "constraints": {"days": 3}},
            "plan-original",
        ),
        "这条不应出现",
    ])
    first_runner = AgentRunner(
        first_llm,
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    running = asyncio.create_task(_agent_events(first_runner.run(
        [{"role": "user", "content": "成都亲子三天"}],
        TurnRecorder(),
        context={
            "user_id": USER,
            "conversation_id": "checkpoint-conversation",
            "travel_state": TravelState(),
            "planner_checkpoint": holder,
        },
    )))
    await asyncio.wait_for(started.wait(), 2)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert holder["thread_id"]
    assert holder["request"] == "成都亲子三天"
    assert holder["constraints"] == {"days": 3}
    assert holder["skip_transport"] is True
    assert counters == {"first": 1, "wait": 1, "plan": 0}

    resume_llm = ScriptedLLM(["已经恢复并继续规划。"])
    resume_runner = AgentRunner(
        resume_llm,
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    events = await _agent_events(resume_runner.run(
        [{"role": "user", "content": "补充"}],
        TurnRecorder(),
        context={
            "user_id": USER,
            "conversation_id": "checkpoint-conversation",
            "resume_task": {
                "task_id": "task-1",
                "origin_text": "成都亲子三天",
                "note": "增加一天",
                "planner": dict(holder),
            },
            "planner_checkpoint": {},
        },
    ))

    assert counters == {"first": 1, "wait": 2, "plan": 1}
    assert contexts == ["用户补充：增加一天"]
    assert len(resume_llm.calls) == 1
    assert any(name == ev.ARTIFACT for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_paused_turn_cancels_planner_and_resume_uses_checkpoint(trip_pool):
    class FakePlanner:
        def __init__(self):
            self.started = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.finished = asyncio.Event()
            self.run_calls: list[tuple[str, dict[str, Any]]] = []
            self.resume_calls: list[dict[str, Any]] = []

        async def run(self, query: str, **kwargs: Any):
            self.run_calls.append((query, dict(kwargs)))
            self.started.set()
            try:
                await asyncio.sleep(0.45)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            self.finished.set()
            return TripState(
                request_id=kwargs["request_id"],
                raw_query=query,
                itinerary=Itinerary(
                    title="不应完成",
                    days=[DayPlan(day_index=1, theme="不应完成")],
                ),
            )

        async def resume(self, **kwargs: Any):
            self.resume_calls.append(dict(kwargs))
            return TripState(
                request_id=kwargs.get("request_id") or "resumed",
                raw_query="恢复行程",
                itinerary=Itinerary(
                    title="恢复后的行程",
                    days=[DayPlan(day_index=1, theme="恢复")],
                ),
            )

    store = MySQLConversationStore(trip_pool)
    first_planner = FakePlanner()
    first_runner = AgentRunner(
        ScriptedLLM([
            call(
                "delegate_trip_planner",
                {"request": "成都三天", "constraints": {"days": 3}},
                "plan-original",
            ),
            "这条不应出现",
        ]),
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: first_planner,
    )
    response = await _call({"message": "成都三天"}, store, first_runner)
    iterator = response.body_iterator
    first = parse_sse(await anext(iterator))[0]
    cid = first[1]["session_id"]
    collector = asyncio.create_task(_events(iterator))
    await asyncio.wait_for(first_planner.started.wait(), 2)

    running = TURN_REGISTRY.get(cid)
    assert running is not None
    holder = running.planner_checkpoint
    assert holder["thread_id"] == first_planner.run_calls[0][1]["thread_id"]
    assert holder["request"] == "成都三天"

    inserted = await _call(
        {"session_id": cid, "message": "先插入一轮", "pause": True},
        store,
        _Runner(),
    )
    inserted_events = await _events(inserted)
    old_events = [first, *await asyncio.wait_for(collector, 2)]
    assert old_events[-1] == (ev.DONE, {"reason": "paused"})
    assert first_planner.cancelled.is_set()
    assert not first_planner.finished.is_set()

    paused_task = inserted_events[-1][1]["paused_task"]
    task = await store.get_task(USER, cid, paused_task["task_id"])
    assert task["origin_text"] == "成都三天"
    assert task["planner"]["thread_id"] == holder["thread_id"]

    resume_planner = FakePlanner()
    resume_runner = AgentRunner(
        ScriptedLLM(["已经继续完成。"]),
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: resume_planner,
    )
    resumed = await _call(
        {
            "session_id": cid,
            "resume": {
                "task_id": task["task_id"],
                "version": task["version"],
            },
        },
        store,
        resume_runner,
    )
    resumed_events = await _events(resumed)
    assert resumed_events[-1] == (ev.DONE, {"reason": "completed"})
    assert resume_planner.run_calls == []
    assert len(resume_planner.resume_calls) == 1
    assert resume_planner.resume_calls[0]["thread_id"] == holder["thread_id"]
    assert (await store.get_task(USER, cid, task["task_id"]))["status"] == "COMPLETED"

    await asyncio.sleep(0.5)
    assert not first_planner.finished.is_set()


@pytest.mark.asyncio
async def test_missing_planner_checkpoint_falls_back_to_fresh_run_and_records_trace():
    orch, counters, _, _, queries = _checkpoint_graph(block_first=False)
    snapshot = {
        "thread_id": "gone-after-restart",
        "request": "成都三天",
        "constraints": {"days": 3},
        "previous_itinerary": None,
        "travel_state": None,
        "skip_transport": True,
        "disable_thinking": True,
    }
    llm = ScriptedLLM(["回退后回答。"])
    runner = AgentRunner(
        llm,
        SimpleNamespace(),
        AgentConfig(max_steps=2),
        orchestrator_factory=lambda: orch,
    )
    trace = TurnTrace(USER, "message")
    with use_trace(trace):
        events = await _agent_events(runner.run(
            [{"role": "user", "content": "补充"}],
            TurnRecorder(),
            context={
                "user_id": USER,
                "conversation_id": "fallback-conversation",
                "resume_task": {
                    "task_id": "task-gone",
                    "origin_text": "成都三天",
                    "note": "加入博物馆",
                    "planner": snapshot,
                },
                "planner_checkpoint": {},
            },
        ))

    assert counters == {"first": 1, "wait": 1, "plan": 1}
    assert "用户补充：加入博物馆" in queries[0]
    assert "trip_planner_checkpoint_missing" in {
        span["name"] for span in trace.summarize()["spans"]
    }
    assert len(llm.calls) == 1
    assert events[-1] == (ev.DONE, {"reason": "completed"})
