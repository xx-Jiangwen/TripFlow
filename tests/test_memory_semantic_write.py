"""End-to-end semantic candidate write boundary (offline fake models)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import get_agent_runner
from src.api import app
from src.memory.store import MemoryStore
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, parse_sse

HEADERS = {
    "X-Requested-With": "XMLHttpRequest",
    "X-User-Id": "semantic-preference-owner",
}


@pytest_asyncio.fixture
async def api_pool(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides.clear()
    try:
        yield trip_pool
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous


def _response(
    message: str,
    *,
    candidates: list[dict[str, Any]] | None = None,
    patches: list[dict[str, Any]] | None = None,
) -> str:
    return json.dumps({
        "intent": "update_state",
        "topic_target": "current",
        "rewritten": message,
        "patches": patches or [],
        "clarification": None,
        "confidence": 0.95,
        "evidence": [],
        "guide_queries": [],
        "related": [],
        "needs_history": False,
        "preference_candidates": candidates or [],
    }, ensure_ascii=False)


def _candidate(
    category: str,
    value: Any,
    quote: str,
    *,
    explicit: bool,
    confidence: float = 0.95,
) -> dict[str, Any]:
    return {
        "category": category,
        "value": value,
        "evidence": {"quote": quote, "source": "user"},
        "explicit": explicit,
        "confidence": confidence,
        "correction": False,
    }


async def _runner(resolver_response: str, memory_llm: ScriptedLLM | None = None):
    registry = await PluginRegistry().load()
    resolver = ScriptedLLM([resolver_response])
    runner = AgentRunner(
        ScriptedLLM(["好的。"]), PluginHost(registry), AgentConfig(),
        resolver_llm=resolver,
        memory_llm=memory_llm or ScriptedLLM([]),
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    return runner


async def _post(message: str) -> list[tuple[str, Any]]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers=HEADERS, json={"message": message},
        )
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


@pytest.mark.asyncio
async def test_only_semantic_parser_candidates_are_written_once(api_pool):
    message = "我不吃海鲜，可能比较喜欢摄影"
    extractor = ScriptedLLM([])
    await _runner(_response(message, candidates=[
        _candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜", explicit=True),
        _candidate(
            "interest", {"description": "摄影"}, "可能比较喜欢摄影",
            explicit=False, confidence=0.6,
        ),
    ]), extractor)
    events = await _post(message)
    assert any(name == "done" for name, _ in events)
    store = MemoryStore(api_pool)
    active = await store.list_items(HEADERS["X-User-Id"], status="active")
    proposed = await store.list_items(HEADERS["X-User-Id"], status="proposed")
    assert [(row.category, row.status) for row in active] == [("diet", "active")]
    assert [(row.category, row.status) for row in proposed] == [("interest", "proposed")]
    assert extractor.calls == []


@pytest.mark.asyncio
async def test_boundary_rejection_blocks_all_candidate_writes(api_pool):
    message = "2099年1月1日出发，我不吃海鲜"
    await _runner(_response(
        message,
        candidates=[
            _candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜", explicit=True),
        ],
        patches=[{
            "target": "travel_state",
            "field": "start_date",
            "operation": "set",
            "value": "2099-01-01",
            "evidence": {"quote": "2099年1月1日出发", "source": "user"},
            "explicit": True,
        }],
    ))
    events = await _post(message)
    assert any(name == "need_input" for name, _ in events)
    assert await MemoryStore(api_pool).list_items(HEADERS["X-User-Id"]) == []


@pytest.mark.asyncio
async def test_failed_semantic_parse_cannot_write_through_any_legacy_path(api_pool):
    extractor = ScriptedLLM([RuntimeError("must not be called")])
    await _runner("not json", extractor)
    events = await _post("我不吃海鲜，同行 1 人，大床房")
    assert any(name == "done" for name, _ in events)
    assert await MemoryStore(api_pool).list_items(HEADERS["X-User-Id"]) == []
    assert extractor.calls == []
