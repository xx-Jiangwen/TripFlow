"""Turn observability acceptance: traces, usage, aggregates and privacy."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent.intent import Ambiguity, TurnIntent
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.provenance import constraints_fingerprint
from src.agent.resolver import TurnResolution
from src.agent.router import get_agent_runner, get_trace_store
from src.agent.store import MySQLConversationStore
from src.observability.trace import (
    MAX_SPANS,
    MAX_SPANS_BYTES,
    TurnTrace,
    TurnTraceStore,
    aggregate_traces,
    get_current_trace,
    percentile,
    use_trace,
)
from src.api import app
from src.llm import LLM
from src.plugin_host.auth import AuthStore
from src.plugin_host.outcome import Artifact
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, call, parse_sse

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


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


def _row(
    user_id: str = "metrics-user",
    *,
    started_at: datetime | None = None,
    duration_ms: int = 100,
    first_token_ms: int | None = 50,
    outcome: str = "completed",
    total_tokens: int | None = 10,
    spans: list[dict[str, Any]] | None = None,
    request_kind: str = "message",
) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "conversation_id": None,
        "turn_index": None,
        "request_kind": request_kind,
        "started_at": started_at or datetime.now(UTC).replace(tzinfo=None),
        "duration_ms": duration_ms,
        "first_token_ms": first_token_ms,
        "outcome": outcome,
        "error_code": None,
        "llm_calls": 1,
        "prompt_tokens": total_tokens,
        "completion_tokens": 0 if total_tokens is not None else None,
        "total_tokens": total_tokens,
        "tool_calls": len(spans or []),
        "tool_failures": sum(
            1 for span in spans or [] if span.get("status") in ("TIMEOUT", "ERROR")
        ),
        "models": {"fake": {"calls": 1, "total_tokens": total_tokens}},
        "spans": spans or [],
    }


@pytest.mark.asyncio
async def test_migration_creates_trace_contract_columns_and_indexes(trip_pool):
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, CHARACTER_MAXIMUM_LENGTH "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='agent_turn_traces'"
            )
            columns = {row["COLUMN_NAME"]: row for row in await cur.fetchall()}
            await cur.execute(
                "SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS cols "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='agent_turn_traces' "
                "GROUP BY INDEX_NAME"
            )
            indexes = {row["INDEX_NAME"]: row["cols"] for row in await cur.fetchall()}
        await conn.commit()
    assert set(columns) == {
        "id", "user_id", "conversation_id", "turn_index", "request_kind",
        "started_at", "duration_ms", "first_token_ms", "outcome", "error_code",
        "llm_calls", "prompt_tokens", "completion_tokens", "total_tokens",
        "tool_calls", "tool_failures", "models", "spans",
    }
    assert columns["total_tokens"]["IS_NULLABLE"] == "YES"
    assert columns["first_token_ms"]["IS_NULLABLE"] == "YES"
    assert columns["request_kind"]["CHARACTER_MAXIMUM_LENGTH"] == 32
    assert columns["request_kind"]["IS_NULLABLE"] == "NO"
    assert indexes["idx_turn_traces_user_started"] == "user_id,started_at"
    assert indexes["idx_turn_traces_conversation_turn"] == "conversation_id,turn_index"


@pytest.mark.asyncio
async def test_trace_request_kind_migration_accepts_every_structured_action(trip_pool):
    from src.trips.migrate import MIGRATIONS_DIR, split_statements

    migration = MIGRATIONS_DIR / "017_turn_trace_request_kind_width.sql"
    statements = split_statements(migration.read_text(encoding="utf-8"))
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            # MODIFY COLUMN is safe to replay if a previous run changed the
            # column but failed before recording the migration version.
            for _ in range(2):
                for statement in statements:
                    await cur.execute(statement)
        await conn.commit()

    user = "trace-structured-request-kinds"
    await MySQLConversationStore(trip_pool).begin_turn(user, None, "seed")
    kinds = [
        "message",
        "confirm",
        "lock",
        "resume",
        "party",
        "route_choice",
        "attraction_confirm",
        "hotel_choice",
        "hotel_split",
        "hotel_select_nights",
        "hotel_merge",
        "route_retry",
        "save_itinerary",
        "refresh",
    ]
    store = TurnTraceStore(trip_pool)
    for kind in kinds:
        await store.save(_row(user, request_kind=kind))

    rows = await _trace_rows(trip_pool, user)
    assert len(rows) == len(kinds)
    assert {row["request_kind"] for row in rows} == set(kinds)
    assert "hotel_select_nights" in {row["request_kind"] for row in rows}
    assert "attraction_confirm" in {row["request_kind"] for row in rows}


@pytest.mark.asyncio
async def test_trace_lifetime_follows_user_not_conversation(trip_pool):
    conversations = MySQLConversationStore(trip_pool)
    turn = await conversations.begin_turn("trace-lifetime", None, "hello")
    row = _row("trace-lifetime")
    row["conversation_id"] = turn.conversation_id
    row["turn_index"] = turn.turn_index
    await TurnTraceStore(trip_pool).save(row)
    await conversations.delete_conversation("trace-lifetime", turn.conversation_id)
    assert len(await _trace_rows(trip_pool, "trace-lifetime")) == 1
    async with trip_pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute("DELETE FROM users WHERE user_id=%s", ("trace-lifetime",))
            await conn.commit()
        finally:
            await conn.rollback()
    assert await _trace_rows(trip_pool, "trace-lifetime") == []


def test_percentiles_and_aggregation_use_fixed_rows():
    assert percentile([100, 200, 400], 50) == 200
    assert percentile([100, 200, 400], 95) == 380
    assert percentile([], 95) is None
    rows = [
        _row(
            duration_ms=100, first_token_ms=100, outcome="completed", total_tokens=None,
            spans=[{"kind": "tool", "status": "OK"}],
        ),
        _row(
            duration_ms=200, first_token_ms=200, outcome="error", total_tokens=10,
            spans=[{"kind": "tool", "status": "ERROR"}],
        ),
        _row(
            duration_ms=300, first_token_ms=None, outcome="need_input", total_tokens=20,
            spans=[{"kind": "tool", "status": "TIMEOUT"}],
        ),
        _row(duration_ms=400, first_token_ms=400, outcome="completed", total_tokens=30),
    ]
    summary = aggregate_traces(rows)
    assert summary["turns"] == 4
    assert summary["completion_rate"] == 0.5
    assert summary["first_token_ms_p50"] == 200
    assert summary["first_token_ms_p95"] == 380
    assert summary["duration_ms_p95"] == 385
    assert summary["tokens_per_turn_average"] == 20
    assert summary["tokens_per_turn_p95"] == 29
    assert summary["tool_success_rate"] == pytest.approx(1 / 3)
    assert summary["tool_failure_rate"] == pytest.approx(2 / 3)
    assert summary["tool_by_status"] == {"ERROR": 1, "OK": 1, "TIMEOUT": 1}
    assert summary["by_outcome"] == {"completed": 2, "error": 1, "need_input": 1}
    assert summary["percentile_method"] == "python_linear_interpolation"


def test_trace_summary_caps_spans_and_keeps_only_metadata():
    trace = TurnTrace("privacy-user", "message", "conversation", 3)
    trace.mark_first_token()
    for index in range(MAX_SPANS + 50):
        trace.record_tool(
            f"tool-{index}-" + ("x" * 400),
            "ERROR" if index % 2 else "OK",
            index,
            "agent-" + ("y" * 200),
        )
    summary = trace.summarize()
    assert summary["tool_calls"] == MAX_SPANS + 50
    assert summary["tool_failures"] == (MAX_SPANS + 50) // 2
    assert len(summary["spans"]) <= MAX_SPANS
    assert len(json.dumps(summary["spans"], separators=(",", ":")).encode()) <= MAX_SPANS_BYTES
    assert all(set(span) <= {"kind", "name", "status", "duration_ms", "agent"} for span in summary["spans"])
    assert summary["first_token_ms"] >= 0


class _UsageCompletions:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)

        def message(**extra):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(
                    content="ok", tool_calls=None, **extra,
                ))],
                usage=SimpleNamespace(
                    prompt_tokens=11, completion_tokens=7, total_tokens=18,
                ),
            )

        if not kwargs.get("stream"):
            return message()

        async def chunks():
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", tool_calls=None))],
                usage=None,
            )
            yield SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(prompt_tokens=13, completion_tokens=5, total_tokens=18),
            )
        return chunks()


def _bare_llm(completions: Any) -> LLM:
    llm = LLM.__new__(LLM)
    llm.cfg = SimpleNamespace(
        api_type="openai_compatible", model="usage-model",
        max_tokens=32, temperature=0.3,
    )
    llm._stream_usage_supported = True
    llm._openai_client = lambda: SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return llm


@pytest.mark.asyncio
async def test_llm_usage_parses_nonstream_and_final_stream_chunk():
    completions = _UsageCompletions()
    llm = _bare_llm(completions)
    trace = TurnTrace("usage-user", "message")
    with use_trace(trace):
        plain = await llm.chat_messages([{"role": "user", "content": "x"}])
        streamed = await llm.chat_messages(
            [{"role": "user", "content": "x"}], stream=True,
        )
    assert (plain.prompt_tokens, plain.completion_tokens, plain.total_tokens) == (11, 7, 18)
    assert (streamed.prompt_tokens, streamed.completion_tokens, streamed.total_tokens) == (13, 5, 18)
    assert completions.calls[1]["stream_options"] == {"include_usage": True}
    summary = trace.summarize()
    assert summary["llm_calls"] == 2
    assert summary["prompt_tokens"] == 24
    assert summary["completion_tokens"] == 12
    assert summary["total_tokens"] == 36


@pytest.mark.asyncio
async def test_stream_usage_option_rejection_falls_back_once_and_is_remembered():
    class RejectingCompletions:
        def __init__(self):
            self.options: list[bool] = []

        async def create(self, **kwargs):
            self.options.append("stream_options" in kwargs)
            if "stream_options" in kwargs:
                exc = RuntimeError("400 unknown parameter stream_options")
                exc.status_code = 400
                raise exc

            async def chunks():
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", tool_calls=None))],
                    usage=None,
                )
            return chunks()

    completions = RejectingCompletions()
    llm = _bare_llm(completions)
    first = await llm.chat_messages([{"role": "user", "content": "x"}], stream=True)
    second = await llm.chat_messages([{"role": "user", "content": "y"}], stream=True)
    assert first.content == second.content == "ok"
    assert completions.options == [True, False, False]
    assert llm._stream_usage_supported is False
    assert first.total_tokens is None and second.total_tokens is None


@pytest.mark.asyncio
async def test_llm_exception_records_error_span():
    class FailingCompletions:
        async def create(self, **_kwargs):
            raise RuntimeError("provider failed")

    llm = _bare_llm(FailingCompletions())
    trace = TurnTrace("usage-error", "message")
    with use_trace(trace):
        with pytest.raises(RuntimeError):
            await llm.chat_messages([{"role": "user", "content": "x"}])
    summary = trace.summarize()
    assert summary["llm_calls"] == 1
    assert summary["spans"][0]["kind"] == "llm"
    assert summary["spans"][0]["status"] == "ERROR"


class _TracingLLM(ScriptedLLM):
    async def chat_messages(self, *args, **kwargs):
        response = await super().chat_messages(*args, **kwargs)
        trace = get_current_trace()
        if trace is not None:
            trace.record_llm(
                "fake-model", 2,
                SimpleNamespace(prompt_tokens=5, completion_tokens=3, total_tokens=8),
            )
        return response


async def _trace_rows(pool, user_id: str) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT * FROM agent_turn_traces WHERE user_id=%s ORDER BY id", (user_id,)
            )
            rows = [dict(row) for row in await cur.fetchall()]
        await conn.commit()
    return rows


@pytest.mark.asyncio
async def test_main_turn_writes_exactly_one_trace_with_tool_and_first_token(api_db):
    registry = await PluginRegistry().load()
    travel_date = (date.today() + timedelta(days=12)).isoformat()
    llm = _TracingLLM([
        call("delegate_transport", {
            "task": f"{travel_date} 上海去东京航班",
            "context": {
                "出发地": "上海", "目的地": "东京", "出发日期": travel_date,
            },
        }, "delegate-1"),
        "已经找到航班。",
    ])
    child = _TracingLLM([
        call("flight_hotel_mock__search_flights", {
            "origin": "上海", "dest": "东京", "date": travel_date,
        }, "flight-1"),
        json.dumps({"status": "OK", "summary": "找到航班", "artifacts": [], "issues": []}),
    ])
    runner = AgentRunner(
        llm, PluginHost(registry), AgentConfig(max_steps=3),
        subagent_llms={"transport": child},
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    headers = {**HEADERS, "X-User-Id": "trace-main"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/agent/chat", headers=headers, json={"message": f"{travel_date} 上海去东京"})
    assert response.status_code == 200
    assert parse_sse(response.text)[-1] == ("done", {"reason": "completed"})
    rows = await _trace_rows(api_db, "trace-main")
    assert len(rows) == 1
    row = rows[0]
    assert row["request_kind"] == "message"
    assert row["outcome"] == "completed"
    assert row["conversation_id"] and row["turn_index"] == 1
    assert row["llm_calls"] == 4
    assert row["total_tokens"] == 32
    assert row["tool_calls"] == 2 and row["tool_failures"] == 0
    assert row["first_token_ms"] is not None and row["duration_ms"] >= 0
    spans = json.loads(row["spans"])
    assert {span["kind"] for span in spans} == {"llm", "tool", "router"}
    tool_spans = {span["name"]: span for span in spans if span["kind"] == "tool"}
    assert tool_spans["flight_hotel_mock__search_flights"]["status"] == "OK"
    assert tool_spans["flight_hotel_mock__search_flights"]["agent"] == "transport"
    assert tool_spans["delegate_transport"]["status"] == "OK"
    assert tool_spans["delegate_transport"]["agent"] == "main"
    router_spans = [
        span for span in spans
        if span["kind"] == "router"
    ]
    assert {span["agent"] for span in router_spans} == {"main", "transport"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "reason", "expected"),
    [
        ([("need_input", {"question": "日期？", "options": [], "field": "start_date"}),
          ("done", {"reason": "need_input"})], "need_input", "need_input"),
        ([("confirm_required", {"call_id": "confirm-1", "plugin": "p", "tool": "t", "args": {}}),
          ("done", {"reason": "confirm"})], "confirm", "confirm"),
    ],
)
async def test_need_input_and_confirm_each_write_one_trace(
    api_db, events, reason, expected,
):
    runner = AgentRunner(
        ScriptedLLM([]), PluginHost(await PluginRegistry().load()),
    )

    async def run(_messages, _recorder, **_kwargs):
        for event, data in events:
            yield event, data

    runner.run = run
    app.dependency_overrides[get_agent_runner] = lambda: runner
    user = f"trace-{reason}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat",
            headers={**HEADERS, "X-User-Id": user},
            json={"message": "继续"},
        )
    assert response.status_code == 200
    assert parse_sse(response.text)[-1] == ("done", {"reason": reason})
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    assert rows[0]["outcome"] == expected
    assert rows[0]["first_token_ms"] is None


@pytest.mark.asyncio
async def test_refresh_request_has_its_own_trace_kind(api_db):
    runner = AgentRunner(ScriptedLLM([]), PluginHost(await PluginRegistry().load()))

    async def completed(messages, recorder, **_kwargs):
        recorder.assistant("已刷新。")
        yield "text_delta", {"agent": "main", "delta": "已刷新。"}
        yield "done", {"reason": "completed"}

    runner.run = completed
    app.dependency_overrides[get_agent_runner] = lambda: runner
    user = "trace-refresh"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json={"message": "重新查询", "refresh": True},
        )
    assert parse_sse(response.text)[-1] == ("done", {"reason": "completed"})
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    assert rows[0]["request_kind"] == "refresh"
    assert rows[0]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_confirm_request_has_its_own_trace_and_tool_span(api_db):
    store = MySQLConversationStore(api_db)
    user = "trace-confirm-request"
    seed = await store.begin_turn(user, None, "准备确认")
    await store.set_pending_confirm(user, seed.conversation_id, {
        "call_id": "confirm-request-1", "plugin": "demo", "tool": "write", "args": {},
    }, turn_index=seed.turn_index)
    runner = AgentRunner(ScriptedLLM([]), PluginHost(await PluginRegistry().load()))

    async def completed(messages, recorder, **_kwargs):
        recorder.assistant("已取消。")
        yield "text_delta", {"agent": "main", "delta": "已取消。"}
        yield "done", {"reason": "completed"}

    runner.run = completed
    app.dependency_overrides[get_agent_runner] = lambda: runner
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json={"confirm": {"call_id": "confirm-request-1", "approve": False}},
        )
    assert parse_sse(response.text)[-1] == ("done", {"reason": "completed"})
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    assert rows[0]["request_kind"] == "confirm"
    assert rows[0]["tool_calls"] == 1
    spans = json.loads(rows[0]["spans"])
    assert [span["status"] for span in spans if span["kind"] == "tool"] == ["DENIED"]


@pytest.mark.asyncio
async def test_paused_resolver_stream_writes_one_trace(api_db, monkeypatch):
    from src.agent.turn_service import TurnResolver

    async def paused(_self, *_args, **_kwargs):
        return TurnResolution(
            intent=TurnIntent(
                kind="new_topic", rewritten="杭州还是东京", confidence=0.4,
                source="fallback",
                ambiguity=Ambiguity(question="去哪里？", options=["杭州", "东京"]),
            ),
            topic=None, topics=[], paused=True,
        )

    monkeypatch.setattr(TurnResolver, "resolve", paused)
    runner = AgentRunner(
        ScriptedLLM([]), PluginHost(await PluginRegistry().load()),
        resolver_llm=ScriptedLLM([]),
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    user = "trace-paused"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json={"message": "杭州还是东京"},
        )
    assert [name for name, _ in parse_sse(response.text)] == [
        "session", "intent", "text_delta", "need_input", "done",
    ]
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "need_input" and rows[0]["first_token_ms"] is None


@pytest.mark.asyncio
async def test_lock_stream_writes_one_trace(api_db):
    store = MySQLConversationStore(api_db)
    user = "trace-lock"
    seed = await store.begin_turn(user, None, "查航班")
    artifact = Artifact(
        id="trace-lock-artifact", renderer="flight-list", title="航班",
        data={"flights": [{"airline": "测试航空", "depart": "09:00", "arrive": "12:00"}]},
        provenance={
            "plugin": "mock", "tool": "search_flights", "demo": True,
            "trip_id": None, "state_version": 0,
            "constraints": constraints_fingerprint("flight-list", None),
        },
    )
    await store.save_artifact(user, seed.conversation_id, seed.turn_index, "f", artifact)
    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(ScriptedLLM([]), None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json={
                "session_id": seed.conversation_id,
                "lock": {"artifact_id": artifact.id, "item_index": 0},
            },
        )
    assert response.status_code == 200
    assert parse_sse(response.text)[-1] == ("done", {"reason": "completed"})
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    assert rows[0]["request_kind"] == "lock"
    assert rows[0]["outcome"] == "completed"
    assert rows[0]["first_token_ms"] is not None


@pytest.mark.asyncio
async def test_error_path_and_failing_trace_store_do_not_change_chat(api_db, caplog):
    class BoomError(Exception):
        status_code = 503

    class BrokenTraceStore:
        async def save(self, _row):
            raise RuntimeError("trace storage offline")

    runner = AgentRunner(ScriptedLLM([BoomError("provider down")]), PluginHost(await PluginRegistry().load()))
    app.dependency_overrides[get_agent_runner] = lambda: runner
    app.dependency_overrides[get_trace_store] = lambda: BrokenTraceStore()
    user = "trace-error"
    with caplog.at_level(logging.WARNING, logger="tripflow"):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
                json={"message": "hello"},
            )
    assert parse_sse(response.text)[-1][0] == "error"
    assert any(
        "turn trace persist failed: RuntimeError" in record.getMessage()
        for record in caplog.records
    )
    assert await _trace_rows(api_db, user) == []


@pytest.mark.asyncio
async def test_error_trace_records_error_outcome(api_db):
    class BoomError(Exception):
        status_code = 503

    runner = AgentRunner(ScriptedLLM([BoomError("provider down")]), PluginHost(await PluginRegistry().load()))
    app.dependency_overrides[get_agent_runner] = lambda: runner
    user = "trace-error-outcome"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json={"message": "hello"},
        )
    assert parse_sse(response.text)[-1][0] == "error"
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "error" and rows[0]["error_code"] == "llm_error"


@pytest.mark.asyncio
async def test_privacy_canary_from_input_tool_args_and_credentials_is_absent(api_db, monkeypatch):
    canary = "CANARY-DO-NOT-PERSIST-7f21"
    monkeypatch.setenv("TRIPFLOW_SECRET_KEY", "test-observability-secret")
    await AuthStore(api_db).save_credentials(
        "trace-privacy", "privacy-plugin", {"token": canary},
    )
    registry = await PluginRegistry().load()
    llm = _TracingLLM([
        call("flight_hotel_mock__search_flights", {
            "origin": "上海", "dest": "东京", "note": canary,
        }, "privacy-call"),
        "已查询。",
    ])
    runner = AgentRunner(llm, PluginHost(registry), AgentConfig(max_steps=3))
    app.dependency_overrides[get_agent_runner] = lambda: runner
    user = "trace-privacy"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json={"message": f"查询 {canary}"},
        )
    assert response.status_code == 200
    rows = await _trace_rows(api_db, user)
    assert len(rows) == 1
    persisted = json.dumps(rows, ensure_ascii=False, default=str)
    assert canary not in persisted
    assert "note" not in persisted


@pytest.mark.asyncio
async def test_metrics_endpoint_is_own_user_only_and_cli_prints_seeded_table(
    api_db, trip_dsn,
):
    store = TurnTraceStore(api_db)
    now = datetime.now(UTC).replace(tzinfo=None)
    await store.save(_row(
        "metrics-owner", started_at=now, duration_ms=120, first_token_ms=40,
        outcome="completed", total_tokens=20,
        spans=[{"kind": "tool", "name": "a", "status": "OK", "duration_ms": 2}],
    ))
    await store.save(_row(
        "metrics-other", started_at=now, duration_ms=300, first_token_ms=None,
        outcome="error", total_tokens=None,
    ))
    headers = {**HEADERS, "X-User-Id": "metrics-owner"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/agent/metrics?days=7", headers=headers)
    assert response.status_code == 200
    metrics = response.json()
    assert metrics["turns"] == 1
    assert metrics["completion_rate"] == 1
    assert metrics["first_token_ms_p50"] == 40
    assert metrics["tokens_per_turn_average"] == 20
    assert metrics["tool_success_rate"] == 1
    assert metrics["tool_failure_rate"] == 0
    assert metrics["tool_by_status"] == {"OK": 1}
    assert metrics["percentile_method"] == "python_linear_interpolation"

    env = {**os.environ, "TRIPFLOW_MYSQL_DSN": trip_dsn}
    completed = subprocess.run(
        [
            sys.executable, "scripts/metrics_report.py",
            "--days", "365", "--user", "metrics-owner",
        ],
        cwd=os.getcwd(), env=env, text=True, capture_output=True, check=True,
    )
    assert "Agent turn metrics - last 365 days - metrics-owner" in completed.stdout
    assert "| turns" in completed.stdout and "1" in completed.stdout
    assert "completion_rate" in completed.stdout and "100.0%" in completed.stdout
    assert "tokens_per_turn average" in completed.stdout
    assert "tool_failure_rate" in completed.stdout
    assert "Tools by status:" in completed.stdout and "OK: 1" in completed.stdout


@pytest.mark.asyncio
async def test_trace_store_never_creates_missing_user_outside_dev(
    trip_pool, monkeypatch, caplog,
):
    monkeypatch.setenv("TRIPFLOW_ENV", "production")
    missing_user = "trace-missing-production-user"
    with caplog.at_level(logging.DEBUG, logger="tripflow"):
        await TurnTraceStore(trip_pool).save(_row(missing_user))
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) AS n FROM users WHERE user_id=%s", (missing_user,))
            user_count = (await cur.fetchone())["n"]
            await cur.execute(
                "SELECT COUNT(*) AS n FROM agent_turn_traces WHERE user_id=%s",
                (missing_user,),
            )
            trace_count = (await cur.fetchone())["n"]
        await conn.commit()
    assert user_count == 0 and trace_count == 0
    assert any(
        "turn trace skipped: user" in record.getMessage()
        for record in caplog.records
    )
