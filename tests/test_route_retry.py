from __future__ import annotations

import copy
from datetime import date, timedelta

import pytest

from src.agent.loop import AgentConfig, AgentRunner, transport_missing_input
from src.agent.resolver import TurnResolver
from src.agent.router import get_agent_runner
from src.agent.route.actions import (
    _merge_route_retry_results,
    _retryable_route_legs,
)
from src.agent.route_plan import RouteDraft
from src.agent.route_parsing import parse_date_range_value
from src.agent.subagents import NeedInput
from src.agent.turn_service import TurnRuntime
from src.agent.store import MySQLConversationStore
from src.agent.store import ResolverContext
from src.agent.events import normalize_need_input
from src.api import app
from src.plugin_host.outcome import ToolStatus, failure
from tests.agent_fakes import ScriptedLLM, parse_sse
from tests.agent_fakes import MemoryStore
from tests.test_route_party_choice import (
    TODAY,
    _RouteHarnessContext,
    _route_leg,
    _seed_staged_artifacts,
    route_artifact_data,
    seed_conversation,
)
from tests.test_route_resume import RouteResumeHost


def _route_retry_fixture() -> dict:
    return {
        "request": {
            "origin": "东京",
            "destinations": ["大阪", "东京"],
            "days_total": 2,
            "start_date": "2027-10-01",
            "end_date": "2027-10-02",
            "days_per_city": {"大阪": 1, "东京": 1},
            "travelers": 1,
            "rooms": 1,
            "room_type": "大床房",
            "party_confirmed": True,
        },
        "routes": [{
            "index": 0,
            "rank": 1,
            "complete": False,
            "order": ["大阪", "东京"],
            "flight_cny": None,
            "hotel_cny": None,
            "total_cny": None,
            "partial_cny": 0,
            "legs": [
                _route_leg("东京", "大阪", "2027-10-01", None),
                _route_leg("大阪", "东京", "2027-10-02", 500),
            ],
            "missing": ["东京-大阪-2027-10-01"],
        }],
        "stats": {"flight_queries": 2, "failed": 1},
        "generated_at": "2027-09-30T10:00:00+08:00",
        "notes": [],
    }


@pytest.fixture
def route_retry_harness():
    return _RouteHarnessContext()


def _install_retry_runner(h):
    host = RouteResumeHost()
    llm = ScriptedLLM([])
    app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(
        llm, host, AgentConfig(),
    )
    return host, llm


class _ResolverStore(MemoryStore):
    async def resolver_context(self, user_id, conversation_id):
        return ResolverContext(
            current_topic=None,
            topics=[],
            conversation_date=TODAY,
        )

    async def get_pending_need_input(self, user_id, conversation_id):
        return self.pending_need_input.get(conversation_id)

    async def clear_pending_need_input(
        self, user_id, conversation_id, *, turn_index=None,
    ):
        self.pending_need_input.pop(conversation_id, None)

    async def record_turn_intent(self, *args, **kwargs):
        return None


class _RateLimitedOnceHost(RouteResumeHost):
    def __init__(self):
        super().__init__()
        self.limited = True

    async def call(
        self,
        name: str,
        args: dict,
        *,
        mount: str,
        refresh: bool = False,
        **kwargs,
    ):
        if self.limited and name == "flight_hotel_mock__search_flights":
            self.limited = False
            self.calls.append({
                "name": name,
                "args": copy.deepcopy(args),
                "mount": mount,
                "refresh": bool(refresh),
            })
            outcome = failure(
                ToolStatus.ERROR,
                "请求过于频繁，请稍后重试",
                code="rate_limited",
            )
            outcome.extra["retry_after_s"] = 0
            return outcome
        return await super().call(
            name, args, mount=mount, refresh=refresh, **kwargs,
        )


@pytest.mark.parametrize(
    "text",
    [
        "2027-10-01 至 2027-10-10",
        "2027年10月1日 到 2027年10月10日",
        "10月1日 至 10月10日",
    ],
)
def test_date_range_parser_accepts_calendar_and_typed_values(text):
    assert parse_date_range_value(text, date(2027, 9, 30)) == (
        date(2027, 10, 1),
        date(2027, 10, 10),
    )


def test_transport_date_need_input_keeps_bounds_through_normalization():
    ref = date(2027, 9, 30)
    missing = transport_missing_input(
        "查询北京酒店",
        {"city": "北京", "城市": "北京"},
        user_text="北京帮我查酒店",
        state=None,
        reference=ref,
    )
    assert missing == {
        "question": "请问入住和退房分别是哪天？",
        "options": [],
        "field": "start_date",
        "input_type": "date_range",
        "min": "2027-09-30",
        "max": "2028-09-29",
    }
    parsed = NeedInput.model_validate(missing)
    assert parsed.input_type == "date_range"
    assert parsed.min == "2027-09-30"
    assert parsed.max == "2028-09-29"
    assert normalize_need_input(missing) == missing


