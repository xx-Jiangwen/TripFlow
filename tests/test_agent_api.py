"""``POST /api/agent/chat`` contract tests (design §11.1, §8.8, §14 step 1 acceptance).

Two layers:
* contract tests with an in-memory store and a scripted fake LLM (no MySQL);
* DB-backed tests on the ``tripflow_test`` schema via the real lifespan pool.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from src.agent.loop import AgentConfig, AgentRunner
from src.agent import events as ev
from src.agent.router import get_agent_runner, get_conversation_store
from src.api import app
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from src.trips.router import get_principal
from tests.agent_fakes import MemoryStore, ScriptedLLM, call, parse_sse, write_plugin

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def poi_stub(monkeypatch):
    from src.models import AttractionResult
    from src.providers import osm_provider

    async def fake_search(self, city, interests=None):
        return [AttractionResult(name="浅草寺", category="历史", rating=4.8, duration_min=90, lat=35.7148, lng=139.7967),
                AttractionResult(name="明治神宫", category="历史", rating=4.7, duration_min=60, lat=35.6764, lng=139.6993)]

    monkeypatch.setattr(osm_provider.OsmOverpassProvider, "search_attractions", fake_search)


class Harness:
    def __init__(self, registry, store=None, user="owner-a"):
        self.registry = registry
        self.store = store or MemoryStore()
        self.user = user
        self.llms: list[ScriptedLLM] = []
        self.scripts: list[dict] = []
        self.config = AgentConfig(max_steps=4)

    def script(self, *turns: list) -> "Harness":
        self.scripts.extend({"main": turn} for turn in turns)
        return self

    def script_agents(self, *, main: list, transport: list | None = None,
                      research: list | None = None, planner_factory=None) -> "Harness":
        self.scripts.append({
            "main": main,
            "transport": transport,
            "research": research,
            "planner_factory": planner_factory,
        })
        return self

    def runner(self):
        # FastAPI resolves this dependency even for requests later refused (422/404).
        spec = self.scripts.pop(0) if self.scripts else {"main": []}
        llm = ScriptedLLM(spec.get("main", []))
        self.llms.append(llm)
        children = {
            name: ScriptedLLM(spec[name])
            for name in ("transport", "research") if spec.get(name) is not None
        }
        return AgentRunner(
            llm, PluginHost(self.registry), self.config,
            subagent_llms=children,
            planner_factory=spec.get("planner_factory"),
        )

    def install(self):
        app.dependency_overrides[get_principal] = lambda: self.user
        app.dependency_overrides[get_conversation_store] = lambda: self.store
        app.dependency_overrides[get_agent_runner] = self.runner

    async def post(self, body, headers=HEADERS):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.post("/api/agent/chat", json=body, headers=headers)


@pytest_asyncio.fixture
async def harness():
    h = Harness(await PluginRegistry().load())
    h.install()
    try:
        yield h
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# acceptance: SSE event sequences
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_flights_turn_emits_full_event_sequence_with_demo_artifact(harness):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    task = "查询明天上海到东京的航班"
    harness.script_agents(
        main=[call("delegate_transport", {
            "task": task,
            "context": {"出发地": "上海", "目的地": "东京", "出发日期": tomorrow},
        }), "东京有 3 个演示航班，最低 1200 元。"],
        transport=[call("flight_hotel_mock__search_flights", {"dest": "东京"}, "flight-1"),
                   json.dumps({"status": "OK", "summary": "找到 3 个演示航班", "artifacts": [], "issues": []})],
    )
    resp = await harness.post({"message": "明天上海飞东京有什么航班"})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    names = [e for e, _ in events]
    assert names[:9] == ["session", "intent", "tool_call", "tool_call", "tool_result", "artifact",
                         "tool_result", "text_delta", "text_delta"]
    assert names[-1] == "done"
    tool_calls = [d for e, d in events if e == "tool_call"]
    tool_results = [d for e, d in events if e == "tool_result"]
    assert tool_calls[0]["tool"] == "delegate_transport" and tool_calls[0]["parent_call_id"] is None
    assert tool_calls[1]["tool"] == "flight_hotel_mock__search_flights"
    assert tool_calls[1]["parent_call_id"] == tool_calls[0]["call_id"]
    assert tool_calls[1]["agent"] == "transport"
    assert tool_results[0]["status"] == "OK" and "演示数据" in tool_results[0]["summary"]
    art = next(d for e, d in events if e == "artifact")
    assert art["parent_call_id"] == tool_calls[0]["call_id"]
    assert art["renderer"] == "flight-list" and art["provenance"]["demo"] is True
    assert set(art) >= {"id", "renderer", "title", "data", "provenance"} and "演示数据" in art["title"]
    assert len(art["data"]["flights"]) == 3
    assert dict(events)["done"] == {"reason": "completed"}
    # Persist the nested child step as a tool row for reload. It cannot enter
    # model context because its id is not pending from the parent assistant call.
    rows = harness.store.rows
    assert [r["role"] for r in rows] == ["user", "assistant", "tool", "tool", "assistant"]
    assert [r["seq"] for r in rows] == [0, 1, 2, 3, 4] and {r["turn_index"] for r in rows} == {1}
    child = next(r for r in rows if r["role"] == "tool"
                 and r["tool_calls"].get("parent_call_id"))
    parent = next(r for r in rows if r["role"] == "tool"
                  and not r["tool_calls"].get("parent_call_id"))
    assert child["tool_calls"]["call_id"].startswith(parent["tool_calls"]["call_id"] + ":")
    assert child["tool_calls"]["status"] == "OK"
    assert child["tool_calls"]["args_preview"]
    assert parent["tool_calls"]["args"]["task"] == task
    assert parent["tool_calls"]["status"] == "OK"
    assert parent["tool_calls"]["artifact_id"] is None and art["id"] in parent["content"]
    assert rows[4]["content"] == "东京有 3 个演示航班，最低 1200 元。"
    assert harness.store.artifacts[0]["id"] == art["id"]
    assert harness.store.artifacts[0]["data"]["flights"] == art["data"]["flights"]
    assert "duration_min" not in json.dumps(rows, ensure_ascii=False)   # raw rows only in artifacts


@pytest.mark.asyncio
async def test_agent_chat_refresh_is_forwarded_and_requires_message(
    harness, monkeypatch,
):
    captured: dict[str, object] = {}

    async def run(_self, _messages, recorder, *, context=None, **_kwargs):
        captured["refresh"] = (context or {}).get("refresh")
        recorder.assistant("已重新查询。")
        yield ev.TEXT_DELTA, {"agent": "main", "delta": "已重新查询。"}
        yield ev.DONE, {"reason": "completed"}

    monkeypatch.setattr(AgentRunner, "run", run)
    response = await harness.post({"message": "上海去东京", "refresh": True})
    assert response.status_code == 200
    assert captured["refresh"] is True
    invalid = await harness.post({"refresh": True})
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_answer_to_is_forwarded_with_message_and_rejected_for_other_actions(
    harness, monkeypatch,
):
    captured: dict[str, object] = {}

    async def run(_self, _messages, recorder, *, context=None, **_kwargs):
        captured["answer_to"] = (context or {}).get("answer_to")
        recorder.assistant("我再确认一下日期。")
        yield ev.TEXT_DELTA, {"agent": "main", "delta": "我再确认一下日期。"}
        yield ev.DONE, {"reason": "completed"}

    monkeypatch.setattr(AgentRunner, "run", run)
    response = await harness.post({
        "message": "没认出这个日期",
        "answer_to": "route_date_range",
    })
    assert response.status_code == 200
    assert captured["answer_to"] == "route_date_range"

    invalid_bodies = [
        {
            "confirm": {"call_id": "call-1", "approve": True},
            "answer_to": "route_date_range",
        },
        {
            "lock": {"artifact_id": "artifact-1", "item_index": 0},
            "answer_to": "route_date_range",
        },
        {
            "session_id": "session-1",
            "resume": {"task_id": "task-1", "version": 1},
            "answer_to": "route_date_range",
        },
        {
            "session_id": "session-1",
            "resume": {"task_id": "task-1", "version": 1},
            "message": "继续",
            "answer_to": "route_date_range",
        },
    ]
    for body in invalid_bodies:
        invalid = await harness.post(body)
        assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_acceptance_parallel_transport_and_planner_delegation_sse(harness):
    from src.llm import LLMResponse, ToolCall
    from src.models import DayPlan, Itinerary
    from src.agent.planner import PlannerResult

    class Planner:
        async def run(self, query, **kwargs):
            return PlannerResult(
                request_id=kwargs["request_id"], raw_query=query,
                itinerary=Itinerary(title="东京四日", days=[DayPlan(day_index=1, theme="浅草")]),
            )

    harness.script_agents(
        main=[LLMResponse(tool_calls=[
            ToolCall(id="delegate-transport", name="delegate_transport",
                     arguments=json.dumps({"task": "上海去东京机票",
                                           "context": {"出发地": "上海", "目的地": "东京"}})),
            ToolCall(id="delegate-planner", name="delegate_trip_planner",
                     arguments=json.dumps({"request": "排 4 天", "constraints": {"dest": "东京", "days": 4}})),
        ]), "机票和四日行程都已准备好。"],
        transport=[call("flight_hotel_mock__search_flights",
                        {"origin": "上海", "dest": "东京"}, "transport-call"),
                   json.dumps({"status": "OK", "summary": "找到演示航班", "artifacts": [], "issues": []})],
        planner_factory=lambda: Planner(),
    )
    response = await harness.post({"message": "下周六上海去东京，帮我看机票再排 4 天行程"})
    events = parse_sse(response.text)
    main_calls = [d for e, d in events if e == "tool_call" and d["parent_call_id"] is None]
    assert {d["tool"] for d in main_calls} == {"delegate_transport", "delegate_trip_planner"}
    nested = [d for e, d in events if e == "tool_call" and d["parent_call_id"]]
    assert any(d["tool"] == "flight_hotel_mock__search_flights"
               and d["parent_call_id"] == "delegate-transport" for d in nested)
    artifacts = [d for e, d in events if e == "artifact"]
    assert any(d["renderer"] == "flight-list" and d["provenance"]["demo"] for d in artifacts)
    assert any(d["renderer"] == "itinerary" for d in artifacts)
    assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_poi_turn_emits_map_ready_poi_artifact(harness, poi_stub):
    harness.script_agents(
        main=[call("delegate_research", {"task": "东京寺庙", "context": {}}), "东京有浅草寺等。"],
        research=[call("poi_search__search_pois", {"city": "东京", "interests": ["寺庙"]}, "poi-1"),
                  json.dumps({"status": "OK", "summary": "找到 2 个地点", "artifacts": [], "issues": []})],
    )
    events = parse_sse((await harness.post({"message": "东京有哪些寺庙"})).text)
    art = dict(events)["artifact"]
    assert art["renderer"] == "poi-list" and art["provenance"]["demo"] is False
    assert [(p["name"], p["lat"], p["lng"]) for p in art["data"]["pois"]][0] == ("浅草寺", 35.7148, 139.7967)
    assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_tool_timeout_is_reported_and_reply_mentions_it(tmp_path):
    write_plugin(tmp_path, "slow-poi", server_code="""
        import asyncio
        from mcp.server.mcpserver import MCPServer
        mcp = MCPServer("slow")

        @mcp.tool()
        async def search_pois(city: str) -> str:
            await asyncio.sleep(5)
            return "late"
        """, tripflow={"mount": ["main"], "inProcess": {"svc": "./server.py:mcp"},
                       "servers": {"svc": {"timeoutS": 0.2}},
                       "tools": {"search_pois": {"renderer": "poi-list", "summary": "count"}}})
    h = Harness(await PluginRegistry([tmp_path]).load())
    h.install()
    try:
        h.script([call("slow_poi__search_pois", {"city": "东京"}), "这里是东京的推荐。"])
        events = parse_sse((await h.post({"message": "东京有哪些寺庙"})).text)
    finally:
        app.dependency_overrides.clear()
    d = dict(events)
    assert d["tool_result"]["status"] == "TIMEOUT"
    assert "artifact" not in d
    assert "[TIMEOUT]" in h.llms[0].calls[1]["messages"][-1]["content"]
    reply = "".join(x["delta"] for e, x in events if e == "text_delta")
    assert "超时" in reply
    assert "超时" in h.store.rows[-1]["content"]


# ---------------------------------------------------------------------------
# contract: request shape, auth, csrf, errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"message": "a", "confirm": {"call_id": "c", "approve": True}},
                                  {"message": "   "}, {"message": "a", "extra": 1}, {"session_id": "x"}])
async def test_request_body_must_carry_exactly_one_action(harness, body):
    resp = await harness.post(body)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"
    assert harness.store.rows == []


@pytest.mark.asyncio
async def test_stale_confirm_and_lock_without_session_are_rejected(harness):
    resp = await harness.post({"confirm": {"call_id": "missing", "approve": True}})
    assert resp.status_code == 404
    resp = await harness.post({"lock": {"artifact_id": "a", "item_index": 0}})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_missing_csrf_header_is_403(harness):
    resp = await harness.post({"message": "hi"}, headers={})
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "csrf_failed"


@pytest.mark.asyncio
async def test_login_required(monkeypatch):
    app.dependency_overrides.clear()
    monkeypatch.delenv("TRIPFLOW_ENV", raising=False)
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/agent/chat", json={"message": "hi"},
                                     headers={**HEADERS, "X-User-Id": "forged"})
        assert resp.status_code == 401 and resp.json()["error"]["code"] == "unauthenticated"
    finally:
        app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_mysql_down_returns_503_without_degrading():
    """No pool -> 503 session_store_unavailable before any LLM call (design §8.8)."""
    llm = ScriptedLLM(["should not be called"])
    app.dependency_overrides[get_principal] = lambda: "owner"
    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(llm, None)
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/agent/chat", json={"message": "hi"}, headers=HEADERS)
        assert resp.status_code == 503
        assert resp.json() == {"error": {"code": "session_store_unavailable",
                                         "message": "会话存储暂不可用，请稍后重试", "details": {}}}
        assert llm.calls == []
    finally:
        app.state.trip_pool = previous
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_mysql_unreachable_pool_returns_503():
    """A pool whose acquire fails at the socket level is also 503, not 500."""
    class DeadPool:
        def acquire(self):
            class Ctx:
                async def __aenter__(self):
                    raise OSError("connection refused")

                async def __aexit__(self, *a):
                    return False
            return Ctx()

    app.dependency_overrides[get_principal] = lambda: "owner"
    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(ScriptedLLM([]), None)
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = DeadPool()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/agent/chat", json={"message": "hi"}, headers=HEADERS)
        assert resp.status_code == 503 and resp.json()["error"]["code"] == "session_store_unavailable"
    finally:
        app.state.trip_pool = previous
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_cross_user_conversation_is_404(harness):
    harness.script(["第一轮"])
    sid = dict(parse_sse((await harness.post({"message": "hi"})).text))["session"]["session_id"]
    harness.user = "owner-b"
    harness.install()
    resp = await harness.post({"session_id": sid, "message": "偷看"})
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"
    assert [r["content"] for r in harness.store.rows if r["role"] == "user"] == ["hi"]


@pytest.mark.asyncio
async def test_conversation_rollback_truncates_history_and_next_turn_reuses_index(harness):
    harness.script(["第一轮回答"]).script(["第二轮回答"])
    first = parse_sse((await harness.post({"message": "第一轮问题"})).text)
    first_session = dict(first)["session"]
    sid = first_session["session_id"]
    assert first_session["turn_index"] == 1
    second = parse_sse((await harness.post({"session_id": sid, "message": "第二轮问题"})).text)
    assert dict(second)["session"]["turn_index"] == 2

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            f"/api/agent/conversations/{sid}/rollback",
            json={"turn_index": 2},
            headers=HEADERS,
        )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    user_rows = [row for row in payload["messages"] if row["role"] == "user"]
    assert [row["text"] for row in user_rows] == ["第一轮问题"]
    assert [row["turn_index"] for row in user_rows] == [1]
    assert all(row["turn_index"] < 2 for row in harness.store.rows)

    harness.script(["修改后的回答"])
    follow = parse_sse((await harness.post({
        "session_id": sid, "message": "修改后的问题",
    })).text)
    assert dict(follow)["session"]["turn_index"] == 2
    assert [
        row["content"] for row in harness.store.rows
        if row["role"] == "user" and row["conversation_id"] == sid
    ] == ["第一轮问题", "修改后的问题"]


@pytest.mark.asyncio
async def test_conversation_rollback_rejects_active_turn_and_other_owner(harness):
    from src.agent.turns import TURN_REGISTRY

    harness.script(["回答"])
    events = parse_sse((await harness.post({"message": "第一轮"})).text)
    sid = dict(events)["session"]["session_id"]
    active = TURN_REGISTRY.open(sid)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            busy = await client.post(
                f"/api/agent/conversations/{sid}/rollback",
                json={"turn_index": 1},
                headers=HEADERS,
            )
            assert busy.status_code == 409
            assert busy.json()["error"]["code"] == "turn_in_progress"
    finally:
        TURN_REGISTRY.close(active)

    harness.user = "owner-b"
    harness.install()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        missing = await client.post(
            f"/api/agent/conversations/{sid}/rollback",
            json={"turn_index": 1},
            headers=HEADERS,
        )
    assert missing.status_code == 404
    assert [row["content"] for row in harness.store.rows if row["role"] == "user"] == ["第一轮"]


@pytest.mark.asyncio
async def test_llm_failure_becomes_error_event_and_user_turn_is_kept(harness):
    class QuotaError(Exception):
        status_code = 403

    harness.script([QuotaError("Free quota exhausted sk-should-not-leak")])
    events = parse_sse((await harness.post({"message": "hi"})).text)
    assert [e for e, _ in events] == ["session", "intent", "error"]
    err = events[-1][1]
    assert err["code"] == "llm_error" and "403" in err["message"] and "sk-" not in err["message"]
    assert [r["role"] for r in harness.store.rows] == ["user"]


@pytest.mark.asyncio
async def test_store_failure_mid_turn_is_error_not_done(harness):
    harness.store.fail_on = "artifact"
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    harness.script_agents(
        main=[call("delegate_transport", {
            "task": "查询明天上海到东京的航班",
            "context": {"出发地": "上海", "目的地": "东京", "出发日期": tomorrow},
        }), "好"],
        transport=[call("flight_hotel_mock__search_flights", {"dest": "东京"}, "f1"),
                   json.dumps({"status": "OK", "summary": "找到航班", "artifacts": [], "issues": []})],
    )
    names = [e for e, _ in parse_sse((await harness.post({"message": "明天上海飞东京航班"})).text)]
    assert names[-1] == "error" and "done" not in names and "artifact" not in names


@pytest.mark.asyncio
async def test_second_turn_context_is_assembled_from_stored_history(harness):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    first_message = "明天上海飞东京有什么航班"
    harness.script_agents(
        main=[call("delegate_transport", {
            "task": "查询明天上海到东京的航班",
            "context": {"出发地": "上海", "目的地": "东京", "出发日期": tomorrow},
        }), "有 3 个航班。"],
        transport=[call("flight_hotel_mock__search_flights", {"dest": "东京"}, "f1"),
                   json.dumps({"status": "OK", "summary": "找到 3 个演示数据航班", "artifacts": [], "issues": []})],
    ).script(["大阪也有。"])
    sid = dict(parse_sse((await harness.post({"message": first_message})).text))["session"]["session_id"]
    await harness.post({"session_id": sid, "message": "还有什么推荐"})
    sent = harness.llms[1].calls[0]["messages"]
    assert [m["role"] for m in sent][:2] == ["system", "system"]
    assert any(m["content"] == first_message for m in sent)
    assert sent[-2]["content"] == "还有什么推荐" and sent[-1]["role"] == "system"
    tool_message = next(m for m in sent if m["role"] == "tool")
    assert "演示数据" in tool_message["content"]
    assert "duration_min" not in json.dumps(sent, ensure_ascii=False)  # artifact data never in context
    assert {r["turn_index"] for r in harness.store.rows if r["role"] == "user"} == {1, 2}


@pytest.mark.asyncio
async def test_need_input_is_persisted_and_next_message_resumes(harness):
    from src.models import ParamResult
    from src.agent.planner import PlannerResult

    class IncompletePlanner:
        async def run(self, query, **kwargs):
            from src.state.travel_state import MissingInfo, TravelState
            return PlannerResult(
                request_id=kwargs["request_id"], raw_query=query,
                param_result=ParamResult(complete=False, reply="请问什么时候出发？"),
                travel_state=TravelState(missing=[MissingInfo(field="start_date", question="请问什么时候出发？")]),
            )

    harness.script_agents(
        main=[call("delegate_trip_planner", {"request": "排四天", "constraints": {}}, "plan-1")],
        planner_factory=lambda: IncompletePlanner(),
    ).script(["那就 12 月 20 日出发。"])
    first = parse_sse((await harness.post({"message": "帮我排四天"})).text)
    assert ("need_input", {
        "question": "请问什么时候出发？",
        "options": [],
        "field": "start_date",
        "input_type": "text",
    }) in first
    assert first[-1] == ("done", {"reason": "need_input"})
    sid = dict(first)["session"]["session_id"]
    assert harness.store.pending_need_input[sid]["slot"] == "start_date"
    assert harness.store.pending_need_input[sid]["input_type"] == "text"
    second = parse_sse((await harness.post({
        "session_id": sid, "message": "12 月 20 日出发",
    })).text)
    assert second[-1] == ("done", {"reason": "completed"})
    assert sid not in harness.store.pending_need_input
    assert any(
        m.get("content") == "12 月 20 日出发"
        for m in harness.llms[-1].calls[0]["messages"]
    )


@pytest.mark.asyncio
async def test_typed_need_input_round_trips_through_event_persist_and_detail(
    harness, monkeypatch,
):
    bounds = {"min": "2026-12-21", "max": "2027-12-21"}

    async def run(_self, _messages, recorder, **_kwargs):
        recorder.assistant("请选择日期。")
        yield ev.NEED_INPUT, {
            "question": "哪天出发、哪天返程？",
            "options": [],
            "field": "route_date_range",
            "input_type": "date_range",
            **bounds,
        }
        yield ev.DONE, {"reason": "need_input"}

    monkeypatch.setattr(AgentRunner, "run", run)
    response = await harness.post({"message": "从成都去北京和上海"})
    events = parse_sse(response.text)
    emitted = dict(events)["need_input"]
    assert emitted == {
        "question": "哪天出发、哪天返程？",
        "options": [],
        "field": "route_date_range",
        "input_type": "date_range",
        **bounds,
    }
    sid = dict(events)["session"]["session_id"]
    pending = harness.store.pending_need_input[sid]
    assert pending["slot"] == "route_date_range"
    assert pending["input_type"] == "date_range"
    assert pending["min"] == bounds["min"]
    assert pending["max"] == bounds["max"]

    from src.agent.router import _conversation_payload
    detail = _conversation_payload({
        "id": sid,
        "title": "路线",
        "messages": [],
        "topics": [],
        "pending_need_input": pending,
    })
    assert detail["pending_need_input"] == pending


@pytest.mark.asyncio
async def test_generic_answer_rejected_streams_explanation_and_keeps_pending(
    trip_pool,
):
    from src.agent.store import MySQLConversationStore

    store = MySQLConversationStore(trip_pool)
    user = "generic-rejected-owner"
    first = await store.begin_turn(user, None, "先帮我记一下")
    cid = first.conversation_id
    await store.finish_turn(
        user, cid, first.turn_index,
        [{"role": "assistant", "content": "请补充日期", "tool_calls": None}],
    )
    await store.set_pending_need_input(user, cid, {
        "slot": "date_range",
        "question": "哪段时间出发？",
        "options": [],
        "input_type": "date_range",
    }, turn_index=first.turn_index)
    resolver_context = await store.resolver_context(user, cid)
    h = Harness(await PluginRegistry().load(), store=store, user=user)
    h.install()
    try:
        response = await h.post({
            "session_id": cid,
            "message": "32号",
            "answer_to": "date_range",
        })
        events = parse_sse(response.text)
        names = [name for name, _ in events]
        explanation = "".join(
            str(data.get("delta") or "")
            for name, data in events
            if name == "text_delta" and data.get("agent") == "host"
        )
        need = dict(events)["need_input"]

        assert names.index("text_delta") < names.index("need_input")
        assert explanation == "「32号」不是有效日期，请重新输入。"
        assert h.llms[0].calls == []
        assert need == {
            "question": "哪段时间出发？",
            "options": [],
            "field": "date_range",
            "input_type": "date_range",
            "min": resolver_context.conversation_date.isoformat(),
            "max": (
                resolver_context.conversation_date + timedelta(days=365)
            ).isoformat(),
        }
        assert events[-1] == ("done", {"reason": "need_input"})
        pending = await store.get_pending_need_input(user, cid)
        assert pending["slot"] == "date_range"
        assert pending["question"] == "哪段时间出发？"
        assert pending["min"] == need["min"]
        assert pending["max"] == need["max"]
        conversation = await store.get_conversation(user, cid)
        assert conversation["messages"][-1]["content"] == explanation
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_plugin_missing_args_is_persisted_and_next_message_resumes(harness):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    harness.script_agents(
        main=[call("delegate_transport", {
            "task": "查询明天上海到东京的航班",
            "context": {"出发地": "上海", "目的地": "东京", "出发日期": tomorrow},
        }, "delegate-missing")],
        transport=[call("flight_hotel_mock__search_flights", {}, "flight-missing")],
    ).script(["好的，我会补全信息。"])

    first = parse_sse((await harness.post({
        "message": "明天上海飞东京有什么航班",
    })).text)
    assert any(event == "need_input" for event, _ in first)
    assert first[-1] == ("done", {"reason": "need_input"})
    sid = dict(first)["session"]["session_id"]
    assert harness.store.pending_need_input[sid]["slot"] == "dest"

    second = parse_sse((await harness.post({
        "session_id": sid,
        "message": "目的地是东京",
    })).text)

    assert second[-1] == ("done", {"reason": "completed"})
    assert sid not in harness.store.pending_need_input


@pytest.mark.asyncio
async def test_dismiss_pending_need_input_route_clears_only_the_question(harness):
    turn = await harness.store.begin_turn(harness.user, None, "帮我排行程")
    cid = turn.conversation_id
    await harness.store.set_pending_need_input(harness.user, cid, {
        "slot": "start_date",
        "question": "哪天出发？",
        "options": [],
    })
    await harness.store.set_pending_confirm(harness.user, cid, {
        "call_id": "confirm-1",
        "plugin": "demo",
        "tool": "write",
        "args": {},
    })
    path = f"/api/agent/conversations/{cid}/pending-need-input"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        cleared = await client.delete(path, headers=HEADERS)
        empty = await client.delete(path, headers=HEADERS)
        harness.user = "another-user"
        foreign = await client.delete(path, headers=HEADERS)

    assert cleared.status_code == 200
    assert cleared.json() == {"cleared": True}
    assert cid not in harness.store.pending_need_input
    assert cid in harness.store.pending_confirm
    assert empty.json() == {"cleared": False}
    assert foreign.status_code == 404


# ---------------------------------------------------------------------------
# DB-backed (tripflow_test schema, real lifespan pool)
# ---------------------------------------------------------------------------


def _dev_dsn() -> str:
    from src.trips import db as trip_db

    return trip_db.resolve_dsn()


# Resolved at import, before any test points TRIPFLOW_MYSQL_DSN at tripflow_test.
_DEV_DSN = _dev_dsn()


async def _dev_db_count(table: str) -> int | None:
    import aiomysql

    from src.trips import db as trip_db

    try:
        conn = await aiomysql.connect(**trip_db.parse_dsn(_DEV_DSN), connect_timeout=2)
    except Exception:
        return None
    try:
        async with conn.cursor() as cur:
            await cur.execute(f"SELECT COUNT(*) FROM {table}")
            return (await cur.fetchone())[0]
    finally:
        conn.close()


def trip_db_name(dsn: str) -> str:
    from src.trips import db as trip_db

    return trip_db.parse_dsn(dsn)["db"]


@pytest.fixture
def db_client(trip_pool, trip_dsn, monkeypatch):
    """TestClient whose lifespan pool is on ``tripflow_test`` (not the dev DB)."""
    monkeypatch.setenv("TRIPFLOW_MYSQL_DSN", trip_dsn)
    app.dependency_overrides.clear()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_db_turn_persistence_ownership_and_dev_db_untouched(db_client, trip_pool):
    from tests.conftest import test_dsn
    assert trip_db_name(_DEV_DSN) != trip_db_name(test_dsn())
    before = await _dev_db_count("conversation_messages")
    registry = await PluginRegistry().load()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    task = "查询明天上海到东京的航班"
    scripts = [
        ([call("delegate_transport", {
            "task": task,
            "context": {"出发地": "上海", "目的地": "东京", "出发日期": tomorrow},
        }), "有 3 个演示航班。"],
         [call("flight_hotel_mock__search_flights", {"dest": "东京"}, "f1"),
          json.dumps({"status": "OK", "summary": "找到航班", "artifacts": [], "issues": []})]),
        (["大阪也可以查。"], None),
    ]
    llms: list[ScriptedLLM] = []

    def runner():
        main_script, child_script = scripts.pop(0) if scripts else ([], None)
        llms.append(ScriptedLLM(main_script))
        children = {"transport": ScriptedLLM(child_script)} if child_script is not None else {}
        return AgentRunner(llms[-1], PluginHost(registry), AgentConfig(), subagent_llms=children)

    app.dependency_overrides[get_agent_runner] = runner
    a = {**HEADERS, "X-User-Id": "db-owner-a"}
    r1 = db_client.post("/api/agent/chat", json={"message": "明天上海飞东京有什么航班"}, headers=a)
    assert r1.status_code == 200, r1.text
    ev1 = parse_sse(r1.text)
    assert [e for e, _ in ev1][:6] == ["session", "intent", "tool_call", "tool_call",
                                       "tool_result", "artifact"]
    assert ev1[-1][0] == "done"
    sid, art = dict(ev1)["session"]["session_id"], dict(ev1)["artifact"]

    r2 = db_client.post("/api/agent/chat", json={"session_id": sid, "message": "还有什么推荐"}, headers=a)
    assert parse_sse(r2.text)[-1] == ("done", {"reason": "completed"})
    second_messages = llms[1].calls[0]["messages"]
    assert [m["role"] for m in second_messages][:2] == ["system", "system"]
    assert second_messages[-2]["content"] == "还有什么推荐"
    assert second_messages[-1]["role"] == "system"

    denied = db_client.post("/api/agent/chat", json={"session_id": sid, "message": "偷看"},
                            headers={**HEADERS, "X-User-Id": "db-owner-b"})
    assert denied.status_code == 404

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT turn_index, seq, role, content, tool_calls, summary, user_id "
                              "FROM conversation_messages WHERE conversation_id=%s ORDER BY turn_index, seq", (sid,))
            rows = await cur.fetchall()
            await cur.execute("SELECT id, user_id, turn_index, renderer, data, provenance FROM artifacts "
                              "WHERE conversation_id=%s", (sid,))
            arts = await cur.fetchall()
        await conn.commit()
    assert [(r["turn_index"], r["seq"], r["role"]) for r in rows] == [
        (1, 0, "user"), (1, 1, "assistant"), (1, 2, "tool"), (1, 3, "tool"),
        (1, 4, "assistant"), (2, 0, "user"), (2, 1, "assistant")]
    assert {r["user_id"] for r in rows} == {"db-owner-a"}
    metas = [json.loads(r["tool_calls"]) for r in rows if r["role"] == "tool"]
    child_meta = next(meta for meta in metas if meta.get("parent_call_id"))
    parent_meta = next(meta for meta in metas if not meta.get("parent_call_id"))
    assert child_meta["name"] == "flight_hotel_mock__search_flights"
    assert child_meta["call_id"].startswith(parent_meta["call_id"] + ":")
    assert child_meta["status"] == "OK" and child_meta["args_preview"]
    assert parent_meta["name"] == "delegate_transport"
    assert parent_meta["args"]["task"] == task and parent_meta["artifact_id"] is None
    assert rows[4]["content"] == "有 3 个演示航班。"
    assert "duration_min" not in json.dumps([dict(r) for r in rows], ensure_ascii=False, default=str)
    assert len(arts) == 1 and arts[0]["id"] == art["id"] and arts[0]["renderer"] == "flight-list"
    assert json.loads(arts[0]["provenance"])["demo"] is True and len(json.loads(arts[0]["data"])["flights"]) == 3
    assert await _dev_db_count("conversation_messages") == before   # nothing landed in the dev DB


@pytest.mark.asyncio
async def test_db_store_unit_semantics(trip_pool):
    from src.agent.store import MySQLConversationStore
    from src.trips.errors import NotFound

    store = MySQLConversationStore(trip_pool)
    t1 = await store.begin_turn("u1", None, "你好")
    assert t1.created and t1.turn_index == 1 and t1.history == []
    await store.finish_turn("u1", t1.conversation_id, 1, [{"role": "assistant", "content": "嗨", "tool_calls": None}])
    t2 = await store.begin_turn("u1", t1.conversation_id, "再见")
    assert t2.turn_index == 2 and [r["role"] for r in t2.history] == ["user", "assistant"]
    with pytest.raises(NotFound):
        await store.begin_turn("u2", t1.conversation_id, "x")
    with pytest.raises(NotFound):
        await store.get_artifact("u2", "a_missing")


def test_trip_times_round_trip_through_api(db_client):
    """MySQL TIME rows must become JSON times, never timedelta objects."""
    headers = {**HEADERS, "X-User-Id": "trip-time-owner"}
    trip = db_client.post("/api/trips", json={"title": "定时行程"}, headers=headers)
    assert trip.status_code == 201, trip.text
    trip_id = trip.json()["trip_id"]

    day = db_client.post(f"/api/trips/{trip_id}/days", json={}, headers=headers)
    assert day.status_code == 201, day.text
    day_id = day.json()["day_id"]

    item = db_client.post(
        f"/api/trips/{trip_id}/days/{day_id}/items",
        json={
            "title": "早餐与出发",
            "item_type": "meal",
            "start_time": "09:15:00",
            "end_time": "10:45:30",
        },
        headers=headers,
    )
    assert item.status_code == 201, item.text
    assert item.json()["start_time"] == "09:15"
    assert item.json()["end_time"] == "10:45:30"

    detail = db_client.get(f"/api/trips/{trip_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["items"][0]["start_time"] == "09:15"
    assert detail.json()["items"][0]["end_time"] == "10:45:30"


def test_trip_item_reorder_endpoint_swaps_time_anchors_atomically(db_client):
    """相邻重排走显式 POST；通用 PATCH 的排序语义不受影响。"""
    headers = {**HEADERS, "X-User-Id": "trip-reorder-owner"}
    trip = db_client.post("/api/trips", json={"title": "时间槽"}, headers=headers)
    assert trip.status_code == 201, trip.text
    trip_id = trip.json()["trip_id"]
    day = db_client.post(f"/api/trips/{trip_id}/days", json={}, headers=headers)
    assert day.status_code == 201, day.text
    day_id = day.json()["day_id"]

    def add_item(body):
        response = db_client.post(
            f"/api/trips/{trip_id}/days/{day_id}/items",
            json=body, headers=headers,
        )
        assert response.status_code == 201, response.text
        return response.json()

    early = add_item({
        "title": "地铁", "item_type": "transport",
        "start_time": "08:00", "end_time": "08:30", "duration_min": 30,
    })
    late = add_item({
        "title": "博物馆", "item_type": "poi",
        "start_time": "10:00", "end_time": "11:30", "duration_min": 90,
    })
    payload = {
        "direction": "up",
        "neighbor_item_id": early["item_id"],
        "expected_version": late["version"],
        "neighbor_expected_version": early["version"],
    }
    response = db_client.post(
        f"/api/trips/{trip_id}/items/{late['item_id']}/reorder",
        json=payload, headers=headers,
    )
    assert response.status_code == 200, response.text
    rows = response.json()["items"]
    assert [(row["title"], row["sort_order"]) for row in rows] \
        == [("博物馆", 0), ("地铁", 1)]
    by_title = {row["title"]: row for row in rows}
    assert (
        by_title["博物馆"]["start_time"],
        by_title["博物馆"]["end_time"],
        by_title["博物馆"]["duration_min"],
        by_title["博物馆"]["version"],
    ) == ("08:00", "09:30", 90, 2)
    assert (
        by_title["地铁"]["start_time"],
        by_title["地铁"]["end_time"],
        by_title["地铁"]["duration_min"],
        by_title["地铁"]["version"],
    ) == ("10:00", "10:30", 30, 2)

    # 邻居版本过期时整次动作 409，GET 仍返回上一次的 canonical 数据。
    stale = db_client.post(
        f"/api/trips/{trip_id}/items/{by_title['地铁']['item_id']}/reorder",
        json={
            "direction": "up",
            "neighbor_item_id": by_title["博物馆"]["item_id"],
            "expected_version": by_title["地铁"]["version"],
            "neighbor_expected_version": 1,
        },
        headers=headers,
    )
    assert stale.status_code == 409, stale.text
    detail = db_client.get(f"/api/trips/{trip_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert [(row["title"], row["start_time"], row["version"])
            for row in detail.json()["items"]] == [
        ("博物馆", "08:00", 2),
        ("地铁", "10:00", 2),
    ]

    boundary = db_client.post(
        f"/api/trips/{trip_id}/items/{by_title['博物馆']['item_id']}/reorder",
        json={
            "direction": "up",
            "neighbor_item_id": by_title["地铁"]["item_id"],
            "expected_version": 2,
            "neighbor_expected_version": 2,
        },
        headers=headers,
    )
    assert boundary.status_code == 400, boundary.text
    assert boundary.json()["error"]["code"] == "validation_failed"


def test_fixed_flight_reorder_and_move_endpoints_reject_without_mutation(db_client):
    headers = {**HEADERS, "X-User-Id": "trip-fixed-flight-owner"}
    trip = db_client.post(
        "/api/trips", json={"title": "固定航班"}, headers=headers,
    ).json()
    day_one = db_client.post(
        f"/api/trips/{trip['trip_id']}/days", json={}, headers=headers,
    ).json()
    day_two = db_client.post(
        f"/api/trips/{trip['trip_id']}/days", json={}, headers=headers,
    ).json()
    flight = db_client.post(
        f"/api/trips/{trip['trip_id']}/days/{day_one['day_id']}/items",
        json={
            "title": "东航 MU6644", "item_type": "transport",
            "start_time": "11:50", "notes": "confirmed:flight",
        },
        headers=headers,
    ).json()
    late = db_client.post(
        f"/api/trips/{trip['trip_id']}/days/{day_one['day_id']}/items",
        json={"title": "晚项", "item_type": "poi", "start_time": "15:00"},
        headers=headers,
    ).json()
    before = db_client.get(
        f"/api/trips/{trip['trip_id']}", headers=headers,
    ).json()["items"]

    reorder = db_client.post(
        f"/api/trips/{trip['trip_id']}/items/{late['item_id']}/reorder",
        json={
            "direction": "up", "neighbor_item_id": flight["item_id"],
            "expected_version": late["version"],
            "neighbor_expected_version": flight["version"],
        },
        headers=headers,
    )
    assert reorder.status_code == 400
    assert reorder.json()["error"]["code"] == "validation_failed"
    assert "固定航班" in reorder.json()["error"]["message"]

    moved = db_client.post(
        f"/api/trips/{trip['trip_id']}/items/{flight['item_id']}/move",
        json={"target_day_id": day_two["day_id"]}, headers=headers,
    )
    assert moved.status_code == 400
    assert moved.json()["error"]["code"] == "validation_failed"
    assert "固定航班" in moved.json()["error"]["message"]

    after = db_client.get(
        f"/api/trips/{trip['trip_id']}", headers=headers,
    ).json()["items"]
    assert after == before


@pytest.mark.asyncio
async def test_delegate_child_step_without_artifact_survives_reload(db_client):
    registry = await PluginRegistry().load()
    main = ScriptedLLM([
        call("delegate_research", {"task": "查找缺失卡片", "context": {}}, "delegate-parent"),
        "子任务已结束。",
    ])
    child = ScriptedLLM([
        call("artifact_get", {"id": "missing-artifact"}, "child-error"),
        json.dumps({
            "status": "ERROR",
            "summary": "结果卡片不存在或无权访问",
            "artifacts": [],
            "issues": ["missing"],
        }, ensure_ascii=False),
    ])

    def runner():
        return AgentRunner(
            main, PluginHost(registry), AgentConfig(max_steps=3),
            subagent_llms={"research": child},
        )

    app.dependency_overrides[get_agent_runner] = runner
    headers = {**HEADERS, "X-User-Id": "delegate-reload-owner"}
    response = db_client.post(
        "/api/agent/chat", json={"message": "查一个不存在的卡片"}, headers=headers,
    )
    assert response.status_code == 200, response.text
    sid = dict(parse_sse(response.text))["session"]["session_id"]

    detail = db_client.get(f"/api/agent/conversations/{sid}", headers=headers)
    assert detail.status_code == 200, detail.text
    tool_rows = [row for row in detail.json()["messages"] if row["role"] == "tool"]
    child_rows = [
        step
        for row in tool_rows
        for step in row["tool_steps"]
        if step["call_id"].startswith("delegate-parent:")
    ]
    assert len(child_rows) == 1
    child_step = child_rows[0]
    assert child_step["parent_call_id"] == "delegate-parent"
    assert child_step["tool"] == "artifact_get"
    assert "missing-artifact" in child_step["args_preview"]
    assert child_step["status"] == "ERROR"
    assert "不存在" in child_step["summary"]
    assert isinstance(child_step["duration_ms"], int)
    assert child_step["artifact"] is None


@pytest.mark.asyncio
async def test_db_conversation_list_read_rename_delete_and_ownership(
    db_client, trip_pool, trip_dsn, monkeypatch,
):
    """The sidebar APIs are authenticated, owner-scoped, and preserve cards."""
    monkeypatch.delenv("TRIPFLOW_ENV", raising=False)
    monkeypatch.setenv("TRIPFLOW_COOKIE_SECURE", "0")
    monkeypatch.setenv("TRIPFLOW_MYSQL_DSN", trip_dsn)
    cid, seed_user = await _seed_sidebar_conversation(trip_pool)
    try:
        client = db_client
        registered = client.post(
            "/api/auth/register",
            json={"email": "sidebar@example.com", "password": "correct horse battery"},
            headers=HEADERS,
        )
        assert registered.status_code == 201, registered.text
        user_id = registered.json()["user_id"]
        await _retarget_conversation(trip_pool, seed_user, user_id)

        assert client.get("/api/agent/conversations").status_code == 403
        listed = client.get("/api/agent/conversations", headers=HEADERS)
        assert listed.status_code == 200, listed.text
        body = listed.json()["conversations"]
        assert body == [{
            "id": cid,
            "title": "东京四日",
            "updated_at": body[0]["updated_at"],
            "topic_count": 1,
            "has_pending": True,
        }]
        assert client.get(
            "/api/agent/conversations", params={"q": "京都"}, headers=HEADERS,
        ).json() == {"conversations": []}
        assert client.get(
            "/api/agent/conversations", params={"q": "东京"}, headers=HEADERS,
        ).json()["conversations"][0]["id"] == cid

        detail = client.get(f"/api/agent/conversations/{cid}", headers=HEADERS)
        assert detail.status_code == 200, detail.text
        payload = detail.json()
        assert payload["topics"] == [{
            "id": payload["topics"][0]["id"],
            "title": "东京四日",
            "trip_id": None,
            "status": "active",
        }]
        user_row = next(row for row in payload["messages"] if row["role"] == "user")
        assert user_row["intent"]["kind"] == "new"
        tool_row = next(row for row in payload["messages"] if row["role"] == "tool")
        assert tool_row["tool_steps"][0]["call_id"] == "parent-call"
        assert tool_row["tool_steps"][0]["parent_call_id"] is None
        assert tool_row["tool_steps"][1]["call_id"] == "parent-call:child-call"
        assert tool_row["tool_steps"][1]["parent_call_id"] == "parent-call"
        artifact = tool_row["tool_steps"][1]["artifact"]
        assert artifact["renderer"] == "flight-list"
        assert artifact["provenance"]["demo"] is True
        assert artifact["data"]["flights"][0]["price_cny"] == 1200
        assert payload["pending_need_input"]["slot"] == "start_date"

        renamed = client.patch(
            f"/api/agent/conversations/{cid}",
            json={"title": "东京行程"},
            headers=HEADERS,
        )
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "东京行程"
        owner_token = client.cookies.get("tripflow_session")
        client.cookies.clear()
        other_registered = client.post(
            "/api/auth/register",
            json={"email": "sidebar-other@example.com", "password": "correct horse battery"},
            headers=HEADERS,
        )
        assert other_registered.status_code == 201
        assert client.get(f"/api/agent/conversations/{cid}", headers=HEADERS).status_code == 404
        assert client.patch(
            f"/api/agent/conversations/{cid}", json={"title": "steal"}, headers=HEADERS,
        ).status_code == 404
        assert client.delete(f"/api/agent/conversations/{cid}", headers=HEADERS).status_code == 404
        client.cookies.clear()
        deleted = client.delete(
            f"/api/agent/conversations/{cid}",
            headers={**HEADERS, "Cookie": f"tripflow_session={owner_token}"},
        )
        assert deleted.status_code == 204
        assert client.get(
            f"/api/agent/conversations/{cid}",
            headers={**HEADERS, "Cookie": f"tripflow_session={owner_token}"},
        ).status_code == 404
    finally:
        app.dependency_overrides.clear()


async def _seed_sidebar_conversation(pool) -> tuple[str, str]:
    from src.agent.store import MySQLConversationStore
    from src.plugin_host.outcome import Artifact

    owner = "sidebar-owner"
    store = MySQLConversationStore(pool)
    turn = await store.begin_turn(owner, None, "东京有什么航班")
    await store.record_turn_intent(
        owner, turn.conversation_id, turn.turn_index,
        topic_id=None, trip_id=None,
        intent={"kind": "new", "rewritten": "东京有什么航班"},
    )
    topic = await store.create_topic(
        owner, turn.conversation_id, turn_index=turn.turn_index, title="东京四日",
    )
    await store.finish_turn(
        owner, turn.conversation_id, turn.turn_index,
        [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "parent-call", "name": "delegate_transport", "arguments": "{}"},
            ]},
            {"role": "tool", "content": "找到航班", "summary": "找到 1 个演示航班",
             "tool_calls": {
                 "call_id": "parent-call",
                 "name": "flight_hotel_mock__search_flights",
                 "args": {"dest": "东京"}, "status": "OK",
                 "artifact_id": None, "duration_ms": 12,
             }},
            {"role": "assistant", "content": "找到一个演示航班。", "tool_calls": None},
        ],
        topic_id=topic["topic_id"], trip_id=None,
    )
    await store.save_artifact(
        owner, turn.conversation_id, turn.turn_index, "parent-call:child-call",
        Artifact(
            id="artifact-sidebar",
            renderer="flight-list",
            title="【演示数据】东京航班",
            data={"flights": [{
                "airline": "春秋航空", "depart": "06:30", "arrive": "11:00",
                "price_cny": 1200, "link": "https://example.test/flight",
            }]},
            provenance={
                "plugin": "flight-hotel-mock", "tool": "search_flights",
                "demo": True,
            },
        ),
    )
    await store.set_pending_need_input(owner, turn.conversation_id, {
        "slot": "start_date", "question": "什么时候出发？", "options": [],
    }, turn_index=turn.turn_index)
    return turn.conversation_id, owner


async def _retarget_conversation(pool, old_user: str, new_user: str) -> None:
    """The seed helper is reusable, but auth registration creates a new id."""
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (new_user,))
            for table in ("conversation_messages", "conversation_topics", "artifacts",
                          "conversations"):
                await cur.execute(
                    f"UPDATE {table} SET user_id=%s WHERE user_id=%s",
                    (new_user, old_user),
                )
        await conn.commit()


@pytest.mark.asyncio
async def test_store_dismiss_pending_need_input_is_fenced_by_ownership_only(trip_pool):
    from src.agent.store import ConversationNotFound, MySQLConversationStore

    store = MySQLConversationStore(trip_pool)
    owner = "dismiss-need-input-owner"
    turn = await store.begin_turn(owner, None, "帮我排行程")
    cid = turn.conversation_id
    await store.set_pending_need_input(owner, cid, {
        "slot": "start_date",
        "question": "哪天出发？",
        "options": [],
    }, turn_index=turn.turn_index)
    await store.set_pending_confirm(owner, cid, {
        "call_id": "confirm-pending",
        "plugin": "demo",
        "tool": "write",
        "args": {},
    }, turn_index=turn.turn_index)

    assert await store.dismiss_pending_need_input(owner, cid) is True
    conversation = await store.get_conversation(owner, cid)
    assert conversation["pending_need_input"] is None
    assert conversation["pending_confirm"]["call_id"] == "confirm-pending"
    assert await store.dismiss_pending_need_input(owner, cid) is False

    assert await store.set_pending_memory_question(owner, cid, {
        "kind": "memory",
        "question": "以后还接受这个偏好吗？",
        "options": ["接受", "不接受"],
    }) is True
    assert await store.dismiss_pending_need_input(owner, cid) is True
    assert await store.get_pending_need_input(owner, cid) is None

    with pytest.raises(ConversationNotFound):
        await store.dismiss_pending_need_input("other-owner", cid)


@pytest.mark.asyncio
async def test_store_rollback_deletes_turn_rows_artifacts_pending_and_restores_pointer(trip_pool):
    from src.agent.store import MySQLConversationStore
    from src.plugin_host.outcome import Artifact

    store = MySQLConversationStore(trip_pool)
    owner = "rollback-store-owner"
    turn1 = await store.begin_turn(owner, None, "第一轮")
    cid = turn1.conversation_id
    topic1 = await store.create_topic(
        owner, cid, turn_index=1, title="北京旅行", destination="北京",
    )
    await store.record_turn_intent(
        owner, cid, 1,
        topic_id=topic1["topic_id"], trip_id=topic1["trip_id"],
        intent={"kind": "new", "rewritten": "第一轮"},
    )
    await store.finish_turn(
        owner, cid, 1,
        [{"role": "assistant", "content": "第一轮回答", "tool_calls": None}],
        topic_id=topic1["topic_id"], trip_id=topic1["trip_id"],
    )
    artifact1_id = f"rollback-artifact-1-{owner}"
    await store.save_artifact(
        owner, cid, 1, "call-1",
        Artifact(
            id=artifact1_id, renderer="markdown", title="第一轮卡片",
            data={"text": "第一轮"}, provenance={"plugin": "demo"},
        ),
    )

    turn2 = await store.begin_turn(owner, cid, "第二轮")
    assert turn2.turn_index == 2
    topic2 = await store.create_topic(
        owner, cid, turn_index=2, title="上海旅行", destination="上海",
    )
    await store.record_turn_intent(
        owner, cid, 2,
        topic_id=topic2["topic_id"], trip_id=topic2["trip_id"],
        intent={"kind": "switch", "rewritten": "第二轮"},
    )
    await store.finish_turn(
        owner, cid, 2,
        [{"role": "assistant", "content": "第二轮回答", "tool_calls": None}],
        topic_id=topic2["topic_id"], trip_id=topic2["trip_id"],
    )
    artifact2_id = f"rollback-artifact-2-{owner}"
    await store.save_artifact(
        owner, cid, 2, "call-2",
        Artifact(
            id=artifact2_id, renderer="markdown", title="第二轮卡片",
            data={"text": "第二轮"}, provenance={"plugin": "demo"},
        ),
    )
    await store.set_pending_need_input(owner, cid, {
        "slot": "start_date", "question": "哪天出发？", "options": [],
    }, turn_index=2)
    await store.set_route_draft(owner, cid, {"pending": "start_date"}, turn_index=2)
    task = await store.create_task(
        owner, cid, origin_turn_index=2, origin_text="第二轮",
    )

    before = await store.get_conversation(owner, cid)
    doomed_ids = [
        str(row["id"]) for row in before["messages"] if row["turn_index"] == 2
    ]
    assert len(doomed_ids) >= 2

    await store.rollback_turn(owner, cid, 2)

    after = await store.get_conversation(owner, cid)
    assert [row["content"] for row in after["messages"] if row["role"] == "user"] == [
        "第一轮",
    ]
    assert all(row["turn_index"] == 1 for row in after["messages"])
    assert [artifact["id"] for artifact in after["artifacts"]] == [artifact1_id]
    assert after["pending_need_input"] is None
    assert after["pending_confirm"] is None
    assert after["paused_task"] is None
    assert await store.get_route_draft(owner, cid) is None
    assert [topic["topic_id"] for topic in after["topics"]] == [topic1["topic_id"]]

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT current_topic_id, current_trip_id, fence_turn "
                "FROM conversations WHERE id=%s AND user_id=%s",
                (cid, owner),
            )
            row = await cur.fetchone()
            assert row["current_topic_id"] == topic1["topic_id"]
            assert row["current_trip_id"] == topic1["trip_id"]
            assert int(row["fence_turn"]) == 1

            await cur.execute(
                "SELECT archived_at FROM trips WHERE trip_id=%s AND user_id=%s",
                (topic2["trip_id"], owner),
            )
            removed_trip = await cur.fetchone()
            assert removed_trip is not None and removed_trip["archived_at"] is not None

            await cur.execute(
                "SELECT COUNT(*) AS c FROM agent_tasks WHERE task_id=%s",
                (task["task_id"],),
            )
            assert int((await cur.fetchone())["c"]) == 0

            placeholders = ",".join(["%s"] * len(doomed_ids))
            await cur.execute(
                f"SELECT COUNT(*) AS c FROM outbox WHERE aggregate='conv_messages' "
                f"AND op='delete' AND aggregate_id IN ({placeholders})",
                tuple(doomed_ids),
            )
            assert int((await cur.fetchone())["c"]) == len(doomed_ids)
            await cur.execute(
                "SELECT COUNT(*) AS c FROM outbox WHERE aggregate='conv_topics' "
                "AND op='delete' AND aggregate_id=%s",
                (topic2["topic_id"],),
            )
            assert int((await cur.fetchone())["c"]) == 1
        await conn.commit()
