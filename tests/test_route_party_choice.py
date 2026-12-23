"""Tests for route party editing, date consistency, and structured route choice."""

from __future__ import annotations

import copy
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.agent.loop import AgentRunner
from src.agent.router import get_agent_runner, get_conversation_store
from src.agent.route_plan import (
    RouteDraft,
    build_candidates,
    draft_end_date,
    parse_answer,
    reprice_route_artifact,
)
from src.api import app
from src.models import DayPlan, Itinerary, PlanItem, TripState
from src.trips.router import get_principal
from tests.agent_fakes import MemoryStore, ScriptedLLM, parse_sse
from tests.test_agent_api import Harness

TODAY = date(2026, 12, 22)
HEADERS = {"X-Requested-With": "XMLHttpRequest"}


def _route_leg(origin: str, dest: str, travel_date: str, price: int | None) -> dict:
    return {
        "key": f"{origin}-{dest}-{travel_date}",
        "origin": origin,
        "dest": dest,
        "date": travel_date,
        "mode": "flight",
        "status": "ok" if price is not None else "empty",
        "price_cny": price,
        "carrier": "",
        "dep_time": "",
        "arr_time": "",
        "dep_place": "",
        "arr_place": "",
        "duration_min": None,
        "url": "",
        "source": "test",
        "demo": False,
        "cached": False,
        "message": "" if price is not None else "未查到结果",
    }


def _route_stay(city: str, nights: int, price: int | None) -> dict:
    return {
        "city": city,
        "checkin": "2026-12-23",
        "checkout": "2026-12-26",
        "nights": nights,
        "status": "ok" if price is not None else "empty",
        "price_cny_per_night": price,
        "total_cny": price * nights if price is not None else None,
        "hotels": [],
        "source": "test",
        "demo": False,
        "cached": False,
        "message": "" if price is not None else "未查到结果",
    }


def route_artifact_data(**request_overrides) -> dict:
    request = {
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2026-12-23",
        "end_date": "2026-12-31",
        "nights": 9,
        "days_per_city": {"北京": 3, "上海": 2, "广州": 5},
        "preferences": "经典景点",
        "return_to_origin": True,
        "travelers": 1,
        "rooms": 1,
        "room_type": "大床房",
    }
    request.update(request_overrides)
    return {
        "request": request,
        "routes": [
            {
                "index": 0,
                "rank": 1,
                "complete": True,
                "order": ["广州", "上海", "北京"],
                "flight_cny": 900,
                "hotel_cny": 450,
                "total_cny": 1350,
                "partial_cny": 1350,
                "legs": [
                    _route_leg("成都", "广州", "2026-12-23", 300),
                ],
                "stays": [
                    _route_stay("广州", 3, 50),
                ],
                "missing": [],
            },
            {
                "index": 1,
                "rank": 2,
                "complete": False,
                "order": ["北京", "上海", "广州"],
                "flight_cny": None,
                "hotel_cny": None,
                "total_cny": None,
                "partial_cny": 350,
                "legs": [
                    _route_leg("成都", "北京", "2026-12-23", 200),
                    _route_leg("北京", "上海", "2026-12-26", None),
                ],
                "stays": [
                    _route_stay("北京", 3, 50),
                ],
                "missing": ["北京-上海-2026-12-26"],
            },
        ],
        "guides": [],
        "stats": {"flight_queries": 2, "hotel_queries": 2, "failed": 1},
        "generated_at": "2026-12-22T10:00:00+08:00",
        "notes": ["参考价"],
    }


def seed_conversation(store: MemoryStore, *, user: str = "owner-a", cid: str = "s-route") -> None:
    store.conversations[cid] = user
    store.artifacts.append({
        "id": "card-route",
        "conversation_id": cid,
        "user_id": user,
        "turn_index": 1,
        "tool_call_id": "call-route",
        "renderer": "route-compare",
        "title": "多城市路线参考价",
        "data": route_artifact_data(),
        "provenance": {"plugin": "route_planner", "tool": "compare_routes", "demo": False},
    })


class _RouteHarnessContext:
    async def __aenter__(self):
        # Pin the host date so the fixed 2026-12-23 fixture stays in the future.
        from src.agent import router as router_module
        from src.plugin_host.registry import PluginRegistry

        self._original_today = router_module._agent_today
        router_module._agent_today = lambda: TODAY
        h = Harness(await PluginRegistry().load())
        h.install()
        self.harness = h
        return h

    async def __aexit__(self, *_exc):
        from src.agent import router as router_module

        router_module._agent_today = self._original_today
        app.dependency_overrides.clear()


