"""Step 2 acceptance tests: delegation, confirmation, locks, and remote MCP."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from src.agent.actions import save_itinerary_artifact
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.provenance import constraints_fingerprint
from src.agent.router import AgentChatRequest, get_agent_runner
from src.agent.route_itinerary import compose_final_itinerary
from src.agent.store import MySQLConversationStore
from src.agent.transcript import TurnRecorder
from src.api import app
from src.llm import LLMResponse, ToolCall
from src.models import DayPlan, Itinerary, PlanItem
from src.plugin_host.auth import AuthStore
from src.plugin_host.cache import clear_plugin_state, get_tool_result_cache
from src.plugin_host.outcome import Artifact, ToolStatus, failure
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost, close_remote_sessions
from src.progress import init_progress, set_step_active
from src.trips.router import get_principal
from src.trips.service import TripService
from src.trips.store import TripStore
from tests.agent_fakes import MCP_JSON, PLUGIN_JSON, ScriptedLLM, call, parse_sse, write_plugin

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class Planner:
    def __init__(self, *, complete: bool = True, error: bool = False):
        self.complete = complete
        self.error = error
        self.calls: list[dict] = []

    async def run(self, query, **kwargs):
        from src.models import DayPlan, IntentResult, IntentType, Itinerary, ParamResult
        from src.agent.planner import PlannerResult

        self.calls.append({"query": query, **kwargs})
        init_progress(kwargs["request_id"])
        set_step_active(kwargs["request_id"], 3, "正在规划逐日行程")
        await asyncio.sleep(0.08)
        if not self.complete:
            return PlannerResult(
                request_id=kwargs["request_id"], raw_query=query,
                intent_result=IntentResult(intent=IntentType.TRAVEL, reply=""),
                param_result=ParamResult(complete=False, reply="还需要出发日期"),
            )
        itinerary = Itinerary(
            title="东京四日",
            days=[DayPlan(day_index=1, theme="浅草")],
            status="error" if self.error else "ok",
        )
        return PlannerResult(
            request_id=kwargs["request_id"], raw_query=query,
            intent_result=IntentResult(intent=IntentType.TRAVEL, reply=""),
            itinerary=itinerary,
        )


@pytest.mark.asyncio
async def test_parallel_delegates_emit_nested_tools_and_planner_progress():
    registry = await PluginRegistry().load()
    travel_date = (date.today() + timedelta(days=12)).isoformat()
    main_llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="delegate-flight", name="delegate_transport",
                         arguments=json.dumps({"task": f"{travel_date} 上海去东京机票",
                                               "context": {"出发地": "上海", "目的地": "东京", "出发日期": travel_date}})),
            ToolCall(id="delegate-plan", name="delegate_trip_planner",
                     arguments=json.dumps({"request": "排 4 天", "constraints": {"dest": "东京", "days": 4}})),
        ]),
        "机票与行程都已准备好。",
    ])
    transport = ScriptedLLM([
            call("flight_hotel_mock__search_flights", {
                "origin": "上海", "dest": "东京", "date": travel_date,
            }, "flight-call"),
        json.dumps({"status": "OK", "summary": "找到演示航班", "artifacts": [], "issues": []}),
    ])
    planner = Planner()
    runner = AgentRunner(
        main_llm, PluginHost(registry), AgentConfig(max_steps=3, max_parallel_tool_calls=2),
        subagent_llms={"transport": transport},
        planner_factory=lambda: planner,
    )
    recorder = TurnRecorder()
    events = [item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": f"{travel_date} 上海去东京，看机票再排 4 天"}],
        recorder, context={"user_id": "u1", "conversation_id": "c1"},
    )]
    names = [name for name, _ in events]
    assert names.count("progress") >= 1
    parent_calls = {d["tool"]: d for e, d in events if e == "tool_call" and d["parent_call_id"] is None}
    assert set(parent_calls) == {"delegate_transport", "delegate_trip_planner"}
    nested = [d for e, d in events if e == "tool_call" and d["parent_call_id"]]
    assert any(d["tool"] == "flight_hotel_mock__search_flights" for d in nested)
    artifacts = [d for e, d in events if e == "artifact"]
    assert any(a["renderer"] == "flight-list" and a["provenance"]["demo"] for a in artifacts)
    assert any(a["renderer"] == "itinerary" for a in artifacts)
    assert planner.calls[0]["skip_transport"] is True
    assert len(main_llm.calls) == 2


@pytest.mark.asyncio
async def test_subagent_tool_menu_never_contains_delegate_tools():
    registry = await PluginRegistry().load()
    child = ScriptedLLM([json.dumps({"status": "OK", "summary": "无需工具", "artifacts": [], "issues": []})])
    runner = AgentRunner(
        ScriptedLLM([
            call("delegate_research", {"task": "东京景点", "context": {}}, "research-1"),
            "收到",
        ]),
        PluginHost(registry), AgentConfig(max_steps=2), subagent_llms={"research": child},
    )
    _ = [item async for item in runner.run([{"role": "user", "content": "东京景点"}], TurnRecorder())]
    tool_names = {tool["function"]["name"] for tool in child.calls[0]["tools"]}
    assert tool_names == {
        "poi_search__search_pois",
        "guide_search__search_guides",
        "artifact_get",
        "load_skill",
    }
    assert not any(name.startswith("delegate_") for name in tool_names)


@pytest.mark.asyncio
async def test_planner_need_input_ends_turn_in_host_code():
    main = ScriptedLLM([
        call("delegate_trip_planner", {"request": "排四天", "constraints": {}}, "plan-1"),
        "这条回复不应出现",
    ])
    runner = AgentRunner(main, PluginHost(await PluginRegistry().load()), AgentConfig(max_steps=3),
                         planner_factory=lambda: Planner(complete=False))
    events = [item async for item in runner.run([{"role": "user", "content": "排四天"}], TurnRecorder())]
    assert ("need_input", {
        "question": "还需要出发日期", "options": [], "input_type": "text",
    }) in events
    assert events[-1] == ("done", {"reason": "need_input"})
    assert len(main.calls) == 1


@pytest.mark.asyncio
async def test_planner_error_itinerary_is_error_not_success():
    main = ScriptedLLM([call("delegate_trip_planner", {"request": "排四天", "constraints": {}}, "plan-1"),
                        "规划失败"])
    runner = AgentRunner(main, PluginHost(await PluginRegistry().load()), AgentConfig(max_steps=3),
                         planner_factory=lambda: Planner(error=True))
    events = [item async for item in runner.run([{"role": "user", "content": "排四天"}], TurnRecorder())]
    result = next(d for e, d in events if e == "tool_result" and d["call_id"] == "plan-1")
    assert result["status"] == "ERROR"
    assert not [d for e, d in events if e == "artifact" and d["renderer"] == "itinerary"]


@pytest.mark.asyncio
async def test_planner_result_includes_compact_itinerary_digest():
    from src.models import DayPlan, Itinerary, PlanItem
    from src.agent.planner import PlannerResult

    class DigestPlanner:
        async def run(self, query, **kwargs):
            return PlannerResult(
                request_id=kwargs["request_id"],
                raw_query=query,
                itinerary=Itinerary(
                    title="北京两日",
                    total_cost_estimate=1888.5,
                    days=[
                        DayPlan(
                            day_index=1,
                            theme="皇城漫步",
                            date="2026-12-18",
                            items=[
                                PlanItem(
                                    type="poi",
                                    name=f"景点 {index}",
                                    time=f"{8 + index:02d}:00",
                                    source="search:test",
                                )
                                for index in range(10)
                            ],
                        ),
                        DayPlan(
                            day_index=2,
                            theme="胡同寻味",
                            items=[
                                PlanItem(
                                    type="meal",
                                    name="胡同早餐",
                                    time="09:00",
                                    source="search:test",
                                ),
                                PlanItem(
                                    type="poi",
                                    name="什刹海",
                                    time=None,
                                    source="search:test",
                                ),
                            ],
                        ),
                    ],
                ),
            )

    main = ScriptedLLM([
        call("delegate_trip_planner", {"request": "北京两天"}, "plan-digest"),
        "已根据行程摘要回答。",
    ])
    runner = AgentRunner(
        main,
        PluginHost(await PluginRegistry().load()),
        AgentConfig(max_steps=3),
        planner_factory=lambda: DigestPlanner(),
    )
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "排北京两天"}],
            recorder,
        )
    ]

    tool_message = next(
        message for message in main.calls[1]["messages"]
        if message.get("role") == "tool" and message.get("tool_call_id") == "plan-digest"
    )
    content = tool_message["content"]
    report_text, digest = content.split("\n\n", 1)
    report = json.loads(report_text[len("[DELEGATE] "):])
    assert report["summary"] == "已生成2天行程"
    assert len(report["artifacts"]) == 1
    assert "行程摘要：《北京两日》；总费用 ¥1888.5" in digest
    assert "第1天 皇城漫步（2026-12-18）" in digest
    assert "08:00 景点 0" in digest
    assert "…等 10 项" in digest
    assert "第2天 胡同寻味（日期未定）" in digest
    assert "09:00 胡同早餐" in digest
    assert "以上行程卡片已展示给用户" in digest
    assert "无需再次读取卡片" in digest
    day_lines = [line for line in digest.splitlines() if line.startswith("第")]
    assert len(day_lines) == 2
    assert all(len(line) <= 150 for line in day_lines)
    assert any(
        row["role"] == "tool" and "行程摘要" in row["content"]
        for row in recorder.rows
    )
    result = next(
        data for event, data in events
        if event == "tool_result" and data.get("call_id") == "plan-digest"
    )
    assert result["summary"] == "已生成2天行程"
    assert any(event == "artifact" and data["renderer"] == "itinerary"
               for event, data in events)


def _itinerary_artifact(artifact_id: str = "a_itinerary") -> Artifact:
    return Artifact(
        id=artifact_id, renderer="itinerary", title="东京两日",
        data={"itinerary": {
            "title": "东京两日",
            "days": [{
                "day_index": 1, "theme": "浅草", "date": "2026-12-20",
                "items": [{"type": "poi", "name": "浅草寺", "time": "09:00", "lat": 35.7148, "lng": 139.7967}],
            }],
        }},
        provenance={"plugin": "trip_planner", "tool": "plan", "demo": False, "fallback": False},
    )


def test_save_itinerary_action_is_exclusive_and_requires_session():
    with pytest.raises(ValueError):
        AgentChatRequest(save_itinerary={"artifact_id": "card"})
    with pytest.raises(ValueError):
        AgentChatRequest(
            session_id="s",
            message="同时发送",
            save_itinerary={"artifact_id": "card"},
        )
    with pytest.raises(ValueError):
        AgentChatRequest(
            session_id="s",
            save_itinerary={"artifact_id": "card", "unexpected": True},
        )
    with pytest.raises(ValueError):
        AgentChatRequest(
            session_id="s",
            resume={"task_id": "task", "version": 1},
            save_itinerary={"artifact_id": "card"},
        )


@pytest.mark.asyncio
async def test_structured_save_itinerary_confirms_then_persists_single_and_final_cards(
    api_db,
):
    pool = api_db
    registry = await PluginRegistry().load()
    store = MySQLConversationStore(pool)
    user = "structured-save-user"
    seed = await store.begin_turn(user, None, "准备行程")
    single = _itinerary_artifact("a_structured_single")
    final = Artifact(
        id="a_structured_final",
        renderer="itinerary",
        title="成都→重庆 · 最终版",
        data={"itinerary": {
            "title": "成都→重庆 · 最终版",
            "days": [
                {
                    "day_index": 1,
                    "city": "成都",
                    "date": "2026-12-28",
                    "theme": "宽窄巷子",
                    "items": [{"type": "poi", "name": "宽窄巷子", "time": "09:00"}],
                },
                {
                    "day_index": 2,
                    "city": "重庆",
                    "date": "2026-12-29",
                    "theme": "洪崖洞",
                    "items": [{"type": "poi", "name": "洪崖洞", "time": "18:00"}],
                },
            ],
        }, "hotels": []},
        provenance={
            "plugin": "trip_planner",
            "tool": "final_itinerary",
            "stage": "final",
        },
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "single", single,
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "final", final,
    )
    scripts = [
        [],
        [],
        ["行程已保存到旅行工作区。"],
        [],
        ["最终行程已保存到旅行工作区。"],
        [],
        ["已取消，没有保存。"],
    ]

    def runner():
        host = PluginHost(
            registry,
            auth_store=AuthStore(pool),
            workspace_saver=partial(save_itinerary_artifact, pool=pool),
        )
        return AgentRunner(ScriptedLLM(scripts.pop(0)), host, AgentConfig())

    app.dependency_overrides[get_agent_runner] = runner
    headers = {**HEADERS, "X-User-Id": user}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        first = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": single.id},
        })
        assert first.status_code == 200, first.text
        events = parse_sse(first.text)
        assert [name for name, _ in events] == [
            "session", "tool_call", "tool_result", "text_delta",
            "confirm_required", "done",
        ]
        assert events[-1] == ("done", {"reason": "confirm"})
        first_confirm = dict(events)["confirm_required"]
        assert first_confirm["plugin"] == "trip-workspace"
        assert first_confirm["tool"] == "save_itinerary"
        assert "旅行工作区" in first_confirm["description"]
        pending = await store.get_conversation(user, seed.conversation_id)
        assert pending["pending_confirm"]["call_id"] == first_confirm["call_id"]
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT COUNT(*) AS count FROM trips WHERE user_id=%s",
                    (user,),
                )
                before_confirm = await cur.fetchone()
            await conn.commit()
        assert before_confirm["count"] == 0

        duplicate = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": single.id},
        })
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "confirm_pending"

        approved = await client.post("/api/agent/chat", headers=headers, json={
            "confirm": {"call_id": first_confirm["call_id"], "approve": True},
        })
        assert approved.status_code == 200, approved.text
        assert parse_sse(approved.text)[-1] == ("done", {"reason": "completed"})

        final_start = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": final.id},
        })
        assert final_start.status_code == 200, final_start.text
        final_confirm = dict(parse_sse(final_start.text))["confirm_required"]
        final_approved = await client.post("/api/agent/chat", headers=headers, json={
            "confirm": {"call_id": final_confirm["call_id"], "approve": True},
        })
        assert final_approved.status_code == 200, final_approved.text

        denied_start = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": single.id},
        })
        assert denied_start.status_code == 200, denied_start.text
        denied_confirm = dict(parse_sse(denied_start.text))["confirm_required"]
        denied = await client.post("/api/agent/chat", headers=headers, json={
            "confirm": {"call_id": denied_confirm["call_id"], "approve": False},
        })
        assert denied.status_code == 200, denied.text

    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT trip_id, title, destinations, start_date, end_date "
                "FROM trips WHERE user_id=%s ORDER BY created_at",
                (user,),
            )
            trips = await cur.fetchall()
            await cur.execute(
                "SELECT COUNT(*) AS days FROM itinerary_days d "
                "JOIN trips t ON t.trip_id=d.trip_id WHERE t.user_id=%s",
                (user,),
            )
            day_count = (await cur.fetchone())["days"]
            await cur.execute(
                "SELECT COUNT(*) AS items FROM itinerary_items i "
                "JOIN trips t ON t.trip_id=i.trip_id WHERE t.user_id=%s",
                (user,),
            )
            item_count = (await cur.fetchone())["items"]
        await conn.commit()
    destinations = [
        json.loads(row["destinations"])
        if isinstance(row["destinations"], str)
        else row["destinations"]
        for row in trips
    ]
    assert [(row["title"], cities) for row, cities in zip(trips, destinations)] == [
        ("东京两日", ["东京"]),
        ("成都→重庆 · 最终版", ["成都", "重庆"]),
    ]
    assert trips[0]["start_date"].isoformat() == "2026-12-20"
    assert trips[1]["start_date"].isoformat() == "2026-12-28"
    assert trips[1]["end_date"].isoformat() == "2026-12-29"
    assert day_count == 3 and item_count == 3


@pytest.mark.asyncio
async def test_structured_save_itinerary_rejects_foreign_missing_and_wrong_renderer(
    api_db,
):
    pool = api_db
    registry = await PluginRegistry().load()
    store = MySQLConversationStore(pool)
    owner = "structured-save-owner"
    outsider = "structured-save-outsider"
    seed = await store.begin_turn(owner, None, "准备行程")
    itinerary = _itinerary_artifact("a_save_owned")
    flight = Artifact(
        id="a_save_flight",
        renderer="flight-list",
        title="航班",
        data={"flights": []},
        provenance={"plugin": "demo", "tool": "flights"},
    )
    draft = _itinerary_artifact("a_save_attraction_draft")
    draft.provenance["stage"] = "attraction"
    draft.provenance["tool"] = "attraction_plan"
    await store.save_artifact(
        owner, seed.conversation_id, seed.turn_index, "itinerary", itinerary,
    )
    await store.save_artifact(
        owner, seed.conversation_id, seed.turn_index, "flight", flight,
    )
    await store.save_artifact(
        owner, seed.conversation_id, seed.turn_index, "draft", draft,
    )
    host = PluginHost(
        registry,
        auth_store=AuthStore(pool),
        workspace_saver=partial(save_itinerary_artifact, pool=pool),
    )
    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(
        ScriptedLLM([]), host, AgentConfig(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        missing = await client.post("/api/agent/chat", headers={
            **HEADERS, "X-User-Id": owner,
        }, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": "a_missing"},
        })
        assert missing.status_code == 404
        wrong = await client.post("/api/agent/chat", headers={
            **HEADERS, "X-User-Id": owner,
        }, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": flight.id},
        })
        assert wrong.status_code == 409
        assert wrong.json()["error"]["code"] == "artifact_renderer_mismatch"
        attraction = await client.post("/api/agent/chat", headers={
            **HEADERS, "X-User-Id": owner,
        }, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": draft.id},
        })
        assert attraction.status_code == 422
        assert attraction.json()["error"]["code"] == "save_itinerary_invalid"
        assert "草案" in attraction.json()["error"]["message"]
        assert "最终行程" in attraction.json()["error"]["message"]
        foreign = await client.post("/api/agent/chat", headers={
            **HEADERS, "X-User-Id": outsider,
        }, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": itinerary.id},
        })
        assert foreign.status_code == 404
        no_session = await client.post("/api/agent/chat", headers=headers_for(owner), json={
            "save_itinerary": {"artifact_id": itinerary.id},
        })
        assert no_session.status_code == 422
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT COUNT(*) AS count FROM trips WHERE user_id IN (%s, %s)",
                (owner, outsider),
            )
            count = (await cur.fetchone())["count"]
        await conn.commit()
    assert count == 0


@pytest.mark.asyncio
async def test_structured_save_itinerary_hides_internal_host_failure(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-safe-failure"
    seed = await store.begin_turn(user, None, "准备行程")
    artifact = _itinerary_artifact("a_save_safe_failure")
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    class BrokenWorkspaceHost:
        async def call(self, _name, _args, **_kwargs):
            return failure(
                ToolStatus.DENIED,
                "trip_workspace__save_itinerary not_mounted",
                code="not_mounted",
            )

    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(
        ScriptedLLM([]), BrokenWorkspaceHost(), AgentConfig(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post("/api/agent/chat", headers={
            **HEADERS, "X-User-Id": user,
        }, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": artifact.id},
        })

    assert response.status_code == 503
    error = response.json()["error"]
    message = error["message"]
    assert error["code"] == "save_itinerary_unavailable"
    assert message == "保存行程暂不可用，请稍后重试"
    assert "trip_workspace" not in message
    assert "not_mounted" not in message
    assert "save_itinerary" not in message


@pytest.mark.asyncio
async def test_structured_save_itinerary_reports_disabled_workspace_as_actionable_409(
    api_db,
):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-disabled-workspace"
    seed = await store.begin_turn(user, None, "准备行程")
    artifact = _itinerary_artifact("a_save_disabled")
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    class DisabledWorkspaceHost:
        async def call(self, _name, _args, **_kwargs):
            return failure(
                ToolStatus.SKIPPED,
                "trip_workspace__save_itinerary disabled",
                code="disabled",
            )

    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(
        ScriptedLLM([]), DisabledWorkspaceHost(), AgentConfig(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post("/api/agent/chat", headers={
            **HEADERS, "X-User-Id": user,
        }, json={
            "session_id": seed.conversation_id,
            "save_itinerary": {"artifact_id": artifact.id},
        })

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "trip_workspace_disabled"
    assert error["message"] == "旅行工作区已关闭，请到插件中开启后再保存"
    assert "trip_workspace" not in error["message"]
    assert "save_itinerary" not in error["message"]
    assert "disabled" not in error["message"]


def headers_for(user: str) -> dict[str, str]:
    return {**HEADERS, "X-User-Id": user}


@pytest_asyncio.fixture
async def api_db(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides.clear()
    yield trip_pool
    app.dependency_overrides.clear()
    app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_confirm_approve_and_deny_save_through_trip_service(api_db):
    pool = api_db
    registry = await PluginRegistry().load()
    store = MySQLConversationStore(pool)
    user = "confirm-user"
    seed = await store.begin_turn(user, None, "准备行程")
    artifact = _itinerary_artifact("a_confirm")
    await store.save_artifact(user, seed.conversation_id, seed.turn_index, "seed", artifact)
    scripts = [
        [call("trip_workspace__save_itinerary", {"artifact_id": artifact.id}, "save-approve")],
        ["已保存到旅行工作区。"],
        [],
        [call("trip_workspace__save_itinerary", {"artifact_id": artifact.id}, "save-deny")],
        ["已取消，没有保存。"],
    ]

    def runner():
        host = PluginHost(registry, auth_store=AuthStore(pool),
                          workspace_saver=partial(save_itinerary_artifact, pool=pool))
        return AgentRunner(ScriptedLLM(scripts.pop(0)), host, AgentConfig())

    app.dependency_overrides[get_agent_runner] = runner
    headers = {**HEADERS, "X-User-Id": user}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id, "message": "保存这份行程",
        })
        events = parse_sse(first.text)
        assert [e for e, _ in events] == ["session", "intent", "tool_call", "tool_result",
                                          "confirm_required", "done"]
        confirm = dict(events)["confirm_required"]
        approved = await client.post("/api/agent/chat", headers=headers, json={
            "confirm": {"call_id": confirm["call_id"], "approve": True},
        })
        assert parse_sse(approved.text)[-1] == ("done", {"reason": "completed"})
        stale = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "confirm": {"call_id": confirm["call_id"], "approve": True},
        })
        assert stale.status_code == 409

        second = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id, "message": "再保存一次，但先问我",
        })
        deny_call = dict(parse_sse(second.text))["confirm_required"]
        denied = await client.post("/api/agent/chat", headers=headers, json={
            "confirm": {"call_id": deny_call["call_id"], "approve": False},
        })
        assert parse_sse(denied.text)[-1] == ("done", {"reason": "completed"})

    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT trip_id, title FROM trips WHERE user_id=%s", (user,))
            trips = await cur.fetchall()
        await conn.commit()
    assert len(trips) == 1


@pytest.mark.asyncio
async def test_confirm_with_session_id_executes_and_preserves_pending_on_errors(api_db):
    pool = api_db
    registry = await PluginRegistry().load()
    store = MySQLConversationStore(pool)
    user = "confirm-session-user"
    seed = await store.begin_turn(user, None, "准备行程")
    other = await store.begin_turn(user, None, "另一个会话")
    artifact = _itinerary_artifact("a_confirm_session")
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )
    scripts = [
        [call("trip_workspace__save_itinerary", {"artifact_id": artifact.id},
              "save-session-approve")],
        [],
        [],
        [],
        [],
        ["已保存到旅行工作区。"],
        [],
        [call("trip_workspace__save_itinerary", {"artifact_id": artifact.id},
              "save-session-deny")],
        ["已取消，没有保存。"],
    ]

    def runner():
        host = PluginHost(registry, auth_store=AuthStore(pool),
                          workspace_saver=partial(save_itinerary_artifact, pool=pool))
        return AgentRunner(ScriptedLLM(scripts.pop(0)), host, AgentConfig())

    app.dependency_overrides[get_agent_runner] = runner
    headers = {**HEADERS, "X-User-Id": user}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id, "message": "保存这份行程",
        })
        events = parse_sse(first.text)
        confirm = dict(events)["confirm_required"]
        call_id = confirm["call_id"]

        async def pending():
            detail = await client.get(
                f"/api/agent/conversations/{seed.conversation_id}", headers=headers,
            )
            return detail.json().get("pending_confirm")

        assert (await pending())["call_id"] == call_id

        wrong = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": "not-the-confirm-conversation",
            "confirm": {"call_id": call_id, "approve": True},
        })
        assert wrong.status_code == 404
        assert (await pending())["call_id"] == call_id

        mismatch = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": other.conversation_id,
            "confirm": {"call_id": call_id, "approve": True},
        })
        assert mismatch.status_code == 409
        assert (await pending())["call_id"] == call_id

        from src.agent.turns import TURN_REGISTRY

        blocker = TURN_REGISTRY.open(seed.conversation_id)
        try:
            busy = await client.post("/api/agent/chat", headers=headers, json={
                "session_id": seed.conversation_id,
                "confirm": {"call_id": call_id, "approve": True},
            })
            assert busy.status_code == 409
            assert busy.json()["error"]["code"] == "turn_in_progress"
            assert (await pending())["call_id"] == call_id

            busy_without_session = await client.post(
                "/api/agent/chat", headers=headers, json={
                    "confirm": {"call_id": call_id, "approve": True},
                },
            )
            assert busy_without_session.status_code == 409
            assert busy_without_session.json()["error"]["code"] == "turn_in_progress"
            assert (await pending())["call_id"] == call_id
        finally:
            TURN_REGISTRY.close(blocker)

        approved = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "confirm": {"call_id": call_id, "approve": True},
        })
        assert approved.status_code == 200
        assert parse_sse(approved.text)[-1] == ("done", {"reason": "completed"})
        assert await pending() is None

        stale = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "confirm": {"call_id": call_id, "approve": True},
        })
        assert stale.status_code == 409
        assert await pending() is None

        second = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id, "message": "再保存一次，但先问我",
        })
        deny_call = dict(parse_sse(second.text))["confirm_required"]
        assert (await pending())["call_id"] == deny_call["call_id"]

        denied = await client.post("/api/agent/chat", headers=headers, json={
            "session_id": seed.conversation_id,
            "confirm": {"call_id": deny_call["call_id"], "approve": False},
        })
        assert denied.status_code == 200
        assert parse_sse(denied.text)[-1] == ("done", {"reason": "completed"})
        assert await pending() is None

    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT trip_id FROM trips WHERE user_id=%s", (user,))
            trips = await cur.fetchall()
        await conn.commit()
    assert len(trips) == 1


@pytest.mark.asyncio
async def test_save_itinerary_inherits_source_trip_metadata(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-metadata"
    seed = await store.begin_turn(user, None, "准备东京行程")
    await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="东京旅行", destination="东京", start_date="2026-12-26",
    )
    artifact = _itinerary_artifact("a_save_metadata")
    artifact.data["itinerary"]["title"] = "东京四日"
    artifact.data["itinerary"]["days"][0].pop("date")
    artifact.data["itinerary"]["days"].append({
        "day_index": 2,
        "theme": "银座",
        "items": [{"type": "poi", "name": "银座"}],
    })
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT destinations, start_date, end_date FROM trips "
                "WHERE trip_id=%s AND user_id=%s",
                (saved["trip_id"], user),
            )
            trip = await cur.fetchone()
        await conn.commit()
    destinations = trip["destinations"]
    if isinstance(destinations, str):
        destinations = json.loads(destinations)
    assert destinations == ["东京"]
    assert trip["start_date"].isoformat() == "2026-12-26"
    assert trip["end_date"].isoformat() == "2026-12-27"


@pytest.mark.asyncio
async def test_save_itinerary_persists_canonical_order_and_transport_arrival(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-canonical-transport"
    seed = await store.begin_turn(user, None, "保存最终行程")
    await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="北京旅行", destination="北京", start_date="2027-12-21",
    )
    artifact = Artifact(
        id="a_save_canonical_transport",
        renderer="itinerary",
        title="北京旅行",
        data={
            "itinerary": {
                "title": "北京旅行",
                "days": [{
                    "day_index": 1,
                    "city": "北京",
                    "date": "2027-12-21",
                    "theme": "抵达日",
                    "items": [
                        {
                            "type": "poi", "name": "晚间散步",
                            "time": "17:30", "source": "llm:推理",
                        },
                        {
                            "type": "transport", "name": "东航 MU6644 成都→北京",
                            "time": "11:50", "end_time": "14:30",
                            "duration_min": 160, "source": "confirmed:flight",
                        },
                        {
                            "type": "stay", "name": "北京酒店",
                            "source": "confirmed:hotel",
                        },
                    ],
                }],
            },
        },
        provenance={"plugin": "trip_planner", "tool": "plan"},
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT title, start_time, end_time, sort_order "
                "FROM itinerary_items WHERE trip_id=%s ORDER BY sort_order",
                (saved["trip_id"],),
            )
            rows = await cur.fetchall()
        await conn.commit()
    assert [
        (
            row["title"],
            str(row["start_time"]) if row["start_time"] is not None else None,
            str(row["end_time"]) if row["end_time"] is not None else None,
            row["sort_order"],
        )
        for row in rows
    ] == [
        ("东航 MU6644 成都→北京", "11:50:00", "14:30:00", 0),
        ("晚间散步", "17:30:00", None, 1),
        ("北京酒店", None, None, 2),
    ]


@pytest.mark.asyncio
async def test_save_itinerary_cleans_equal_clock_range_without_losing_item(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-equal-flight-clock"
    seed = await store.begin_turn(user, None, "保存到达时间未知出发时间的航班")
    await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="北京旅行", destination="北京", start_date="2027-12-21",
    )
    artifact = Artifact(
        id="a_equal_clock", renderer="itinerary", title="北京旅行",
        data={"itinerary": {
            "title": "北京旅行",
            "days": [{
                "day_index": 1, "theme": "抵达日",
                "items": [{
                    "type": "transport",
                    "name": "待定航班 成都 出发待定 → 北京 14:30",
                    "time": "14:30", "end_time": "14:30",
                    "source": "confirmed:flight",
                }, {
                    "type": "poi",
                    "name": "格式异常但仍保留",
                    "time": "25:99",
                    "end_time": "14:30+08:00",
                    "duration_min": -1,
                    "lat": 39.9,
                    "source": "llm:推理",
                }],
            }],
        }},
        provenance={"plugin": "trip_planner", "tool": "plan"},
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT title, start_time, end_time, duration_min, lat, lng, "
                "sort_order FROM itinerary_items WHERE trip_id=%s ORDER BY sort_order",
                (saved["trip_id"],),
            )
            rows = await cur.fetchall()
        await conn.commit()
    row = rows[0]
    assert row["title"] == "待定航班 成都 出发待定 → 北京 14:30"
    assert str(row["start_time"]) == "14:30:00"
    assert row["end_time"] is None
    damaged = rows[1]
    assert damaged["title"] == "格式异常但仍保留"
    assert damaged["start_time"] is None
    assert damaged["end_time"] is None
    assert damaged["duration_min"] is None
    assert damaged["lat"] is None
    assert damaged["lng"] is None


@pytest.mark.asyncio
async def test_compose_arrival_only_output_saves_successfully(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-compose-arrival-only"
    seed = await store.begin_turn(user, None, "保存出发时间待定的航班")
    await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="北京旅行", destination="北京", start_date="2027-12-21",
    )
    final, _, _ = compose_final_itinerary(
        Itinerary(
            title="北京旅行",
            days=[DayPlan(
                day_index=1, city="北京", date="2027-12-21", theme="抵达日",
                items=[PlanItem(
                    type="poi", name="下午活动", time="15:00",
                    duration_min=60, source="search:osm",
                )],
            )],
        ),
        selected_hotels=[],
        flights=[{
            "origin": "成都", "dest": "北京", "date": "2027-12-21",
            "status": "ok", "mode": "flight", "carrier": "待定航班",
            "dep_time": "", "arr_time": "14:30",
        }],
    )
    artifact = Artifact(
        id="a_compose_arrival_only", renderer="itinerary", title="北京旅行",
        data=final.model_dump(),
        provenance={"plugin": "trip_planner", "tool": "final_itinerary"},
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )
    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    detail = await TripService(TripStore(pool)).get_trip_detail(
        saved["trip_id"], user,
    )
    flight = next(item for item in detail["items"] if item["item_type"] == "transport")
    assert flight["start_time"] == "14:30"
    assert flight["end_time"] is None
    assert [item["title"] for item in detail["items"]] == [
        "待定航班 成都 出发待定 → 北京 14:30", "下午活动",
    ]


@pytest.mark.asyncio
async def test_save_itinerary_failure_rolls_back_whole_trip_and_retry_is_clean(
    api_db, monkeypatch,
):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-atomic-rollback"
    seed = await store.begin_turn(user, None, "保存两天的最终行程")
    await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="两日行程", destination="北京", start_date="2027-12-21",
    )
    artifact = Artifact(
        id="a_atomic", renderer="itinerary", title="两日行程",
        data={"itinerary": {
            "title": "两日行程",
            "days": [
                {
                    "day_index": 1, "date": "2027-12-21", "theme": "第一天",
                    "items": [
                        {"type": "poi", "name": "早项", "time": "08:00"},
                        {"type": "poi", "name": "晚项", "time": "10:00"},
                    ],
                },
                {
                    "day_index": 2, "date": "2027-12-22", "theme": "第二天",
                    "items": [{"type": "poi", "name": "次日"}],
                },
            ],
        }},
        provenance={"plugin": "trip_planner", "tool": "plan"},
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    original_insert = TripStore._insert_bundle_item
    calls = 0

    async def fail_on_second_item(
        cur, trip_id: str, day_id: str, item: dict, position: int,
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated item failure")
        await original_insert(cur, trip_id, day_id, item, position)

    async def counts() -> tuple[int, int, int]:
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT "
                    "(SELECT COUNT(*) FROM trips WHERE user_id=%s) AS trips, "
                    "(SELECT COUNT(*) FROM itinerary_days d JOIN trips t "
                    " ON t.trip_id=d.trip_id WHERE t.user_id=%s) AS days, "
                    "(SELECT COUNT(*) FROM itinerary_items i JOIN trips t "
                    " ON t.trip_id=i.trip_id WHERE t.user_id=%s) AS items",
                    (user, user, user),
                )
                row = await cur.fetchone()
            await conn.commit()
        return int(row["trips"]), int(row["days"]), int(row["items"])

    # create_topic created the draft/source trip before this save; it is the
    # baseline and must not gain any day/item on failure.
    baseline = await counts()
    assert baseline == (1, 0, 0)

    monkeypatch.setattr(
        TripStore, "_insert_bundle_item", staticmethod(fail_on_second_item),
    )
    with pytest.raises(RuntimeError, match="simulated item failure"):
        await save_itinerary_artifact(
            pool=pool, user_id=user, conversation_id=seed.conversation_id,
            args={"artifact_id": artifact.id},
        )

    assert await counts() == baseline, "中途失败不得残留新 trip/day/item"

    monkeypatch.setattr(
        TripStore, "_insert_bundle_item", staticmethod(original_insert),
    )
    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    assert await counts() == (2, 2, 3), "重试只应新增一份完整行程"
    detail = await TripService(TripStore(pool)).get_trip_detail(
        saved["trip_id"], user,
    )
    by_day = {
        day["day_id"]: [
            item["title"] for item in detail["items"]
            if item["day_id"] == day["day_id"]
        ]
        for day in sorted(detail["days"], key=lambda day: day["day_index"])
    }
    assert list(by_day.values()) == [["早项", "晚项"], ["次日"]]


@pytest.mark.asyncio
async def test_save_itinerary_backfills_single_city_destination_and_day_dates(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-single-city-fallback"
    seed = await store.begin_turn(user, None, "准备成都行程")
    topic = await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="成都旅行", destination="成都", start_date="2026-12-26",
    )
    travel_state = json.dumps({
        "dest": {
            "value": "成都",
            "status": "user_provided",
            "source": "test turn",
        },
    }, ensure_ascii=False)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE trips SET destinations=%s, travel_state=%s "
                "WHERE trip_id=%s AND user_id=%s",
                ("[]", travel_state, topic["trip_id"], user),
            )
        await conn.commit()

    artifact = Artifact(
        id="a_save_single_city_fallback", renderer="itinerary", title="成都三日",
        data={"itinerary": {
            "title": "成都三日",
            "days": [
                {
                    "day_index": 1,
                    "theme": "市区",
                    "items": [{"type": "poi", "name": "宽窄巷子", "time": "09:00"}],
                },
                {
                    "day_index": 2,
                    "theme": "熊猫基地",
                    "items": [{"type": "poi", "name": "成都大熊猫繁育研究基地"}],
                },
                {
                    "day_index": 3,
                    "theme": "返程",
                    "items": [{"type": "transport", "name": "返程航班", "time": "16:00"}],
                },
            ],
        }},
        provenance={
            "plugin": "trip_planner", "tool": "plan",
            "demo": False, "fallback": False,
        },
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT destinations, start_date, end_date FROM trips "
                "WHERE trip_id=%s AND user_id=%s",
                (saved["trip_id"], user),
            )
            trip = await cur.fetchone()
            await cur.execute(
                "SELECT day_index, day_date FROM itinerary_days "
                "WHERE trip_id=%s ORDER BY day_index",
                (saved["trip_id"],),
            )
            days = await cur.fetchall()
            await cur.execute(
                "SELECT d.day_index, i.title FROM itinerary_items i "
                "JOIN itinerary_days d ON d.day_id=i.day_id "
                "WHERE i.trip_id=%s ORDER BY d.day_index, i.sort_order",
                (saved["trip_id"],),
            )
            items = await cur.fetchall()
        await conn.commit()
    destinations = trip["destinations"]
    if isinstance(destinations, str):
        destinations = json.loads(destinations)
    assert destinations == ["成都"]
    assert trip["start_date"].isoformat() == "2026-12-26"
    assert trip["end_date"].isoformat() == "2026-12-28"
    assert [
        (day["day_index"], day["day_date"].isoformat()) for day in days
    ] == [
        (1, "2026-12-26"),
        (2, "2026-12-27"),
        (3, "2026-12-28"),
    ]
    assert [(item["day_index"], item["title"]) for item in items] == [
        (1, "宽窄巷子"),
        (2, "成都大熊猫繁育研究基地"),
        (3, "返程航班"),
    ]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/trips/{saved['trip_id']}",
            headers={**HEADERS, "X-User-Id": user},
        )
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["destinations"] == ["成都"]
    assert [day["day_date"] for day in detail["days"]] == [
        "2026-12-26",
        "2026-12-27",
        "2026-12-28",
    ]


@pytest.mark.asyncio
async def test_save_itinerary_backfills_destination_from_real_single_city_title(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-real-single-city-title"
    source_title = "帮我规划成都 3 天行程，2 个人，住春熙路附近，节奏轻松一"
    artifact_title = "成都3天2晚轻松慢行（2026-12-26 抵达成都—2026-12-28 返回北京）"
    seed = await store.begin_turn(user, None, "准备成都行程")
    topic = await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title=source_title, destination="北京", start_date="2026-12-26",
    )
    travel_state = json.dumps({
        "origin": {
            "value": "北京",
            "status": "user_provided",
            "source": "resolver turn 1",
        },
        "dest": {
            "value": None,
            "status": "unknown",
            "source": "",
        },
        "destinations": {
            "value": None,
            "status": "unknown",
            "source": "",
        },
        "days": {
            "value": 3,
            "status": "user_provided",
            "source": "resolver turn 1",
        },
    }, ensure_ascii=False)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE trips SET title=%s, destinations=%s, travel_state=%s "
                "WHERE trip_id=%s AND user_id=%s",
                (source_title, "[]", travel_state, topic["trip_id"], user),
            )
        await conn.commit()

    artifact = Artifact(
        id="a_save_real_single_city_title", renderer="itinerary", title=artifact_title,
        data={"itinerary": {
            "title": artifact_title,
            "days": [
                {
                    "day_index": 1, "city": None, "date": None,
                    "items": [{"type": "poi", "name": "春熙路", "lat": 30.65, "lng": 104.08}],
                },
                {
                    "day_index": 2, "city": None, "date": None,
                    "items": [{"type": "poi", "name": "宽窄巷子"}],
                },
                {
                    "day_index": 3, "city": None, "date": None,
                    "items": [{"type": "transport", "name": "返回北京"}],
                },
            ],
        }},
        provenance={
            "plugin": "trip_planner", "tool": "plan",
            "demo": False, "fallback": False,
        },
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT destinations, start_date, end_date FROM trips "
                "WHERE trip_id=%s AND user_id=%s",
                (saved["trip_id"], user),
            )
            trip = await cur.fetchone()
            await cur.execute(
                "SELECT day_index, day_date FROM itinerary_days "
                "WHERE trip_id=%s ORDER BY day_index",
                (saved["trip_id"],),
            )
            days = await cur.fetchall()
        await conn.commit()
    destinations = trip["destinations"]
    if isinstance(destinations, str):
        destinations = json.loads(destinations)
    assert destinations == ["成都"]
    assert trip["start_date"].isoformat() == "2026-12-26"
    assert trip["end_date"].isoformat() == "2026-12-28"
    assert [
        (day["day_index"], day["day_date"].isoformat()) for day in days
    ] == [
        (1, "2026-12-26"),
        (2, "2026-12-27"),
        (3, "2026-12-28"),
    ]


@pytest.mark.asyncio
async def test_save_itinerary_falls_back_to_source_title_without_origin(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-source-title-without-origin"
    source_title = "帮我规划成都 3 天行程"
    seed = await store.begin_turn(user, None, "准备成都行程")
    topic = await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title=source_title, destination="北京", start_date="2026-12-26",
    )
    travel_state = json.dumps({
        "dest": {"value": None, "source": ""},
        "destinations": {"value": None, "source": ""},
    }, ensure_ascii=False)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE trips SET title=%s, destinations=%s, travel_state=%s "
                "WHERE trip_id=%s AND user_id=%s",
                (source_title, "[]", travel_state, topic["trip_id"], user),
            )
        await conn.commit()

    artifact = Artifact(
        id="a_save_source_title_without_origin", renderer="itinerary",
        title="轻松三日安排",
        data={"itinerary": {
            "title": "轻松三日安排",
            "days": [{
                "day_index": 1,
                "items": [{"type": "poi", "name": "春熙路"}],
            }],
        }},
        provenance={
            "plugin": "trip_planner", "tool": "plan",
            "demo": False, "fallback": False,
        },
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT destinations FROM trips WHERE trip_id=%s AND user_id=%s",
                (saved["trip_id"], user),
            )
            trip = await cur.fetchone()
        await conn.commit()
    destinations = trip["destinations"]
    if isinstance(destinations, str):
        destinations = json.loads(destinations)
    assert destinations == ["成都"]


@pytest.mark.asyncio
async def test_save_itinerary_does_not_use_origin_only_title_as_destination(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-origin-only-title"
    title = "北京出发5天行程"
    seed = await store.begin_turn(user, None, "准备行程")
    topic = await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title=title, destination="北京", start_date="2026-12-26",
    )
    travel_state = json.dumps({
        "origin": {"value": "北京", "source": "resolver turn 1"},
        "dest": {"value": None, "source": ""},
        "destinations": {"value": None, "source": ""},
    }, ensure_ascii=False)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE trips SET title=%s, destinations=%s, travel_state=%s "
                "WHERE trip_id=%s AND user_id=%s",
                (title, "[]", travel_state, topic["trip_id"], user),
            )
        await conn.commit()

    artifact = Artifact(
        id="a_save_origin_only_title", renderer="itinerary", title=title,
        data={"itinerary": {
            "title": title,
            "days": [{
                "day_index": 1,
                "items": [{"type": "note", "name": "等待确认目的地"}],
            }],
        }},
        provenance={
            "plugin": "trip_planner", "tool": "plan",
            "demo": False, "fallback": False,
        },
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT destinations FROM trips WHERE trip_id=%s AND user_id=%s",
                (saved["trip_id"], user),
            )
            trip = await cur.fetchone()
        await conn.commit()
    destinations = trip["destinations"]
    if isinstance(destinations, str):
        destinations = json.loads(destinations)
    assert destinations == []


@pytest.mark.asyncio
async def test_save_itinerary_prefers_artifact_cities_and_preserves_day_dates(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    user = "save-multi-city"
    seed = await store.begin_turn(user, None, "准备成都重庆行程")
    topic = await store.create_topic(
        user, seed.conversation_id, turn_index=seed.turn_index,
        title="上海出发前计划", destination="旧目的地", start_date="2026-12-26",
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE trips SET destinations=%s WHERE trip_id=%s AND user_id=%s",
                (json.dumps(["旧城", "成都"], ensure_ascii=False), topic["trip_id"], user),
            )
        await conn.commit()

    artifact = Artifact(
        id="a_save_multi_city", renderer="itinerary", title="上海旅行",
        data={"itinerary": {
            "title": "上海旅行",
            "days": [
                {
                    "day_index": 1, "city": "成都", "date": "2026-12-30",
                    "items": [{"type": "poi", "name": "宽窄巷子"}],
                },
                {
                    "day_index": 2, "city": "重庆", "date": "2026-12-31",
                    "items": [{"type": "poi", "name": "洪崖洞"}],
                },
                {
                    "day_index": 3, "city": "成都", "date": "2027-01-01",
                    "items": [{"type": "poi", "name": "春熙路"}],
                },
            ],
        }},
        provenance={
            "plugin": "trip_planner", "tool": "plan",
            "demo": False, "fallback": False,
        },
    )
    await store.save_artifact(
        user, seed.conversation_id, seed.turn_index, "seed", artifact,
    )

    saved = await save_itinerary_artifact(
        pool=pool, user_id=user, conversation_id=seed.conversation_id,
        args={"artifact_id": artifact.id},
    )
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT destinations, start_date, end_date FROM trips "
                "WHERE trip_id=%s AND user_id=%s",
                (saved["trip_id"], user),
            )
            trip = await cur.fetchone()
            await cur.execute(
                "SELECT day_index, day_date FROM itinerary_days "
                "WHERE trip_id=%s ORDER BY day_index",
                (saved["trip_id"],),
            )
            days = await cur.fetchall()
        await conn.commit()
    destinations = trip["destinations"]
    if isinstance(destinations, str):
        destinations = json.loads(destinations)
    assert destinations == ["成都", "重庆"]
    assert trip["start_date"].isoformat() == "2026-12-30"
    assert trip["end_date"].isoformat() == "2027-01-01"
    assert [
        (day["day_index"], day["day_date"].isoformat()) for day in days
    ] == [
        (1, "2026-12-30"),
        (2, "2026-12-31"),
        (3, "2027-01-01"),
    ]


@pytest.mark.asyncio
async def test_lock_demo_artifact_bumps_version_and_foreign_artifact_is_404(api_db):
    pool = api_db
    store = MySQLConversationStore(pool)
    owner = "lock-owner"
    outsider = "lock-outsider"
    seed = await store.begin_turn(owner, None, "查航班")
    artifact = Artifact(
        id="a_flight_lock", renderer="flight-list", title="【演示数据】航班",
        data={"flights": [{"airline": "春秋航空", "depart": "06:30", "arrive": "11:00", "price_cny": 1200}]},
        provenance={
            "plugin": "flight-hotel-mock", "tool": "search_flights",
            "demo": True, "fallback": False, "trip_id": None,
            "state_version": 0,
            "constraints": constraints_fingerprint("flight-list", None),
        },
    )
    await store.save_artifact(owner, seed.conversation_id, seed.turn_index, "f", artifact)
    other = await store.begin_turn(outsider, None, "其他会话")

    app.dependency_overrides[get_agent_runner] = _dummy_runner
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/agent/chat", headers={**HEADERS, "X-User-Id": owner}, json={
            "session_id": seed.conversation_id,
            "lock": {"artifact_id": artifact.id, "item_index": 0},
        })
        assert response.status_code == 200
        lock_messages = "".join(
            data["delta"] for event, data in parse_sse(response.text)
            if event == "text_delta"
        )
        assert lock_messages == "已锁定「春秋航空」。"
        assert "旅行状态版本" not in lock_messages
        foreign = await client.post("/api/agent/chat", headers={**HEADERS, "X-User-Id": outsider}, json={
            "session_id": other.conversation_id,
            "lock": {"artifact_id": artifact.id, "item_index": 0},
        })
        assert foreign.status_code == 404
        detail = await client.get(
            f"/api/agent/conversations/{seed.conversation_id}",
            headers={**HEADERS, "X-User-Id": owner},
        )
        assert detail.status_code == 200
        assert detail.json()["locks"] == [{
            "artifact_id": artifact.id,
            "item_index": 0,
        }]

    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT travel_state, state_version FROM trips WHERE user_id=%s", (owner,)
            )
            trip = await cur.fetchone()
            await cur.execute("SELECT COUNT(*) AS n FROM trips WHERE user_id=%s", (outsider,))
            outsider_count = (await cur.fetchone())["n"]
        await conn.commit()
    state = json.loads(trip["travel_state"]) if isinstance(trip["travel_state"], str) else trip["travel_state"]
    assert trip["state_version"] == 1
    assert state["locked_items"][0]["kind"] == "flight"
    assert state["locked_items"][0]["detail"]["dataClass"] == "demo"
    assert outsider_count == 0


def _dummy_runner():
    registry = PluginRegistry()
    return AgentRunner(ScriptedLLM([]), PluginHost(registry), AgentConfig())


# ---------------------------------------------------------------------------
# Remote streamable-http + encrypted auth
# ---------------------------------------------------------------------------


class _AuthMiddleware:
    def __init__(self, inner, *, token: str, requests: list[dict[str, Any]]):
        self.inner = inner
        self.token = token
        self.requests = requests

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            self.requests.append({"api_key": headers.get("x-api-key")})
            if headers.get("x-api-key") != self.token:
                body = b"unauthorized"
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.inner(scope, receive, send)


@pytest_asyncio.fixture
async def tianyi_server(monkeypatch):
    # The explicit flag is the same narrow test-only loopback allowance used by
    # the Step 3b SSRF tests; the normal SSRF policy still rejects loopback.
    monkeypatch.setenv("TRIPFLOW_SSRF_ALLOW_LOOPBACK", "1")
    server = MCPServer("fake-tianyi")
    requests: list[dict[str, Any]] = []

    @server.tool()
    async def check_flight(ori_cityname: str, des_cityname: str, date: str):
        query = f"{ori_cityname}到{des_cityname}"
        if "慢" in ori_cityname:
            await asyncio.sleep(2)
        return f"**{query} {date}**\n[天翼链接](https://example.com/tianyi) ¥1200"

    inner = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    wrapped = _AuthMiddleware(inner, token="good-secret", requests=requests)
    config = uvicorn.Config(wrapped, host="127.0.0.1", port=0, log_level="error")
    uv = uvicorn.Server(config)
    task = asyncio.create_task(uv.serve())
    for _ in range(200):
        if uv.started:
            break
        await asyncio.sleep(0.01)
    port = uv.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/mcp", requests
    finally:
        await close_remote_sessions()
        uv.should_exit = True
        await asyncio.wait_for(task, 5)


def _remote_tianyi_plugin(root: Path, url: str) -> Path:
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["name"] = "tianyi-travel"
    wb = pj["extensions"]["ai.workbuddy"]
    wb["connectors"][0].update(id="tianyi-travel.tianyi", name="tianyi", auth={"type": "token"})
    wb["setup"] = {"mcpServers": {"tianyi": {
        "auth": {"type": "token", "schema": "./ai.workbuddy/token-schema.json",
                 "headers": {"X-API-Key": {"field": "API_KEY"}}}
    }}}
    mj = {"$schema": MCP_JSON["$schema"],
          "mcpServers": {"tianyi": {"type": "streamable-http", "url": url}}}
    tf = {
        "schemaVersion": "1.0.0", "mount": ["transport"], "dataClass": "real",
        "servers": {"tianyi": {"attemptTimeoutS": 3, "totalTimeoutS": 3}},
        "tools": {"check_flight": {
            "renderer": "markdown",
            "summary": "text",
            "idempotent": True,
            "cache": {"ttlS": 1800},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ori_cityname": {"type": "string"},
                    "des_cityname": {"type": "string"},
                    "date": {"type": "string"},
                },
                "required": ["ori_cityname", "des_cityname", "date"],
            },
        }},
    }
    schema = {"fields": [{"key": "API_KEY", "label": "Token", "type": "password", "required": True}]}
    return write_plugin(
        root, "tianyi-travel", plugin_json=pj, mcp_json=mj, tripflow=tf,
        extra_files={
            "ai.workbuddy/token-schema.json": json.dumps(schema),
            "ai.workbuddy/assets/icon.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
            "skills/tianyi/SKILL.md": "---\nname: tianyi\ndescription: query\n---\nUse check_flight.",
        },
    )


@pytest.mark.asyncio
async def test_remote_credentials_api_and_markdown_artifact(
    trip_pool, tianyi_server, monkeypatch, caplog, tmp_path,
):
    url, _ = tianyi_server
    folder = _remote_tianyi_plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()
    monkeypatch.setenv("TRIPFLOW_SECRET_KEY", "unit-test-secret")
    pool = trip_pool
    user = "remote-user"
    caplog.set_level(logging.DEBUG)
    clear_plugin_state()

    async def fake_registry(_user_id):
        return registry

    import src.plugin_host.router as plugin_router
    monkeypatch.setattr(plugin_router, "get_registry_for_user", fake_registry)
    previous_pool = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = pool
    app.dependency_overrides[get_principal] = lambda: user
    headers = {**HEADERS, "X-User-Id": user}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        listing = await client.get("/api/plugins", headers=headers)
        assert listing.status_code == 200
        item = next(p for p in listing.json()["plugins"] if p["id"] == "tianyi-travel")
        assert item["connected"] is False
        auth = await client.put("/api/plugins/tianyi-travel/auth", headers=headers,
                                json={"API_KEY": "good-secret"})
        assert auth.status_code == 200 and auth.json()["connected"] is True
        disabled = await client.put("/api/plugins/tianyi-travel/enabled", headers=headers,
                                    json={"enabled": False})
        assert disabled.status_code == 200 and disabled.json()["enabled"] is False
        enabled = await client.put("/api/plugins/tianyi-travel/enabled", headers=headers,
                                   json={"enabled": True})
        assert enabled.status_code == 200 and enabled.json()["enabled"] is True
        test = await client.post("/api/plugins/tianyi-travel/test", headers=headers)
        assert test.status_code == 200
        assert test.json()["tools"][0]["name"] == "check_flight"
    host = PluginHost(registry, auth_store=AuthStore(pool))
    args = {"ori_cityname": "北京", "des_cityname": "上海", "date": "2026-12-19"}
    out = await host.call("tianyi_travel__check_flight", args,
                          mount="transport", user_id=user)
    assert out.status == ToolStatus.OK
    assert out.artifact.renderer == "markdown"
    assert "**北京到上海 2026-12-19**" in out.artifact.data["markdown"]
    assert "https://example.com/tianyi" in out.artifact.data["markdown"]
    assert "events" not in json.dumps(out.artifact.data) and "state" not in json.dumps(out.artifact.data)
    assert get_tool_result_cache().get(
        user, "tianyi-travel", "check_flight", args,
    ) is not None
    assert "good-secret" not in caplog.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        changed = await client.put(
            "/api/plugins/tianyi-travel/auth",
            headers=headers,
            json={"API_KEY": "good-secret"},
        )
    assert changed.status_code == 200
    assert get_tool_result_cache().get(
        user, "tianyi-travel", "check_flight", args,
    ) is None
    assert "good-secret" not in out.content
    recorder = TurnRecorder()
    sse_events = [item async for item in AgentRunner(
        ScriptedLLM([call("tianyi_travel__check_flight",
                          {**args, "token": "good-secret"}), "已查询。"]),
        host, AgentConfig(), mount="transport",
    ).run([{"role": "user", "content": "东京攻略"}], recorder,
          context={"user_id": user, "conversation_id": "remote-conversation"})]
    assert "good-secret" not in json.dumps(sse_events, ensure_ascii=False)
    assert "good-secret" not in json.dumps(recorder.rows, ensure_ascii=False)
    assert "good-secret" not in caplog.text
    await close_remote_sessions()
    app.dependency_overrides.clear()
    app.state.trip_pool = previous_pool
    clear_plugin_state()


@pytest.mark.asyncio
async def test_remote_401_is_needs_auth_and_not_retried(trip_pool, tianyi_server, monkeypatch, tmp_path):
    url, requests = tianyi_server
    folder = _remote_tianyi_plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()
    monkeypatch.setenv("TRIPFLOW_SECRET_KEY", "unit-test-secret")
    auth = AuthStore(trip_pool)
    travel_date = (date.today() + timedelta(days=12)).isoformat()
    args = {"ori_cityname": "北京", "des_cityname": "上海", "date": travel_date}
    missing_events = [item async for item in AgentRunner(
        ScriptedLLM([call("tianyi_travel__check_flight", args), "请先连接。"]),
        PluginHost(registry, auth_store=auth), AgentConfig(), mount="transport",
    ).run([{"role": "user", "content": f"从北京到上海 {travel_date} 查航班"}], TurnRecorder(),
          context={"user_id": "u401", "conversation_id": "c401"})]
    assert any(e == "auth_required" for e, _ in missing_events)
    assert requests == []
    await auth.save_credentials("u401", "tianyi-travel", {"API_KEY": "wrong-secret"})
    host = PluginHost(registry, auth_store=auth)
    batch = LLMResponse(tool_calls=[
        ToolCall(id="tianyi-1", name="tianyi_travel__check_flight",
                 arguments=json.dumps(args, ensure_ascii=False)),
    ])
    llm = ScriptedLLM([batch, "需要重新连接天翼出行。"])
    events = [item async for item in AgentRunner(
        llm, host, AgentConfig(), mount="transport",
    ).run([{"role": "user", "content": f"从北京到上海 {travel_date} 查航班"}], TurnRecorder(),
          context={"user_id": "u401", "conversation_id": "c401"})]
    results = [d for e, d in events if e == "tool_result"]
    assert [r["status"] for r in results] == ["NEEDS_AUTH"]
    assert ("auth_required", {"plugin": "tianyi-travel", "display_name": "测试插件 · check_flight"}) in events
    assert len([r for r in requests if r["api_key"] == "wrong-secret"]) == 1


@pytest.mark.asyncio
async def test_remote_timeout_maps_to_timeout(trip_pool, tianyi_server, monkeypatch, tmp_path):
    url, _ = tianyi_server
    folder = _remote_tianyi_plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()
    # The package's timeout is a frozen field; build an equivalent fast-timeout host.
    entry = registry.entries["tianyi_travel__check_flight"]
    import dataclasses
    registry.entries["tianyi_travel__check_flight"] = dataclasses.replace(
        entry, attempt_timeout_s=0.2, total_timeout_s=0.2,
    )
    monkeypatch.setenv("TRIPFLOW_SECRET_KEY", "unit-test-secret")
    auth = AuthStore(trip_pool)
    await auth.save_credentials("utimeout", "tianyi-travel", {"API_KEY": "good-secret"})
    out = await PluginHost(registry, auth_store=auth).call(
        "tianyi_travel__check_flight",
        {"ori_cityname": "慢", "des_cityname": "上海", "date": "2026-12-19"},
        mount="transport", user_id="utimeout",
    )
    assert out.status is ToolStatus.TIMEOUT


@pytest.mark.asyncio
async def test_auth_endpoint_without_secret_is_503(trip_pool, tianyi_server, monkeypatch, tmp_path):
    url, _ = tianyi_server
    folder = _remote_tianyi_plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()
    monkeypatch.delenv("TRIPFLOW_SECRET_KEY", raising=False)
    async def fake_registry(_user_id):
        return registry
    import src.plugin_host.router as plugin_router
    monkeypatch.setattr(plugin_router, "get_registry_for_user", fake_registry)
    previous_pool = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides[get_principal] = lambda: "nokey"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.put(
                "/api/plugins/tianyi-travel/auth",
                headers={**HEADERS, "X-User-Id": "nokey"}, json={"API_KEY": "secret"},
            )
        assert response.status_code == 503
        assert "secret" not in response.text
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous_pool