def test_resolver_date_range_pending_answer_sets_both_slot_fields():
    pending = {
        "slot": "start_date",
        "question": "请问入住和退房分别是哪天？",
        "options": [],
        "input_type": "date_range",
        "min": "2027-09-30",
        "max": "2028-09-29",
    }
    assert TurnResolver._pending_answer(
        pending,
        "2027-10-01 至 2027-10-10",
        date(2027, 9, 30),
    ) == {
        "start_date": "2027-10-01",
        "end_date": "2027-10-10",
    }


@pytest.mark.asyncio
async def test_date_range_state_and_synced_route_constraints_prevent_date_reask(trip_pool):
    conversation = MySQLConversationStore(trip_pool)
    turn = await conversation.begin_turn("route-retry-owner", None, "规划路线")
    topic = await conversation.create_topic(
        "route-retry-owner",
        turn.conversation_id,
        turn_index=turn.turn_index,
        title="北京上海",
        destination="上海",
    )
    applied, rejected, state = await conversation.apply_topic_state(
        "route-retry-owner",
        turn.conversation_id,
        topic["topic_id"],
        params={"start_date": "2027-10-01", "end_date": "2027-10-10"},
        turn_index=turn.turn_index,
        source="test date range",
        explicit_fields={"start_date", "end_date"},
    )
    assert not rejected
    assert {"start_date", "end_date", "days"} <= set(applied)
    assert state["start_date"]["value"] == "2027-10-01"
    assert state["end_date"]["value"] == "2027-10-10"
    assert state["days"]["value"] == 10

    runtime = object.__new__(TurnRuntime)
    runtime.store = conversation
    runtime.principal = "route-retry-owner"
    runtime.cid = turn.conversation_id
    runtime.topic_id = topic["topic_id"]
    runtime.tix = turn.turn_index
    runtime.state_version = 0
    runtime.current = {
        "travel_state": state,
        "state_version": 0,
    }
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        days_total=10,
        start_date="2027-10-01",
        days_per_city=[4, 6],
        order=["北京", "上海"],
        travelers=3,
        room_type="双床房",
        party_confirmed=True,
    )
    await runtime._sync_route_travel_state(draft.model_dump(mode="json"))
    current = await conversation.current_context(
        "route-retry-owner", turn.conversation_id,
    )
    synced = current["travel_state"]
    assert synced["origin"]["value"] == "成都"
    assert synced["destinations"]["value"] == ["北京", "上海"]
    assert synced["order"]["value"] == ["北京", "上海"]
    assert synced["days_per_city"]["value"] == {"北京": 4, "上海": 6}
    assert synced["travelers"]["value"] == 3
    assert synced["room_type"]["value"] == "双床房"
    assert synced["party_confirmed"]["value"] is True
    assert transport_missing_input(
        "查询 2027-10-01 成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2027-10-01"},
        user_text="再查一下航班",
        state=synced,
        reference=date(2027, 9, 30),
    ) is None
    assert transport_missing_input(
        "查询 2027-10-01 至 2027-10-10 北京酒店",
        {
            "城市": "北京",
            "入住日期": "2027-10-01",
            "退房日期": "2027-10-10",
        },
        user_text="再查一下酒店",
        state=synced,
        reference=date(2027, 9, 30),
    ) is None


def test_merge_route_retry_updates_leg_totals_missing_and_rank():
    data = _route_retry_fixture()
    merged = _merge_route_retry_results(data, {
        "东京-大阪-2027-10-01": {
            "status": "ok",
            "price_cny": 700,
            "carrier": "CA100",
            "dep_time": "08:00",
            "arr_time": "10:00",
            "source": "test",
        },
    })
    route = merged["routes"][0]
    assert route["complete"] is True
    assert route["missing"] == []
    assert route["flight_cny"] == 1200
    assert route["total_cny"] == 1200
    assert route["legs"][0]["status"] == "ok"
    assert route["legs"][0]["price_cny"] == 700
    assert merged["stats"]["retried_legs"] == 1
    assert data["routes"][0]["missing"] == ["东京-大阪-2027-10-01"]


def test_route_missing_keys_without_leg_rows_are_materialized_after_retry():
    data = _route_retry_fixture()
    data["routes"][0]["legs"] = []
    merged = _merge_route_retry_results(data, {
        "东京-大阪-2027-10-01": {
            "status": "ok",
            "price_cny": 320,
            "carrier": "CA100",
            "source": "test",
        },
    })
    route = merged["routes"][0]
    assert route["complete"] is True
    assert route["missing"] == []
    assert route["total_cny"] == 320
    assert route["legs"][0]["key"] == "东京-大阪-2027-10-01"