@pytest.fixture
def route_harness():
    def build():
        return _RouteHarnessContext()

    return build


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------


def test_room_type_defaults_and_validation():
    assert RouteDraft().room_type == "大床房"
    assert RouteDraft(room_type="双床房").room_type == "双床房"
    assert RouteDraft(room_type=" 亲子房 ").room_type == "亲子房"
    assert RouteDraft(room_type="套房").room_type == "套房"
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RouteDraft(room_type="")
    with pytest.raises(ValidationError):
        RouteDraft(room_type="   ")
    with pytest.raises(ValidationError):
        RouteDraft(room_type="房" * 21)
    with pytest.raises(ValidationError):
        RouteDraft(room_type=123)
    candidate = build_candidates(RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        days_total=5,
        start_date=date(2026, 12, 23),
        preferences="经典景点",
        days_per_city=[2, 3],
        return_to_origin=True,
        travelers=3,
        room_type="亲子房",
    ))[0]
    assert candidate.room_type == "亲子房"
    assert candidate.rooms == 2


def test_real_session_9_to_10_day_merge_updates_end_date():
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 9,
        "start_date": "2026-12-23",
        "end_date": "2026-12-31",
        "preferences": "经典景点",
        "days_per_city": [3, 2, 5],
        "return_to_origin": True,
        "pending": "days_mismatch",
    })
    assert draft.end_date == date(2026, 12, 31)
    answer = parse_answer(draft, "按 10 天｜把总天数改成 10 天", TODAY)
    assert answer == {"days_total": 10}
    merged, _ = AgentRunner._merge_route_answer(draft, answer)
    assert merged.days_total == 10
    assert merged.end_date == date(2027, 1, 1)
    payload = merged.model_dump(mode="json")
    assert payload["end_date"] == "2027-01-01"
    # Planner request payload uses the same single formula.
    assert draft_end_date(merged.start_date, merged.days_total, merged.return_to_origin).isoformat() == "2027-01-01"


@pytest.mark.asyncio
async def test_real_session_merged_draft_artifact_request_end_date_matches_draft():
    from src.agent.loop import AgentConfig
    from src.agent.subagents import DELEGATE_SPECS
    from tests.agent_fakes import ScriptedLLM
    from tests.test_route_delegate import RouteHost

    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 9,
        "start_date": "2026-12-23",
        "end_date": "2026-12-31",
        "preferences": "经典景点",
        "days_per_city": [3, 2, 5],
        "return_to_origin": True,
        "travelers": 1,
        "room_type": "大床房",
        "party_confirmed": True,
        "pending": "days_mismatch",
    })
    answer = parse_answer(draft, "按 10 天｜把总天数改成 10 天", TODAY)
    merged, _ = AgentRunner._merge_route_answer(draft, answer)
    assert merged.end_date == date(2027, 1, 1)
    runner = AgentRunner(ScriptedLLM([]), RouteHost(), AgentConfig())
    outcome, _ = await runner._run_route_planner(
        DELEGATE_SPECS["route_planner"],
        {"request": "比较路线", "constraints": merged.model_dump(mode="json")},
        {"user_id": "u1", "conversation_id": "c1", "today": TODAY},
        "route-parent",
    )
    assert outcome.artifact is not None
    request = outcome.artifact.data["request"]
    assert request["start_date"] == "2026-12-23"
    assert request["days_total"] == 10
    assert request["end_date"] == "2027-01-01"


def test_date_range_answer_is_preserved_after_normalization():
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海"],
        "pending": "date_range",
    })
    answer = parse_answer(draft, "2026-12-23 到 2027-01-01", TODAY)
    merged, _ = AgentRunner._merge_route_answer(draft, answer)
    assert merged.start_date == date(2026, 12, 23)
    assert merged.end_date == date(2027, 1, 1)
    assert merged.days_total == 10


