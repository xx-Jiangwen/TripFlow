"""Tests for route party editing, date consistency, and structured route choice."""

from __future__ import annotations

import copy
import json
from contextlib import ExitStack
from datetime import date
from unittest.mock import patch

import pytest

from src.agent.loop import AgentRunner
from src.agent.turn_service import TurnRuntime
from src.agent.route import actions as route_actions
from src.agent.route_itinerary import compose_final_itinerary
from src.agent.route.workflow import RouteWorkflow
from src.agent.route_plan import (
    RouteDraft,
    build_candidates,
    draft_end_date,
    parse_answer,
    reprice_route_artifact,
)
from src.api import app
from src.models import DayPlan, Itinerary, PlanItem
from src.agent.planner import PlannerResult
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
        "party_confirmed": True,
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
        # Pin every route entry point to the same today so the fixed fixture
        # remains relative to this harness instead of the wall clock.
        from src.plugin_host.registry import PluginRegistry

        self._patches = ExitStack()
        try:
            self._patches.enter_context(
                patch(
                    "src.agent.route.actions._agent_today",
                    return_value=TODAY,
                ),
            )
            self._patches.enter_context(
                patch(
                    "src.agent.route.queries._route_today",
                    return_value=TODAY,
                ),
            )
            self._patches.enter_context(
                patch(
                    "src.agent.route.planner._route_today",
                    return_value=TODAY,
                ),
            )
            self._patches.enter_context(
                patch(
                    "src.agent.route.stages._route_today",
                    return_value=TODAY,
                ),
            )
            h = Harness(await PluginRegistry().load())
            h.install()
            self.harness = h
            return h
        except BaseException:
            self._patches.close()
            raise

    async def __aexit__(self, *_exc):
        app.dependency_overrides.clear()
        self._patches.close()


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
    merged, _ = RouteWorkflow._merge_route_answer(draft, answer)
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
    merged, _ = RouteWorkflow._merge_route_answer(draft, answer)
    assert merged.end_date == date(2027, 1, 1)
    runner = AgentRunner(ScriptedLLM([]), RouteHost(), AgentConfig())
    outcome, _ = await runner.route._run_route_planner(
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
    merged, _ = RouteWorkflow._merge_route_answer(draft, answer)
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
    assert two["request"]["party_confirmed"] is True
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
        return PlannerResult(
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
            if fn.get("name") == "delegate_attraction_planner":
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
            planner_factory=lambda: FakePlanner(planner_calls),
        )
        resp = await h.post({
            "session_id": "s-route",
            "route_choice": {"artifact_id": "card-route", "route_index": 0},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifacts = [d for e, d in events if e == "artifact"]
        assert len(artifacts) == 1
        itinerary_artifact = artifacts[0]
        assert itinerary_artifact["renderer"] == "itinerary"
        assert itinerary_artifact["title"] == "广州→上海→北京 · 10 天行程"
        provenance = itinerary_artifact["provenance"]
        assert provenance["stage"] == "attraction"
        assert provenance["route_artifact_id"] == "card-route"
        assert [stay["city"] for stay in provenance["stays"]] == [
            "广州", "上海", "北京",
        ]
        assert provenance["anchors"]["广州"] == "广州景点"
        days = itinerary_artifact["data"]["days"]
        assert len(days) == 10
        assert [d["city"] for d in days] == ["广州"] * 5 + ["上海"] * 2 + ["北京"] * 3
        assert days[0]["date"] == "2026-12-23"
        assert days[-1]["date"] == "2027-01-01"
        tool_calls = [d for e, d in events if e == "tool_call"]
        assert len(tool_calls) == 1
        assert tool_calls[0]["tool"] == "delegate_attraction_planner"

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
        assert [r["content"] for r in users] == ["选择方案：广州→上海→北京，生成景点分配"]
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
        # Route card remains stored once (same id), plus the attraction draft.
        assert [a["renderer"] for a in h.store.artifacts].count("route-compare") == 1
        assert [a["renderer"] for a in h.store.artifacts].count("itinerary") == 1
        assert [a["renderer"] for a in h.store.artifacts].count("hotel-list") == 0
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
            planner_factory=lambda: FakePlanner(planner_calls),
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

    monkeypatch.setattr(RouteWorkflow, "_run_attraction_planner", timed_out)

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
            planner_factory=lambda: BrokenPlanner(),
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


# ---------------------------------------------------------------------------
# API: staged attraction confirm -> hotel options -> hotel choice -> final itinerary
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hotel_stage_party_retry_keeps_the_same_pending_attraction():
    store = MemoryStore()
    seed_conversation(store)
    _seed_staged_artifacts(store)
    runtime = object.__new__(TurnRuntime)
    runtime.store = store
    runtime.principal = "owner-a"
    runtime.cid = "s-route"
    runtime.tix = 4
    runtime.message = "还没想好"
    runtime.hotel_pending_resume_call = None
    runtime.route_party_resume_need_input = None
    runtime.resumed_party_artifact_event = None
    runtime.route_draft = {
        "origin": "成都",
        "destinations": ["北京", "上海"],
        "days_total": 2,
        "start_date": "2027-10-01",
        "days_per_city": [1, 1],
        "pending": "party",
        "pending_attraction_artifact_id": "attr-1",
        "pending_hotel_constraints": {
            "itinerary_artifact_id": "attr-1",
            "stays": [],
        },
    }

    await runtime._resume_hotel_party_pending()

    assert runtime.hotel_pending_resume_call is None
    assert runtime.route_party_resume_need_input["field"] == "route_party"
    assert runtime.route_party_resume_need_input["input_type"] == "party"
    assert runtime.route_party_resume_need_input["question"] == "没认出人数和房型，请重新选择"
    assert store.route_drafts["s-route"]["pending"] == "party"
    assert store.route_drafts["s-route"]["pending_attraction_artifact_id"] == "attr-1"


def _seed_staged_artifacts(store: MemoryStore, *, user: str = "owner-a", cid: str = "s-route") -> None:
    store.artifacts.append({
        "id": "attr-1",
        "conversation_id": cid,
        "user_id": user,
        "turn_index": 1,
        "tool_call_id": "attr-call",
        "renderer": "itinerary",
        "title": "广州→上海 · 3 天行程",
        "data": {
            "title": "广州→上海 · 3 天行程",
            "days": [
                {
                    "day_index": 1,
                    "city": "广州",
                    "date": "2026-12-23",
                    "theme": "广州",
                    "items": [{"type": "poi", "name": "广州塔", "source": "rag:test"}],
                },
                {
                    "day_index": 2,
                    "city": "上海",
                    "date": "2026-12-24",
                    "theme": "上海",
                    "items": [{"type": "poi", "name": "外滩", "source": "rag:test"}],
                },
            ],
        },
        "provenance": {
            "plugin": "trip_planner",
            "tool": "attraction_plan",
            "stage": "attraction",
            "route_artifact_id": "card-route",
            "route_index": 0,
            "stays": [
                {"city": "广州", "checkin": "2026-12-23", "checkout": "2026-12-24", "nights": 1},
                {"city": "上海", "checkin": "2026-12-24", "checkout": "2026-12-25", "nights": 1},
            ],
            "anchors": {"广州": "广州塔", "上海": "外滩"},
        },
    })
    store.artifacts.append({
        "id": "hotels-1",
        "conversation_id": cid,
        "user_id": user,
        "turn_index": 2,
        "tool_call_id": "hotel-call",
        "renderer": "hotel-list",
        "title": "选择酒店",
        "data": {
            "stays": [
                {
                    "city": "广州",
                    "checkin": "2026-12-23",
                    "checkout": "2026-12-24",
                    "nights": 1,
                    "stayKey": "广州|2026-12-23|2026-12-24",
                    "status": "ok",
                    "anchor": "广州塔",
                    "anchor_matched": True,
                    "anchor_fallback": False,
                    "price_cny_per_night": 400,
                    "total_cny": 400,
                    "message": "",
                    "hotels": [
                        {"name": "广州塔酒店", "area": "海珠区", "price_cny_per_night": 400},
                        {"name": "珠江酒店", "area": "天河区", "price_cny_per_night": 300},
                    ],
                },
                {
                    "city": "上海",
                    "checkin": "2026-12-24",
                    "checkout": "2026-12-25",
                    "nights": 1,
                    "stayKey": "上海|2026-12-24|2026-12-25",
                    "status": "ok",
                    "anchor": "外滩",
                    "anchor_matched": True,
                    "anchor_fallback": False,
                    "price_cny_per_night": 500,
                    "total_cny": 500,
                    "message": "",
                    "hotels": [{"name": "外滩酒店", "area": "黄浦区", "price_cny_per_night": 500}],
                },
            ],
            "hotels": [
                {"name": "广州塔酒店", "area": "海珠区", "price_cny_per_night": 400},
                {"name": "珠江酒店", "area": "天河区", "price_cny_per_night": 300},
                {"name": "外滩酒店", "area": "黄浦区", "price_cny_per_night": 500},
            ],
            "notes": ["价格供参考"],
        },
        "provenance": {
            "plugin": "test-hotel",
            "tool": "recommend_hotels",
            "stage": "hotel_options",
            "itinerary_artifact_id": "attr-1",
            "route_artifact_id": "card-route",
        },
    })


@pytest.mark.asyncio
async def test_staged_flow_confirm_attraction_options_and_final_itinerary(route_harness, monkeypatch):
    from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus

    async def fake_hotel_stage(
        self, plan, itinerary, context, *, cfg, parent_call_id, deadline=None,
        stays=None, anchors=None, itinerary_artifact_id=None, route_artifact_id=None,
    ):
        records = []
        flat = []
        for stay in stays or []:
            key = f"{stay.city}|{stay.checkin}|{stay.checkout}"
            name = f"{stay.city}景点酒店"
            hotel = {
                "name": name,
                "area": stay.city,
                "price_cny_per_night": 400,
                "link": f"https://example.test/{stay.city}",
                "city": stay.city,
                "checkin": stay.checkin,
                "checkout": stay.checkout,
                "stayKey": key,
            }
            records.append({
                "city": stay.city,
                "checkin": stay.checkin,
                "checkout": stay.checkout,
                "nights": stay.nights,
                "stayKey": key,
                "status": "ok",
                "anchor": (anchors or {}).get(stay.city, ""),
                "anchor_matched": bool((anchors or {}).get(stay.city)),
                "anchor_fallback": False,
                "price_cny_per_night": 400,
                "total_cny": 400 * stay.nights,
                "hotels": [hotel],
                "message": "",
            })
            flat.append(hotel)
        artifact = Artifact(
            id="hotel-test",
            renderer="hotel-list",
            title="选择酒店",
            data={"stays": records, "hotels": flat, "notes": ["价格供参考"]},
            provenance={
                "plugin": "fake-hotel",
                "tool": "recommend_hotels",
                "demo": False,
                "fallback": False,
                "sources": ["fake-hotel"],
                "stage": "hotel_options",
                "itinerary_artifact_id": itinerary_artifact_id,
                "route_artifact_id": route_artifact_id,
            },
        )
        return artifact, [], "酒店推荐（测试）：已按景点推荐"

    monkeypatch.setattr(RouteWorkflow, "_run_itinerary_hotel_stage", fake_hotel_stage)

    async with route_harness() as h:
        seed_conversation(h.store)
        h.store.artifacts[0]["data"]["request"]["party_confirmed"] = False
        h.store.artifacts[0]["data"]["request"]["start_date"] = "2027-10-01"
        h.store.artifacts[0]["data"]["request"]["end_date"] = "2027-10-10"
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
            "pending_hotel_keys": [],
        }

        # 1) Route choice -> attraction allocation draft, not hotels.
        h.script_agents(main=["景点分配已生成。"], planner_factory=lambda: FakePlanner([]))
        resp = await h.post({
            "session_id": "s-route",
            "route_choice": {"artifact_id": "card-route", "route_index": 0},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        drafted = [d for e, d in events if e == "artifact" and d["renderer"] == "itinerary"]
        assert drafted, [d for e, d in events if e in {"tool_result", "error"}]
        draft = drafted[0]
        assert draft["provenance"]["stage"] == "attraction"
        assert not [d for e, d in events if e == "artifact" and d["renderer"] == "hotel-list"]

        # 2) Confirm attractions -> the party question, before any hotel query.
        h.script_agents(main=[])
        resp = await h.post({
            "session_id": "s-route",
            "attraction_confirm": {"artifact_id": draft["id"]},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        party = dict(events)["need_input"]
        assert party["field"] == "route_party"
        assert party["input_type"] == "party"
        assert party["travelers"] == 1
        assert party["room_type"] == "大床房"
        assert not [d for e, d in events if e == "artifact" and d["renderer"] == "hotel-list"]
        pending_draft = h.store.route_drafts["s-route"]
        assert pending_draft["pending"] == "party"
        assert pending_draft["pending_attraction_artifact_id"] == draft["id"]
        assert h.store.pending_need_input["s-route"]["slot"] == "route_party"
        tool_results = [d for e, d in events if e == "tool_result"]
        assert tool_results[-1]["status"] == "DENIED"
        assert tool_results[-1]["error_code"] == "need_input"
        assert not any(
            r["role"] == "assistant" and "已按景点推荐酒店" in r["content"]
            for r in h.store.rows
        )

        # 3) Answer the modal -> continue the same draft and rerun no route query.
        h.script_agents(main=["已按景点推荐酒店，请选择。"])
        resp = await h.post({
            "session_id": "s-route",
            "message": "同行 2 人 · 1 间双床房",
            "answer_to": "route_party",
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        hotel = next(d for e, d in events if e == "artifact" and d["renderer"] == "hotel-list")
        assert hotel["data"] and hotel["provenance"]["stage"] == "hotel_options"
        assert hotel["provenance"]["itinerary_artifact_id"] == draft["id"]
        assert hotel["provenance"]["route_artifact_id"] == "card-route"
        assert [s["city"] for s in hotel["data"]["stays"]] == ["广州", "上海", "北京"]
        assert all(s["stayKey"] for s in hotel["data"]["stays"])
        assert hotel["data"]["stays"][0]["anchor"] == "广州景点"
        route_card = next(d for e, d in events if e == "artifact" and d["renderer"] == "route-compare")
        assert route_card["id"] == "card-route"
        assert route_card["data"]["request"]["party_confirmed"] is True
        assert route_card["data"]["request"]["travelers"] == 2
        assert route_card["data"]["request"]["room_type"] == "双床房"
        assert h.store.route_drafts["s-route"]["party_confirmed"] is True
        assert h.store.route_drafts["s-route"]["pending"] is None
        assert not [
            d for e, d in events
            if e == "tool_call" and d.get("tool") == "delegate_route_planner"
        ]
        tool_calls = [d for e, d in events if e == "tool_call"]
        assert tool_calls[0]["tool"] == "delegate_hotel_planner"
        assert any(
            r["role"] == "user" and r["content"] == "同行 2 人 · 1 间双床房"
            for r in h.store.rows
        )
        assert events[-1] == ("done", {"reason": "completed"})

        # 4) Select hotels -> final itinerary combining flights, attractions, hotels.
        selections = [
            {"stay_key": stay["stayKey"], "hotel_index": 0}
            for stay in hotel["data"]["stays"]
        ]
        h.script_agents(main=["已生成最终行程，含机票、景点和所选酒店。"])
        resp = await h.post({
            "session_id": "s-route",
            "hotel_choice": {
                "artifact_id": hotel["id"],
                "selections": selections,
            },
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifacts = [d for e, d in events if e == "artifact"]
        assert len(artifacts) == 1
        final = artifacts[0]
        assert final["renderer"] == "itinerary"
        assert final["provenance"]["stage"] == "final"
        assert final["title"].endswith("· 最终版")
        assert final["provenance"]["itinerary_artifact_id"] == draft["id"]
        assert final["provenance"]["hotel_artifact_id"] == hotel["id"]
        assert len(final["data"]["days"]) == 10
        assert [row["name"] for row in final["data"]["hotels"]] == [
            "广州景点酒店", "上海景点酒店", "北京景点酒店",
        ]
        assert final["data"]["hotels"][0]["stayKey"].startswith("广州|")
        assert final["data"]["hotels"][0]["anchor"] == "广州景点"
        assert len(final["data"]["flights"]) == 1
        assert final["data"]["flights"][0]["origin"] == "成都"
        assert final["data"]["flights"][0]["dest"] == "广州"
        assert final["data"]["travelers"] == 2
        assert final["data"]["room_type"] == "双床房"
        assert final["data"]["party_confirmed"] is True
        day_items = final["data"]["days"][0]["items"]
        assert any(
            item["type"] == "transport" and item["source"] == "confirmed:flight"
            for item in day_items
        )
        assert any(
            item["type"] == "stay" and item["name"] == "广州景点酒店"
            and item["source"] == "confirmed:hotel"
            for item in day_items
        )
        tool_calls = [d for e, d in events if e == "tool_call"]
        assert tool_calls[0]["tool"] == "delegate_final_itinerary"
        assert any(
            r["role"] == "user" and r["content"] == "已选定酒店，生成最终行程"
            for r in h.store.rows
        )
        assert [a["renderer"] for a in h.store.artifacts].count("itinerary") == 2
        assert [a["renderer"] for a in h.store.artifacts].count("hotel-list") == 1
        assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_staged_action_validation_and_ownership(route_harness):
    async with route_harness() as h:
        seed_conversation(h.store)
        _seed_staged_artifacts(h.store)
        original_count = len(h.store.artifacts)

        async def post(body):
            return await h.post(body)

        for body in (
            {"attraction_confirm": {"artifact_id": "attr-1"}},
            {"hotel_choice": {"artifact_id": "hotels-1", "selections": []}},
            {
                "session_id": "s-route",
                "attraction_confirm": {"artifact_id": "attr-1"},
                "message": "hi",
            },
            {
                "session_id": "s-route",
                "hotel_choice": {"artifact_id": "hotels-1", "selections": []},
                "route_choice": {"artifact_id": "card-route", "route_index": 0},
            },
            {
                "session_id": "s-route",
                "hotel_choice": {"artifact_id": "hotels-1", "selections": "bad"},
            },
        ):
            resp = await post(body)
            assert resp.status_code == 422, body

        cases = [
            ({"session_id": "s-route", "attraction_confirm": {"artifact_id": "card-route"}}, 409, "artifact_renderer_mismatch"),
            ({"session_id": "s-route", "hotel_choice": {"artifact_id": "attr-1", "selections": []}}, 409, "artifact_renderer_mismatch"),
            ({"session_id": "s-route", "attraction_confirm": {"artifact_id": "hotels-1"}}, 409, "artifact_renderer_mismatch"),
            ({"session_id": "s-route", "attraction_confirm": {"artifact_id": "missing"}}, 404, None),
            ({"session_id": "s-route", "hotel_choice": {"artifact_id": "missing", "selections": []}}, 404, None),
            # Missing a stay; unknown stay; duplicate; out of range.
            ({"session_id": "s-route", "hotel_choice": {"artifact_id": "hotels-1", "selections": [
                {"stay_key": "广州|2026-12-23|2026-12-24", "hotel_index": 0},
            ]}}, 422, "hotel_choice_invalid"),
            ({"session_id": "s-route", "hotel_choice": {"artifact_id": "hotels-1", "selections": [
                {"stay_key": "广州|2026-12-23|2026-12-24", "hotel_index": 0},
                {"stay_key": "未知", "hotel_index": 0},
            ]}}, 422, "hotel_choice_invalid"),
            ({"session_id": "s-route", "hotel_choice": {"artifact_id": "hotels-1", "selections": [
                {"stay_key": "广州|2026-12-23|2026-12-24", "hotel_index": 0},
                {"stay_key": "广州|2026-12-23|2026-12-24", "hotel_index": 1},
            ]}}, 422, "hotel_choice_invalid"),
            ({"session_id": "s-route", "hotel_choice": {"artifact_id": "hotels-1", "selections": [
                {"stay_key": "广州|2026-12-23|2026-12-24", "hotel_index": 3},
                {"stay_key": "上海|2026-12-24|2026-12-25", "hotel_index": 0},
            ]}}, 422, "hotel_choice_invalid"),
        ]
        for body, status, code in cases:
            resp = await post(body)
            assert resp.status_code == status, (body, resp.text)
            if code is not None:
                assert resp.json()["error"]["code"] == code, (body, resp.text)

        # Stage mismatch on a card with the right renderer.
        h.store.artifacts.append({
            **copy.deepcopy(h.store.artifacts[1]),
            "id": "attr-not-ready",
            "provenance": {"plugin": "trip_planner"},
        })
        resp = await post({
            "session_id": "s-route",
            "attraction_confirm": {"artifact_id": "attr-not-ready"},
        })
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "attraction_confirm_invalid"
        h.store.artifacts.append({
            **copy.deepcopy(h.store.artifacts[2]),
            "id": "hotels-not-ready",
            "provenance": {"plugin": "test-hotel", "stage": "legacy"},
        })
        resp = await post({
            "session_id": "s-route",
            "hotel_choice": {
                "artifact_id": "hotels-not-ready",
                "selections": [],
            },
        })
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "hotel_choice_invalid"

        # Cross-user/cross-conversation access is 404.
        h.store.artifacts[1]["user_id"] = "other"
        resp = await post({
            "session_id": "s-route",
            "attraction_confirm": {"artifact_id": "attr-1"},
        })
        assert resp.status_code == 404
        h.store.artifacts[1]["user_id"] = "owner-a"

        assert h.store.rows == []
        assert len(h.store.artifacts) == original_count + 2


def test_resolve_hotel_choice_supports_same_city_segments_and_explains_errors():
    first_key = "广州|2026-12-23|2026-12-25"
    second_key = "广州|2026-12-25|2026-12-27"
    data = {
        "stays": [
            {
                "city": "广州",
                "checkin": "2026-12-23",
                "checkout": "2026-12-25",
                "nights": 2,
                "stayKey": first_key,
                "hotels": [
                    {"name": "广州塔酒店", "price_cny_per_night": 400},
                    {"name": "珠江酒店", "price_cny_per_night": 350},
                ],
            },
            {
                "city": "广州",
                "checkin": "2026-12-25",
                "checkout": "2026-12-27",
                "nights": 2,
                "stayKey": second_key,
                "hotels": [{"name": "越秀酒店", "price_cny_per_night": 300}],
            },
        ],
    }
    selected = route_actions._resolve_hotel_choice(
        data,
        [
            {"stay_key": first_key, "hotel_index": 1},
            {"stay_key": second_key, "hotel_index": 0},
        ],
    )
    assert [row["stayKey"] for row in selected] == [first_key, second_key]
    assert [row["hotel"]["name"] for row in selected] == ["珠江酒店", "越秀酒店"]
    assert [(row["checkin"], row["checkout"], row["nights"]) for row in selected] == [
        ("2026-12-23", "2026-12-25", 2),
        ("2026-12-25", "2026-12-27", 2),
    ]

    with pytest.raises(
        route_actions.HotelChoiceInvalid,
        match="同一个住宿段只能选择一家酒店",
    ):
        route_actions._resolve_hotel_choice(
            data,
            [
                {"stay_key": first_key, "hotel_index": 0},
                {"stay_key": first_key, "hotel_index": 1},
                {"stay_key": second_key, "hotel_index": 0},
            ],
        )
    with pytest.raises(route_actions.HotelChoiceInvalid) as exc_info:
        route_actions._resolve_hotel_choice(
            data,
            [{"stay_key": second_key, "hotel_index": 0}],
        )
    assert "请为广州 2026-12-23 至 2026-12-25 的住宿选择一家酒店" in str(
        exc_info.value,
    )


def test_final_itinerary_keeps_two_same_city_hotels_dates_items_and_cost():
    draft = Itinerary(
        title="广州慢游",
        days=[
            DayPlan(
                day_index=1,
                city="广州",
                date="2026-12-23",
                theme="老城",
                items=[PlanItem(type="poi", name="沙面", source="rag:test")],
            ),
            DayPlan(
                day_index=2,
                city="广州",
                date="2026-12-25",
                theme="城市",
                items=[PlanItem(type="poi", name="越秀公园", source="rag:test")],
            ),
        ],
    )
    selected = [
        {
            "city": "广州",
            "checkin": "2026-12-23",
            "checkout": "2026-12-25",
            "nights": 2,
            "stayKey": "广州|2026-12-23|2026-12-25",
            "anchor": "广州塔",
            "hotel": {"name": "广州塔酒店", "price_cny_per_night": 400},
        },
        {
            "city": "广州",
            "checkin": "2026-12-25",
            "checkout": "2026-12-27",
            "nights": 2,
            "stayKey": "广州|2026-12-25|2026-12-27",
            "anchor": "越秀公园",
            "hotel": {"name": "越秀酒店", "price_cny_per_night": 300},
        },
    ]

    final, hotels, flights = compose_final_itinerary(
        draft,
        selected_hotels=selected,
        flights=[],
    )

    assert flights == []
    assert [row["stayKey"] for row in hotels] == [
        "广州|2026-12-23|2026-12-25",
        "广州|2026-12-25|2026-12-27",
    ]
    assert [row["total_cny"] for row in hotels] == [800, 600]
    stay_items = [
        (day.date, item.name, item.source, item.cost)
        for day in final.days
        for item in day.items
        if item.type == "stay"
    ]
    assert stay_items == [
        ("2026-12-23", "广州塔酒店", "confirmed:hotel", 800),
        ("2026-12-25", "越秀酒店", "confirmed:hotel", 600),
    ]
    assert final.total_cost_estimate == 1400