@pytest.mark.asyncio
async def test_route_retry_refreshes_only_missing_leg_and_bypasses_cache():
    host = RouteResumeHost()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())
    data = route_artifact_data()
    legs = _retryable_route_legs(data)
    assert [leg["key"] for leg in legs] == ["北京-上海-2026-12-26"]

    results = await runner.route._refresh_missing_route_legs(
        {"user_id": "u1", "conversation_id": "c1"},
        legs,
    )
    assert results["北京-上海-2026-12-26"].status == "ok"
    assert [call for call in host.calls if call["refresh"]] == [{
        "name": "flight_hotel_mock__search_flights",
        "args": {"dest": "上海", "origin": "北京", "date": "2026-12-26"},
        "mount": "transport",
        "refresh": True,
    }]


@pytest.mark.asyncio
async def test_route_retry_surfaces_rate_limit_then_recovers_with_refresh(route_retry_harness):
    host = _RateLimitedOnceHost()
    async with route_retry_harness as h:
        app.dependency_overrides[get_agent_runner] = lambda: AgentRunner(
            ScriptedLLM([]), host, AgentConfig(),
        )
        seed_conversation(h.store)
        h.store.artifacts[0]["data"] = _route_retry_fixture()
        first = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": "card-route"},
        })
        assert first.status_code == 200, first.text
        first_events = parse_sse(first.text)
        limited_artifact = next(
            data for event, data in first_events if event == "artifact"
        )
        limited_leg = limited_artifact["data"]["routes"][0]["legs"][0]
        assert limited_leg["status"] == "rate_limited"
        assert "请求过于频繁" in limited_leg["message"]
        assert "演示交通" in limited_leg["message"]
        assert any(
            note == "演示交通请求过于频繁，已暂停查询，请稍后重试。"
            for note in limited_artifact["data"]["notes"]
        )
        assert not any(
            "天翼出行" in note for note in limited_artifact["data"]["notes"]
        )
        assert "上游当前请求过于频繁" in next(
            data["delta"] for event, data in first_events
            if event == "text_delta"
        )
        assert host.calls[-1]["refresh"] is True

        recovered = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": "card-route"},
        })
        assert recovered.status_code == 200, recovered.text
        recovered_events = parse_sse(recovered.text)
        recovered_artifact = next(
            data for event, data in recovered_events if event == "artifact"
        )
        recovered_leg = recovered_artifact["data"]["routes"][0]["legs"][0]
        assert recovered_leg["status"] == "ok"
        assert recovered_leg["price_cny"] > 0
        assert recovered_artifact["data"]["routes"][0]["complete"] is True
        assert not any(
            "请求过于频繁" in note for note in recovered_artifact["data"]["notes"]
        )
        assert len(host.calls) == 2
        assert all(call["refresh"] is True for call in host.calls)


@pytest.mark.asyncio
async def test_route_retry_endpoint_updates_route_artifact_without_model(route_retry_harness):
    async with route_retry_harness as h:
        seed_conversation(h.store)
        _install_retry_runner(h)
        h.store.artifacts[0]["data"] = _route_retry_fixture()
        resp = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": "card-route"},
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifact = next(
            data for event, data in events
            if event == "artifact" and data["id"] == "card-route"
        )
        legs = artifact["data"]["routes"][0]["legs"]
        assert legs[0]["status"] == "ok", legs[0]
        assert artifact["data"]["routes"][0]["complete"] is True
        assert artifact["data"]["routes"][0]["missing"] == []
        assert artifact["data"]["stats"]["retried_legs"] == 1
        assert not [event for event, _ in events if event == "need_input"]
        assert h.store.route_drafts == {}


@pytest.mark.asyncio
async def test_short_retry_message_maps_to_route_retry_not_transport_question(route_retry_harness):
    async with route_retry_harness as h:
        seed_conversation(h.store)
        _, llm = _install_retry_runner(h)
        h.store.artifacts[0]["data"] = _route_retry_fixture()
        resp = await h.post({
            "session_id": "s-route",
            "message": "重试查询",
        })
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        assert any(
            event == "artifact" and data["id"] == "card-route"
            for event, data in events
        )
        assert not any(event == "need_input" for event, _ in events)
        assert llm.calls == []