def test_reprice_updates_party_and_rooms_without_mutating_input():
    original = route_artifact_data()
    snapshot = copy.deepcopy(original)

    two = reprice_route_artifact(original, 2, "双床房")
    assert original == snapshot
    assert two["request"]["travelers"] == 2
    assert two["request"]["rooms"] == 1
    assert two["request"]["room_type"] == "双床房"
    complete = next(r for r in two["routes"] if r["order"] == ["广州", "上海", "北京"])
    # Route comparison is transport-only: 300 * 2 = 600.
    assert complete["flight_cny"] == 600
    assert complete["hotel_cny"] is None
    assert complete["total_cny"] == 600
    assert complete["partial_cny"] == 600
    assert complete["complete"] is True
    incomplete = next(r for r in two["routes"] if r["order"] == ["北京", "上海", "广州"])
    assert incomplete["complete"] is False
    assert incomplete["total_cny"] is None
    # 200 * 2 = 400.
    assert incomplete["partial_cny"] == 400
    assert incomplete["missing"] == ["北京-上海-2026-12-26"]

    three = reprice_route_artifact(original, 3, "大床房")
    assert three["request"]["rooms"] == 2
    complete_three = next(r for r in three["routes"] if r["order"] == ["广州", "上海", "北京"])
    # 300 * 3 = 900.
    assert complete_three["total_cny"] == 900
    assert complete_three["flight_cny"] == 900
    assert complete_three["hotel_cny"] is None
    # Room type alone does not change prices.
    three_big = reprice_route_artifact(original, 3, "大床房")
    three_twin = reprice_route_artifact(original, 3, "双床房")
    assert three_big["routes"] == three_twin["routes"]


def test_reprice_reranks_routes_by_new_total():
    data = route_artifact_data()
    data["routes"][0]["legs"] = [
        _route_leg("成都", "广州", "2026-12-23", 100),
        _route_leg("广州", "上海", "2026-12-26", 120),
    ]
    data["routes"][1]["complete"] = True
    data["routes"][1]["legs"] = [
        _route_leg("成都", "北京", "2026-12-23", 150),
        _route_leg("北京", "上海", "2026-12-26", 150),
    ]
    repriced = reprice_route_artifact(data, 1, "大床房")
    # Transport-only: Guangzhou→Shanghai = 220; Beijing→Shanghai = 300.
    assert repriced["routes"][0]["order"] == ["广州", "上海", "北京"]
    assert repriced["routes"][0]["rank"] == 1
    assert repriced["routes"][1]["order"] == ["北京", "上海", "广州"]
    assert repriced["routes"][1]["rank"] == 2
    # With 3 travelers the same order holds (660 vs 900).
    repriced_two = reprice_route_artifact(repriced, 3, "双床房")
    assert [r["rank"] for r in repriced_two["routes"]] == [1, 2]