@pytest.mark.asyncio
async def test_resolver_maps_short_retry_phrase_before_model():
    store = _ResolverStore()
    seed_conversation(store)
    store.artifacts[0]["data"] = _route_retry_fixture()
    llm = ScriptedLLM([])
    resolution = await TurnResolver(store, llm).resolve(
        "owner-a",
        "s-route",
        message="重试查询",
        turn_index=2,
        history=[],
    )

    assert resolution.route_retry_artifact_id == "card-route"
    assert resolution.intent.kind == "continue"
    assert resolution.intent.trace["route_retry_artifact_id"] == "card-route"
    assert llm.calls == []


@pytest.mark.asyncio
async def test_route_retry_validation_and_session_ownership(route_retry_harness):
    async with route_retry_harness as h:
        seed_conversation(h.store)
        h.store.artifacts[0]["data"] = _route_retry_fixture()
        complete_only = copy.deepcopy(h.store.artifacts[0]["data"])
        complete_only["routes"][0]["legs"][0]["status"] = "ok"
        complete_only["routes"][0]["legs"][0]["price_cny"] = 700
        complete_only["routes"][0]["missing"] = []

        cases = [
            (
                {"session_id": "s-route", "route_retry": {"artifact_id": "missing"}},
                404,
                None,
            ),
            (
                {"session_id": "other", "route_retry": {"artifact_id": "card-route"}},
                404,
                None,
            ),
            (
                {"route_retry": {"artifact_id": "card-route"}},
                422,
                "validation_error",
            ),
            (
                {
                    "session_id": "s-route",
                    "route_retry": {"artifact_id": "card-route"},
                    "message": "hi",
                },
                422,
                "validation_error",
            ),
        ]
        for body, expected_status, expected_code in cases:
            response = await h.post(body)
            assert response.status_code == expected_status, body
            if expected_code:
                assert response.json()["error"]["code"] == expected_code

        h.store.artifacts.append({
            "id": "attraction-draft",
            "conversation_id": "s-route",
            "user_id": "owner-a",
            "turn_index": 2,
            "tool_call_id": "draft-call",
            "renderer": "itinerary",
            "title": "景点分配",
            "data": {"days": []},
            "provenance": {"stage": "attraction"},
        })
        response = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": "attraction-draft"},
        })
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "route_retry_invalid"

        h.store.artifacts[0]["data"] = complete_only
        response = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": "card-route"},
        })
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "route_retry_invalid"

        h.store.artifacts[0]["renderer"] = "flight-list"
        response = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": "card-route"},
        })
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "artifact_renderer_mismatch"


@pytest.mark.asyncio
async def test_final_itinerary_retry_recomposes_a_new_final_artifact(route_retry_harness):
    async with route_retry_harness as h:
        seed_conversation(h.store)
        _seed_staged_artifacts(h.store)
        _install_retry_runner(h)
        route_data = _route_retry_fixture()
        draft = next(a for a in h.store.artifacts if a["id"] == "attr-1")
        draft["data"]["days"][0]["city"] = "大阪"
        draft["data"]["days"][1]["city"] = "东京"
        draft["provenance"]["route_index"] = 0
        final_id = "final-1"
        h.store.artifacts.append({
            "id": final_id,
            "conversation_id": "s-route",
            "user_id": "owner-a",
            "turn_index": 3,
            "tool_call_id": "final-call",
            "renderer": "itinerary",
            "title": "北京→上海 · 2 天行程 · 最终版",
            "data": {
                **copy.deepcopy(draft["data"]),
                "stage": "final",
                "flights": route_data["routes"][0]["legs"],
                "hotels": [
                    {
                        "city": "广州",
                        "stayKey": "广州|2026-12-23|2026-12-24",
                        "name": "广州塔酒店",
                    },
                    {
                        "city": "上海",
                        "stayKey": "上海|2026-12-24|2026-12-25",
                        "name": "外滩酒店",
                    },
                ],
            },
            "provenance": {
                "plugin": "trip_planner",
                "tool": "final_itinerary",
                "stage": "final",
                "itinerary_artifact_id": "attr-1",
                "hotel_artifact_id": "hotels-1",
            },
        })
        h.store.artifacts[0]["data"] = route_data

        response = await h.post({
            "session_id": "s-route",
            "route_retry": {"artifact_id": final_id},
        })
        assert response.status_code == 200
        events = parse_sse(response.text)
        final_events = [
            data for event, data in events
            if event == "artifact" and data["provenance"].get("stage") == "final"
        ]
        assert len(final_events) == 1
        new_final = final_events[0]
        assert new_final["id"] != final_id
        assert new_final["provenance"]["route_artifact_id"] == "card-route"
        assert new_final["provenance"]["itinerary_artifact_id"] == "attr-1"
        assert new_final["provenance"]["hotel_artifact_id"] == "hotels-1"
        assert new_final["data"]["flights"][0]["price_cny"] is not None
        assert len(new_final["data"]["hotels"]) == 2