# ---------------------------------------------------------------------------
# API: party
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_party_action_updates_same_artifact_and_route_draft(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        h.store.route_drafts["s-route"] = {
            "origin": "成都",
            "destinations": ["北京", "上海", "广州"],
            "days_total": 10,
            "start_date": "2026-12-23",
            "preferences": "经典景点",
            "days_per_city": [3, 2, 5],
            "travelers": 1,
            "room_type": "大床房",
            "pending": "leg",
        }
        resp = await h.post({
            "session_id": "s-route",
            "party": {
                "artifact_id": "card-route",
                "travelers": 2,
                "room_type": "双床房",
            },
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        assert [e for e, _ in events] == ["session", "artifact", "text_delta", "done"]
        artifact = next(d for e, d in events if e == "artifact")
        assert artifact["id"] == "card-route"
        assert artifact["data"]["request"]["travelers"] == 2
        assert artifact["data"]["request"]["rooms"] == 1
        assert artifact["data"]["request"]["room_type"] == "双床房"
        route = next(r for r in artifact["data"]["routes"] if r["order"] == ["广州", "上海", "北京"])
        assert route["total_cny"] == 600
        assert [d for e, d in events if e == "text_delta"] == [{
            "agent": "host", "delta": "已更新为 2 人 · 1 间双床房，参考价已重新计算。",
        }]
        assert events[-1] == ("done", {"reason": "completed"})
        assert len(h.store.artifacts) == 1
        assert h.store.artifacts[0]["data"]["request"]["travelers"] == 2
        draft = h.store.route_drafts["s-route"]
        assert draft["travelers"] == 2
        assert draft["room_type"] == "双床房"
        assert draft["end_date"] == "2027-01-01"
        users = [r for r in h.store.rows if r["role"] == "user"]
        assistants = [r for r in h.store.rows if r["role"] == "assistant"]
        assert [r["content"] for r in users] == ["改为 2 人 · 1 间双床房"]
        assert [r["content"] for r in assistants] == ["已更新为 2 人 · 1 间双床房，参考价已重新计算。"]


@pytest.mark.asyncio
async def test_party_action_without_route_draft_only_updates_card(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        resp = await h.post({
            "session_id": "s-route",
            "party": {"artifact_id": "card-route", "travelers": 3, "room_type": "大床房"},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifact = next(d for e, d in events if e == "artifact")
        assert artifact["data"]["request"]["rooms"] == 2
        assert "s-route" not in h.store.route_drafts


@pytest.mark.asyncio
async def test_party_action_rejects_bad_artifact_and_payload(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        # Wrong renderer
        h.store.artifacts[0]["renderer"] = "flight-list"
        resp = await h.post({
            "session_id": "s-route",
            "party": {"artifact_id": "card-route", "travelers": 2, "room_type": "双床房"},
        })
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "artifact_renderer_mismatch"
        h.store.artifacts[0]["renderer"] = "route-compare"

        # Missing artifact
        resp = await h.post({
            "session_id": "s-route",
            "party": {"artifact_id": "nope", "travelers": 2, "room_type": "双床房"},
        })
        assert resp.status_code == 404

        # Cross-user / cross-conversation
        h.store.artifacts[0]["user_id"] = "other"
        resp = await h.post({
            "session_id": "s-route",
            "party": {"artifact_id": "card-route", "travelers": 2, "room_type": "双床房"},
        })
        assert resp.status_code == 404
        h.store.artifacts[0]["user_id"] = "owner-a"
        h.store.artifacts[0]["conversation_id"] = "other-session"
        resp = await h.post({
            "session_id": "s-route",
            "party": {"artifact_id": "card-route", "travelers": 2, "room_type": "双床房"},
        })
        assert resp.status_code == 404
        h.store.artifacts[0]["conversation_id"] = "s-route"

        # Pydantic validation rejects invalid values and missing session.
        for body in (
            {"session_id": "s-route", "party": {"artifact_id": "card-route", "travelers": 0, "room_type": "大床房"}},
            {"session_id": "s-route", "party": {"artifact_id": "card-route", "travelers": 10, "room_type": "大床房"}},
            {"session_id": "s-route", "party": {"artifact_id": "card-route", "travelers": 2, "room_type": ""}},
            {"session_id": "s-route", "party": {"artifact_id": "card-route", "travelers": 2, "room_type": "房" * 21}},
            {"party": {"artifact_id": "card-route", "travelers": 2, "room_type": "双床房"}},
        ):
            resp = await h.post(body)
            assert resp.status_code == 422
        assert h.store.rows == []
        assert len(h.store.artifacts) == 1
        assert h.store.artifacts[0]["data"]["request"]["travelers"] == 1


# ---------------------------------------------------------------------------
# API: route_choice
# ---------------------------------------------------------------------------


class FakePlanner:
    def __init__(self, calls: list[dict]):
        self.calls = calls

    async def run(self, query, **kwargs):
        params = kwargs.get("accumulated_params") or {}
        self.calls.append({
            "query": query,
            "params": copy.deepcopy(params),
            "request_id": kwargs.get("request_id"),
            "thread_id": kwargs.get("thread_id"),
            "skip_transport": kwargs.get("skip_transport"),
        })
        days = int(params.get("days") or 1)
        city = str(params.get("dest") or "城市")
        return TripState(
            request_id=kwargs["request_id"],
            raw_query=query,
            itinerary=Itinerary(
                title=f"{city}行程",
                days=[
                    DayPlan(
                        day_index=index + 1,
                        theme=f"{city}第{index + 1}天",
                        items=[PlanItem(
                            type="poi",
                            name=f"{city}景点",
                            time="09:00",
                            source="rag:test",
                            description="值得慢慢逛。",
                        )],
                    )
                    for index in range(days)
                ],
            ),
        )


def _route_choice_call_arguments(llm: ScriptedLLM) -> dict[str, dict]:
    messages = llm.calls[0]["messages"]
    calls = {}
    for message in messages:
        for tool_call in message.get("tool_calls") or []:
            fn = tool_call.get("function") or {}
            if fn.get("name") == "delegate_trip_planner":
                calls[tool_call.get("id")] = json.loads(fn.get("arguments") or "{}")
    return calls


@pytest.mark.asyncio
async def test_route_choice_end_to_end_uses_exact_constraints_and_single_itinerary(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        h.store.route_drafts["s-route"] = {
            "origin": "成都",
            "destinations": ["北京", "上海", "广州"],
            "days_total": 9,
            "start_date": "2026-12-23",
            "end_date": "2026-12-31",
            "preferences": "经典景点",
            "days_per_city": [3, 2, 5],
            "travelers": 1,
            "room_type": "大床房",
            "order": None,
            "pending": "leg",
            "pending_leg": "x",
            "pending_legs": ["x"],
            "pending_hotel_keys": [["a", "b", "c"]],
        }
        planner_calls: list[dict] = []
        h.script_agents(
            main=["已按你选择的路线生成 10 天行程。"],
            orchestrator=lambda: FakePlanner(planner_calls),
        )
        resp = await h.post({
            "session_id": "s-route",
            "route_choice": {"artifact_id": "card-route", "route_index": 0},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifacts = [d for e, d in events if e == "artifact"]
        assert len(artifacts) == 2
        itinerary_artifact = next(a for a in artifacts if a["renderer"] == "itinerary")
        hotel_artifact = next(a for a in artifacts if a["renderer"] == "hotel-list")
        assert itinerary_artifact["renderer"] == "itinerary"
        assert hotel_artifact["title"] == "行程酒店推荐"
        assert [stay["city"] for stay in hotel_artifact["data"]["stays"]] == [
            "广州", "上海", "北京",
        ]
        assert hotel_artifact["data"]["stays"][0]["anchor"] == "广州景点"
        assert itinerary_artifact["title"] == "广州→上海→北京 · 10 天行程"
        days = itinerary_artifact["data"]["days"]
        assert len(days) == 10
        assert [d["city"] for d in days] == ["广州"] * 5 + ["上海"] * 2 + ["北京"] * 3
        assert days[0]["date"] == "2026-12-23"
        assert days[-1]["date"] == "2027-01-01"
        tool_calls = [d for e, d in events if e == "tool_call"]
        assert len(tool_calls) == 1
        assert tool_calls[0]["tool"] == "delegate_trip_planner"

        # Constraints passed by host are exact, independent of model rephrasing.
        main_llm = h.llms[-1]
        args_map = _route_choice_call_arguments(main_llm)
        assert len(args_map) == 1
        call_args = next(iter(args_map.values()))
        constraints = call_args["constraints"]
        assert constraints["order"] == ["广州", "上海", "北京"]
        assert constraints["days_per_city"] == {"广州": 5, "上海": 2, "北京": 3}
        assert constraints["start_date"] == "2026-12-23"
        assert constraints["end_date"] == "2027-01-01"
        assert constraints["days_total"] == 10
        assert constraints["travelers"] == 1
        # Main agent sees the tool digest before its final reply.
        tool_messages = [
            m for m in main_llm.calls[0]["messages"] if m.get("role") == "tool"
        ]
        assert tool_messages and "广州→上海→北京" in tool_messages[-1]["content"]
        assert "2027-01-01" in tool_messages[-1]["content"]

        # Three cities ran in parallel as one delegation.
        by_city = {call["params"]["dest"]: call for call in planner_calls}
        assert set(by_city) == {"广州", "上海", "北京"}
        assert by_city["广州"]["params"]["days"] == 5
        assert by_city["广州"]["params"]["start_date"] == "2026-12-23"
        assert by_city["上海"]["params"]["days"] == 2
        assert by_city["上海"]["params"]["start_date"] == "2026-12-28"
        assert by_city["北京"]["params"]["days"] == 3
        assert by_city["北京"]["params"]["start_date"] == "2026-12-30"
        assert all(call["skip_transport"] is True for call in planner_calls)
        assert len({call["request_id"] for call in planner_calls}) == 3
        assert len({call["thread_id"] for call in planner_calls}) == 3

        # Persistence: one user message, final assistant reply, updated draft.
        users = [r for r in h.store.rows if r["role"] == "user"]
        assert [r["content"] for r in users] == ["选择方案：广州→上海→北京，生成逐日行程"]
        assert any(
            r["role"] == "assistant" and "已按你选择的路线生成 10 天行程" in r["content"]
            for r in h.store.rows
        )
        draft = h.store.route_drafts["s-route"]
        assert draft["order"] == ["广州", "上海", "北京"]
        assert draft["end_date"] == "2027-01-01"
        assert draft["pending"] is None
        assert draft["pending_leg"] is None
        assert draft["pending_legs"] == []
        assert draft["pending_hotel_keys"] == []
        # Route card remains stored once (same id), plus the single itinerary.
        assert [a["renderer"] for a in h.store.artifacts].count("route-compare") == 1
        assert [a["renderer"] for a in h.store.artifacts].count("itinerary") == 1
        assert [a["renderer"] for a in h.store.artifacts].count("hotel-list") == 1
        assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_route_choice_after_party_edit_uses_updated_travelers(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        party_resp = await h.post({
            "session_id": "s-route",
            "party": {"artifact_id": "card-route", "travelers": 2, "room_type": "双床房"},
        })
        assert party_resp.status_code == 200
        planner_calls: list[dict] = []
        h.script_agents(
            main=["已生成行程。"],
            orchestrator=lambda: FakePlanner(planner_calls),
        )
        resp = await h.post({
            "session_id": "s-route",
            "route_choice": {"artifact_id": "card-route", "route_index": 0},
        })
        assert resp.status_code == 200
        main_llm = h.llms[-1]
        call_args = next(iter(_route_choice_call_arguments(main_llm).values()))
        assert call_args["constraints"]["travelers"] == 2
        assert call_args["request"].count("2 人") == 1
        assert len(planner_calls) == 3


@pytest.mark.asyncio
async def test_route_choice_rejects_invalid_artifact_and_constraints(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        original = copy.deepcopy(h.store.artifacts[0])

        async def post_choice(route_index=0, cid="s-route", artifact_id="card-route"):
            return await h.post({
                "session_id": cid,
                "route_choice": {"artifact_id": artifact_id, "route_index": route_index},
            })

        cases = [
            ({"route_index": 5}, 422, "route_choice_invalid"),
            ({"route_index": 21}, 422, "validation_error"),
        ]
        for kwargs, status, code in cases:
            resp = await post_choice(**kwargs)
            assert resp.status_code == status
            assert resp.json()["error"]["code"] == code
        resp = await post_choice(artifact_id="missing")
        assert resp.status_code == 404
        resp = await post_choice(cid="other-session")
        assert resp.status_code == 404

        # Wrong renderer
        h.store.artifacts[0]["renderer"] = "itinerary"
        resp = await post_choice()
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "artifact_renderer_mismatch"
        h.store.artifacts[0]["renderer"] = "route-compare"

        mutations = [
            lambda data: data["routes"][0].__setitem__("order", ["广州", "上海", "深圳"]),
            lambda data: data["request"].pop("days_per_city"),
            lambda data: data["request"].__setitem__("days_per_city", {"北京": 3, "上海": 2, "广州": 4}),
            lambda data: data["request"].__setitem__("start_date", "2026-12-20"),
            lambda data: data["request"].__setitem__("days_total", 0),
            lambda data: data["request"].__setitem__("start_date", "not-a-date"),
        ]
        for mutate in mutations:
            h.store.artifacts[0] = copy.deepcopy(original)
            mutate(h.store.artifacts[0]["data"])
            resp = await post_choice()
            assert resp.status_code == 422
            assert resp.json()["error"]["code"] == "route_choice_invalid"

        # Cross-user access
        h.store.artifacts[0] = copy.deepcopy(original)
        h.store.artifacts[0]["user_id"] = "other"
        resp = await post_choice()
        assert resp.status_code == 404

        assert h.store.rows == []
        assert len(h.store.artifacts) == 1
        assert all(not llm.calls for llm in h.llms)


@pytest.mark.asyncio
async def test_route_choice_exactly_one_and_session_required(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        base = {"artifact_id": "card-route", "route_index": 0}
        invalid_bodies = [
            {"session_id": "s-route", "route_choice": base, "message": "hi"},
            {"session_id": "s-route", "route_choice": base, "lock": {"artifact_id": "a", "item_index": 0}},
            {"session_id": "s-route", "route_choice": base, "party": {"artifact_id": "a", "travelers": 2, "room_type": "大床房"}},
            {"session_id": "s-route", "route_choice": base, "confirm": {"call_id": "c", "approve": True}},
            {"session_id": "s-route", "route_choice": base, "resume": {"task_id": "t", "version": 1}},
            {"route_choice": base},
        ]
        for body in invalid_bodies:
            resp = await h.post(body)
            assert resp.status_code == 422
        assert h.store.rows == []
        assert len(h.store.artifacts) == 1


@pytest.mark.asyncio
async def test_route_choice_planner_timeout_is_reported_to_main_agent_without_fabricated_artifact(
    route_harness, monkeypatch,
):
    from src.plugin_host.outcome import ToolOutcome, ToolStatus

    async def timed_out(self, *args, **kwargs):
        return ToolOutcome(
            status=ToolStatus.TIMEOUT,
            content="[TIMEOUT] 多城行程生成超过本轮剩余时间，已取消",
            error_code="turn_timeout",
            extra={"summary": "多城行程生成超过本轮剩余时间，已取消"},
        ), []

    monkeypatch.setattr(AgentRunner, "_run_trip_planner", timed_out)

    async with route_harness() as h:
        seed_conversation(h.store)
        h.script_agents(main=["行程生成超时，请稍后再试。"])
        resp = await h.post({
            "session_id": "s-route",
            "route_choice": {"artifact_id": "card-route", "route_index": 0},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        assert not [d for e, d in events if e == "artifact" and d["renderer"] == "itinerary"]
        tool_results = [d for e, d in events if e == "tool_result"]
        assert tool_results and tool_results[0]["status"] == "TIMEOUT"
        main_llm = h.llms[-1]
        tool_messages = [
            m for m in main_llm.calls[0]["messages"] if m.get("role") == "tool"
        ]
        assert tool_messages and "TIMEOUT" in tool_messages[-1]["content"]
        assert [a["renderer"] for a in h.store.artifacts].count("itinerary") == 0
        assert any(
            r["role"] == "assistant" and "行程生成超时" in r["content"]
            for r in h.store.rows
        )


@pytest.mark.asyncio
async def test_route_artifact_request_uses_single_date_formula_and_party_fields():
    from tests.test_route_delegate import RouteHost, _plan

    constraints = {
        "origin": "成都",
        "destinations": ["北京", "上海"],
        "days_total": 9,
        "start_date": "2028-01-15",
        "end_date": "2028-01-22",
        "preferences": "经典景点",
        "days_per_city": [4, 5],
        "return_to_origin": True,
        "travelers": 3,
        "room_type": "双床房",
        "party_confirmed": True,
    }
    outcome, _ = await _plan(RouteHost(), constraints)
    assert outcome.artifact is not None
    data = outcome.artifact.data
    request = data["request"]
    assert request["end_date"] == "2028-01-23"
    assert request["travelers"] == 3
    assert request["rooms"] == 2
    assert request["room_type"] == "双床房"
    assert all("room_type" not in route for route in data["routes"])


@pytest.mark.asyncio
async def test_party_action_accepts_custom_room_type(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        resp = await h.post({
            "session_id": "s-route",
            "party": {
                "artifact_id": "card-route",
                "travelers": 2,
                "room_type": "亲子房",
            },
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifact = next(d for e, d in events if e == "artifact")
        assert artifact["data"]["request"]["room_type"] == "亲子房"
        assert artifact["data"]["request"]["travelers"] == 2
        assert [d for e, d in events if e == "text_delta"] == [{
            "agent": "host",
            "delta": "已更新为 2 人 · 1 间亲子房，参考价已重新计算。",
        }]


@pytest.mark.asyncio
async def test_route_choice_planner_failure_is_reported_to_main_agent_without_fabricated_artifact(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)

        class BrokenPlanner:
            async def run(self, query, **kwargs):
                raise RuntimeError("planner down")

        h.script_agents(
            main=["行程生成失败，请稍后再试。"],
            orchestrator=lambda: BrokenPlanner(),
        )
        resp = await h.post({
            "session_id": "s-route",
            "route_choice": {"artifact_id": "card-route", "route_index": 0},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        assert not [d for e, d in events if e == "artifact" and d["renderer"] == "itinerary"]
        tool_results = [d for e, d in events if e == "tool_result"]
        assert tool_results and tool_results[0]["status"] == "ERROR"
        main_llm = h.llms[-1]
        tool_messages = [
            m for m in main_llm.calls[0]["messages"] if m.get("role") == "tool"
        ]
        assert tool_messages and "[ERROR]" in tool_messages[-1]["content"]
        assert [a["renderer"] for a in h.store.artifacts].count("itinerary") == 0
        assert any(
            r["role"] == "assistant" and "行程生成失败" in r["content"]
            for r in h.store.rows
        )
