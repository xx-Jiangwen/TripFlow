from __future__ import annotations

import asyncio
import copy
import json
import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.route_plan import (
    RouteDraft,
    build_candidates,
    query_plan,
)
from src.agent.semantic.boundaries import BoundaryContext, BoundaryValidator
from src.agent.semantic.reducer import SemanticState, StateReducer
from src.agent.semantic.schemas import (
    Evidence,
    SemanticTurnPlan,
    StatePatch,
)
from src.agent.subagents import DELEGATE_SPECS
from src.agent.store import MySQLConversationStore
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.trips.errors import NotFound
from tests.agent_fakes import MemoryStore, ScriptedLLM

TODAY = date(2027, 9, 30)
HEADERS = {"X-Requested-With": "XMLHttpRequest"}

MOCK_FLIGHT = "flight_hotel_mock__search_flights"
MOCK_HOTEL = "flight_hotel_mock__search_hotels"
TIANYI_FLIGHT = "tianyi_travel__check_flight"
TIANYI_HOTEL = "tianyi_travel__check_hotel"
TIANYI_TRAIN = "tianyi_travel__check_train"
GUIDE = "guide_search__search_guides"


def _entry(name: str) -> SimpleNamespace:
    plugin = name.split("__", 1)[0]

    def schema() -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": name, "parameters": {"type": "object"}},
        }

    return SimpleNamespace(
        name=name,
        plugin=plugin,
        display_name=name,
        spec=SimpleNamespace(idempotent=True),
        openai_schema=schema,
    )


class RouteResumeHost:
    """Cache-aware deterministic transport host used by the resume tests."""

    def __init__(
        self,
        *,
        real_tianyi: bool = False,
        all_flights: ToolStatus | None = None,
        flight_status: dict[tuple[str, str, str], ToolStatus] | None = None,
        flight_once: dict[tuple[str, str, str], ToolStatus] | None = None,
        hotel_status: dict[tuple[str, str, str], ToolStatus] | None = None,
        hotel_once: dict[tuple[str, str, str], ToolStatus] | None = None,
        train_status: ToolStatus | None = None,
    ):
        self.real_tianyi = real_tianyi
        self.all_flights = all_flights
        self.flight_status = dict(flight_status or {})
        self.flight_once = dict(flight_once or {})
        self.hotel_status = dict(hotel_status or {})
        self.hotel_once = dict(hotel_once or {})
        self.train_status = train_status
        self.cache: dict[tuple[str, str], ToolOutcome] = {}
        self.calls: list[dict[str, Any]] = []
        self.effective: list[dict[str, Any]] = []

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        if mount == "main":
            return []
        if mount == "research":
            return [_entry(GUIDE)]
        if mount != "transport":
            return []
        if self.real_tianyi:
            return [_entry(TIANYI_FLIGHT), _entry(TIANYI_HOTEL), _entry(TIANYI_TRAIN)]
        return [_entry(MOCK_FLIGHT), _entry(MOCK_HOTEL), _entry(TIANYI_TRAIN)]

    def entry(self, name: str):
        return _entry(name) if "__" in name else None

    @staticmethod
    def _flight_key(args: dict[str, Any]) -> tuple[str, str, str]:
        return (
            str(args.get("origin") or args.get("ori_cityname")),
            str(args.get("dest") or args.get("des_cityname")),
            str(args["date"]),
        )

    @staticmethod
    def _hotel_key(args: dict[str, Any]) -> tuple[str, str, str]:
        return (
            str(args.get("city") or args.get("cityname")),
            str(args.get("checkin") or args.get("datein")),
            str(args.get("checkout") or args.get("dateout")),
        )

    @staticmethod
    def _flight_price(origin: str, dest: str) -> int:
        return 300 + 10 * (len(origin) + len(dest))

    def _flight_outcome(self, args: dict[str, Any]) -> ToolOutcome:
        key = self._flight_key(args)
        status = self.flight_once.pop(
            key, self.flight_status.get(key, self.all_flights),
        )
        if status is not None:
            return failure(status, "机票查询失败")
        origin, dest, travel_date = key
        price = self._flight_price(origin, dest)
        if self.real_tianyi:
            itinerary = {
                "detailUrl": f"https://example.test/flight/{price}",
                "flightSegments": [{
                    "duration": 120,
                    "flightList": [{
                        "carrierCode": "CA",
                        "flightNo": "100",
                        "takeoffTime": f"{travel_date} 08:00",
                        "arriveTime": f"{travel_date} 10:00",
                        "depAirportName": origin,
                        "arrAirportName": dest,
                    }],
                }],
                "priceList": [{"cabinName": "经济舱", "totalSalePrice": price}],
            }
            return ToolOutcome(
                ToolStatus.OK,
                "航班结果已展示",
                artifact=Artifact(
                    id=f"real-flight-{dest}",
                    renderer="markdown",
                    title="天翼出行 · 查机票",
                    data={"data": {
                        "ai_flightDate": travel_date,
                        "carrierInfos": [{
                            "carrierCode": "CA",
                            "carrierShortName": "国航",
                        }],
                        "tripList": [{"flightItineraryList": [itinerary]}],
                    }},
                    provenance={
                        "plugin": "tianyi-travel",
                        "tool": "check_flight",
                    },
                ),
            )
        return ToolOutcome(
            ToolStatus.OK,
            "航班结果已展示",
            artifact=Artifact(
                id=f"mock-flight-{dest}",
                renderer="flight-list",
                title="演示航班",
                data={"flights": [{
                    "airline": "测试航空 CA100",
                    "price_cny": price,
                    "depart": "08:00",
                    "arrive": "10:00",
                    "origin": origin,
                    "dest": dest,
                    "duration_min": 120,
                }]},
                provenance={
                    "plugin": "flight-hotel-mock",
                    "tool": "search_flights",
                    "demo": True,
                },
            ),
        )

    def _hotel_outcome(self, args: dict[str, Any]) -> ToolOutcome:
        key = self._hotel_key(args)
        status = self.hotel_once.pop(key, self.hotel_status.get(key))
        if status is not None:
            return failure(status, "酒店查询失败")
        city = key[0]
        price = 200
        if self.real_tianyi:
            return ToolOutcome(
                ToolStatus.OK,
                "酒店结果已展示",
                artifact=Artifact(
                    id=f"real-hotel-{city}",
                    renderer="markdown",
                    title="天翼出行 · 查酒店",
                    data={"data": {"hotelList": [{
                        "hotelName": f"{city}酒店",
                        "memberLowestRoomPrice": price,
                    }]}},
                    provenance={
                        "plugin": "tianyi-travel",
                        "tool": "check_hotel",
                    },
                ),
            )
        return ToolOutcome(
            ToolStatus.OK,
            "酒店结果已展示",
            artifact=Artifact(
                id=f"mock-hotel-{city}",
                renderer="hotel-list",
                title="演示酒店",
                data={"hotels": [{
                    "name": f"{city}酒店",
                    "price_cny_per_night": price,
                    "rating": 4.5,
                    "area": city,
                }]},
                provenance={
                    "plugin": "flight-hotel-mock",
                    "tool": "search_hotels",
                    "demo": True,
                },
            ),
        )

    def _train_outcome(self, args: dict[str, Any]) -> ToolOutcome:
        if self.train_status is not None:
            return failure(self.train_status, "火车查询失败")
        return ToolOutcome(
            ToolStatus.OK,
            "火车结果已展示",
            artifact=Artifact(
                id="train-result",
                renderer="markdown",
                title="天翼出行 · 查火车",
                data={"trainList": [{
                    "trainCode": "G123",
                    "depStationName": args["ori_cityname"],
                    "arrStationName": args["des_cityname"],
                    "depTime": f"{args['date']} 08:00",
                    "arrTime": f"{args['date']} 10:00",
                    "durationMin": 120,
                    "detailUrl": "https://example.test/train/G123",
                    "seatList": [
                        {"seatName": "一等座", "price": 932},
                        {"seatName": "二等座", "price": 553},
                    ],
                }]},
                provenance={
                    "plugin": "tianyi-travel",
                    "tool": "check_train",
                },
            ),
        )

    async def call(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        refresh: bool = False,
        **kwargs: Any,
    ):
        record = {
            "name": name,
            "args": copy.deepcopy(args),
            "mount": mount,
            "refresh": bool(refresh),
        }
        self.calls.append(record)
        cache_key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if not refresh and cache_key in self.cache:
            cached = copy.deepcopy(self.cache[cache_key])
            if cached.artifact is not None:
                cached.artifact.provenance = {
                    **cached.artifact.provenance,
                    "cached": True,
                }
            return cached
        self.effective.append(copy.deepcopy(record))
        if name in {MOCK_FLIGHT, TIANYI_FLIGHT}:
            outcome = self._flight_outcome(args)
        elif name in {MOCK_HOTEL, TIANYI_HOTEL}:
            outcome = self._hotel_outcome(args)
        elif name == TIANYI_TRAIN:
            outcome = self._train_outcome(args)
        elif name == GUIDE:
            city = str(args["city"])
            outcome = ToolOutcome(
                ToolStatus.OK,
                "攻略结果",
                artifact=Artifact(
                    id=f"guide-{city}",
                    renderer="markdown",
                    title=f"{city}攻略",
                    data={
                        "snapshot_date": "2027-09-01",
                        "guides": [{
                            "title": f"{city}路线笔记",
                            "author": "测试作者",
                            "url": f"https://example.test/{city}",
                            "likes": 12,
                            "snippet": "笔记摘要",
                        }],
                    },
                    provenance={
                        "plugin": "guide-search",
                        "tool": "search_guides",
                    },
                ),
            )
        else:
            raise AssertionError(name)
        self.cache[cache_key] = copy.deepcopy(outcome)
        return outcome


def _one_city_draft(**updates: Any) -> RouteDraft:
    values = {
        "origin": "成都",
        "destinations": ["北京"],
        "days_total": 2,
        "start_date": "2027-10-01",
        "preferences": "经典景点",
        "days_per_city": [2],
        "party_confirmed": True,
    }
    values.update(updates)
    return RouteDraft.model_validate(values)


def _resume_runner(monkeypatch) -> AgentRunner:
    return AgentRunner(ScriptedLLM([]), RouteResumeHost(), AgentConfig())






















async def _invoke_planner(
    host: RouteResumeHost,
    draft: RouteDraft,
    *,
    refresh_keys: list[list[str]] | None = None,
    user_text: str = "比较路线",
    split_llm=None,
):
    runner = AgentRunner(
        ScriptedLLM([]),
        host,
        AgentConfig(),
        subagent_llms=(
            {"route_planner": split_llm}
            if split_llm is not None
            else None
        ),
    )
    saved: list[dict[str, Any] | None] = []

    async def save(value: dict[str, Any] | None) -> None:
        saved.append(copy.deepcopy(value))

    context = {
        "user_id": "route-user",
        "conversation_id": "route-conversation",
        "today": TODAY,
        "user_text": user_text,
        "route_draft": draft.model_dump(mode="json"),
        "route_refresh_keys": refresh_keys or [],
        "save_route_draft": save,
    }
    outcome, nested = await runner.route._run_route_planner(
        DELEGATE_SPECS["route_planner"],
        {
            "request": user_text,
            "constraints": draft.model_dump(mode="json"),
        },
        context,
        "route-parent",
    )
    return outcome, nested, saved


async def _answer(
    host: RouteResumeHost,
    draft: RouteDraft,
    text: str,
    *,
    action: dict[str, Any],
):
    plan = SemanticTurnPlan(
        intent="update_state",
        patches=[StatePatch(
            target="route_draft",
            field="leg_action",
            value=action,
            evidence=Evidence(quote=text),
        )],
        confidence=0.99,
    )
    snapshot = SemanticState(route_draft=draft)
    boundary = BoundaryValidator().validate(
        plan,
        BoundaryContext(
            message=text,
            today=TODAY,
            route_draft=draft,
            pending_question={"field": f"route_{draft.pending}"},
            owner_user_id="route-user",
            topic_user_id="route-user",
        ),
    )
    assert boundary.ok, boundary.rejected
    reduced = StateReducer().reduce(
        snapshot, plan, boundary, today=TODAY, route_phase=True,
    )
    assert reduced.changed
    merged = reduced.state.route_draft
    assert merged is not None
    outcome, nested, saved = await _invoke_planner(
        host,
        merged,
        refresh_keys=reduced.route_refresh_keys,
        user_text=text,
    )
    assert saved and saved[-1] is not None
    return outcome, nested, RouteDraft.model_validate(saved[-1])


def _route_leg(card: dict[str, Any], key: str) -> dict[str, Any]:
    return next(
        leg
        for route in card["routes"]
        for leg in route["legs"]
        if leg["key"] == key
    )






@pytest.mark.asyncio
async def test_route_draft_memory_store_is_owner_scoped():
    store = MemoryStore()
    turn = await store.begin_turn("owner-a", None, "比较路线")
    draft = {"origin": "成都", "pending": "start_date"}
    await store.set_route_draft("owner-a", turn.conversation_id, draft)
    assert await store.get_route_draft("owner-a", turn.conversation_id) == draft
    with pytest.raises(NotFound):
        await store.get_route_draft("owner-b", turn.conversation_id)
    with pytest.raises(NotFound):
        await store.clear_route_draft("owner-b", turn.conversation_id)
    await store.clear_route_draft("owner-a", turn.conversation_id)
    assert await store.get_route_draft("owner-a", turn.conversation_id) is None


@pytest.mark.asyncio
async def test_mysql_route_draft_round_trip_and_ownership(trip_pool):
    store = MySQLConversationStore(trip_pool)
    turn = await store.begin_turn("route-owner", None, "比较路线")
    draft = {
        "origin": "成都",
        "destinations": ["北京", "上海"],
        "pending": "start_date",
    }
    await store.set_route_draft(
        "route-owner", turn.conversation_id, draft,
        turn_index=turn.turn_index,
    )
    assert await store.get_route_draft("route-owner", turn.conversation_id) == draft
    with pytest.raises(NotFound):
        await store.get_route_draft("route-other", turn.conversation_id)
    with pytest.raises(NotFound):
        await store.clear_route_draft("route-other", turn.conversation_id)
    await store.clear_route_draft(
        "route-owner", turn.conversation_id,
        turn_index=turn.turn_index,
    )
    assert await store.get_route_draft("route-owner", turn.conversation_id) is None
    await store.clear_route_draft(
        "route-owner", turn.conversation_id,
        turn_index=turn.turn_index,
    )














@pytest.mark.asyncio
async def test_missing_leg_switch_to_train_recalculates_and_marks_source():
    host = RouteResumeHost(flight_status={
        ("成都", "北京", "2027-10-01"): ToolStatus.EMPTY,
    })
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.artifact is not None
    assert initial.extra["need_input"]["field"] == "route_leg"
    options = initial.extra["need_input"]["options"]
    assert options[0] == "改用火车｜¥553 · 2 小时"
    draft = RouteDraft.model_validate(saved[-1])
    assert draft.pending_leg == "成都-北京-2027-10-01"
    assert [call["args"]["ori_cityname"] for call in host.effective if call["name"] == TIANYI_TRAIN] == ["成都"]

    resumed, _, final_draft = await _answer(
        host, draft, options[0], action={"action": "train"},
    )
    assert resumed.artifact is not None
    assert resumed.extra.get("need_input") is None
    leg = _route_leg(resumed.artifact.data, "成都-北京-2027-10-01")
    assert leg["mode"] == "train"
    assert leg["status"] == "ok"
    assert leg["price_cny"] == 553
    assert leg["carrier"] == "G123"
    assert leg["source"] == "tianyi-travel"
    route = resumed.artifact.data["routes"][0]
    assert route["complete"] is True
    assert route["total_cny"] == sum(
        item["price_cny"] for item in route["legs"]
    )
    assert "stays" not in route
    assert "hotel_cny" not in route
    assert final_draft.leg_overrides["成都-北京-2027-10-01"] == {"mode": "train"}


@pytest.mark.asyncio
async def test_user_price_is_resolved_without_entering_transport_args_or_cache():
    key = "成都-北京-2027-10-01"
    host = RouteResumeHost(flight_status={
        ("成都", "北京", "2027-10-01"): ToolStatus.EMPTY,
    })
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.extra["need_input"]["field"] == "route_leg"
    before = len(host.effective)

    resumed, _, final_draft = await _answer(
        host, RouteDraft.model_validate(saved[-1]), "800",
        action={"action": "user_price", "price_cny": 800},
    )
    leg = _route_leg(resumed.artifact.data, key)
    assert leg["mode"] == "user"
    assert leg["status"] == "ok"
    assert leg["price_cny"] == 800
    assert leg["source"] == "user"
    assert leg["message"] == "用户提供，非实时"
    assert final_draft.leg_overrides[key] == {"mode": "user", "price_cny": 800}
    assert len(host.effective) == before
    assert all("800" not in json.dumps(call["args"]) for call in host.calls)


@pytest.mark.asyncio
async def test_skip_leg_drops_every_route_containing_it():
    host = RouteResumeHost(flight_status={
        ("成都", "北京", "2027-10-01"): ToolStatus.EMPTY,
    })
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    resumed, _, _ = await _answer(
        host,
        RouteDraft.model_validate(saved[-1]),
        "放弃含这一段的路线｜共有 1 条",
        action={"action": "skip"},
    )
    assert resumed.artifact is not None
    assert resumed.artifact.data["routes"] == []
    assert resumed.artifact.data["stats"]["dropped_routes"] == 1
    assert resumed.extra.get("need_input") is None


@pytest.mark.asyncio
async def test_retry_refreshes_only_the_missing_leg(monkeypatch):
    key = ("成都", "北京", "2027-10-01")
    host = RouteResumeHost(flight_once={key: ToolStatus.TIMEOUT})
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.extra["need_input"]["field"] == "route_leg"
    assert initial.extra["need_input"]["options"][0] == "稍后重试｜只重查这一段"
    assert "查询超时" in initial.extra["need_input"]["question"]
    assert "查询失败（查询超时）" not in initial.extra["need_input"]["question"]
    before_effective = len(host.effective)
    before_calls = len(host.calls)

    resumed, _, _ = await _answer(
        host,
        RouteDraft.model_validate(saved[-1]),
        "稍后重试｜只重查这一段",
        action={"action": "retry"},
    )
    second_calls = host.calls[before_calls:]
    assert [call for call in second_calls if call["refresh"]] == [{
        "name": MOCK_FLIGHT,
        "args": {"dest": "北京", "origin": "成都", "date": "2027-10-01"},
        "mount": "transport",
        "refresh": True,
    }]
    new_effective = host.effective[before_effective:]
    assert len(new_effective) == 1
    assert new_effective[0]["args"] == {
        "dest": "北京", "origin": "成都", "date": "2027-10-01",
    }
    assert resumed.artifact is not None
    assert resumed.artifact.data["routes"][0]["complete"] is True
    assert resumed.extra.get("need_input") is None


@pytest.mark.asyncio
async def test_same_draft_asks_at_most_three_individual_missing_legs():
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-10-01",
            "preferences": "经典景点",
        "days_per_city": [3, 3, 4],
        "party_confirmed": True,
    })
    missing = query_plan(build_candidates(draft)).flights[:3]
    host = RouteResumeHost(flight_status={
        key: ToolStatus.TIMEOUT for key in missing
    })
    outcome, _, saved = await _invoke_planner(host, draft)
    drafts = [RouteDraft.model_validate(saved[-1])]
    asked: list[str] = []
    for _ in range(3):
        assert outcome.artifact is not None
        assert outcome.extra["need_input"]["field"] == "route_leg"
        current = drafts[-1]
        assert current.pending_leg is not None
        asked.append(current.pending_leg)
        outcome, _, next_draft = await _answer(
            host, current, "稍后重试", action={"action": "retry"},
        )
        drafts.append(next_draft)

    assert len(set(asked)) == 3
    assert drafts[-1].asked_legs == asked
    assert outcome.artifact is not None
    assert outcome.extra.get("need_input") is None
    assert any(
        not route["complete"] for route in outcome.artifact.data["routes"]
    )


@pytest.mark.asyncio
async def test_more_than_three_missing_legs_ask_once_and_look_now_stops_questions():
    host = RouteResumeHost(all_flights=ToolStatus.EMPTY)
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-10-01",
            "preferences": "经典景点",
        "days_per_city": [3, 3, 4],
        "party_confirmed": True,
    })
    group, _, saved = await _invoke_planner(host, draft)
    assert group.artifact is not None
    need = group.extra["need_input"]
    assert need["field"] == "route_leg"
    assert need["question"].startswith("有 18 个航段暂未取得可用交通结果")
    assert need["options"] == [
        "全部改用火车｜逐段查火车",
        "稍后重试｜只重查缺失的航段",
        "先看已有结果｜不再询问",
    ]
    current = RouteDraft.model_validate(saved[-1])
    assert current.many_legs_asked is True
    assert len(current.pending_legs) == 18

    resumed, _, final_draft = await _answer(
        host, current, "先看已有结果｜不再询问",
        action={"action": "show_existing"},
    )
    assert resumed.artifact is not None
    assert resumed.extra.get("need_input") is None
    assert final_draft.pending is None
    assert final_draft.many_legs_asked is True
    assert final_draft.suppress_missing_questions is True


@pytest.mark.asyncio
async def test_route_compare_skips_hotels_and_does_not_ask_about_missing_hotels():
    hotel_key = ("北京", "2027-10-01", "2027-10-02")
    host = RouteResumeHost(hotel_once={hotel_key: ToolStatus.EMPTY})
    outcome, _, _ = await _invoke_planner(host, _one_city_draft())
    assert outcome.artifact is not None
    assert outcome.extra.get("need_input") is None
    route = outcome.artifact.data["routes"][0]
    assert route["complete"] is True
    assert "stays" not in route
    assert "hotel_cny" not in route
    assert not any(call["name"] == MOCK_HOTEL for call in host.calls)
    transport_calls = [
        call for call in host.effective if call["mount"] == "transport"
    ]
    assert transport_calls
    assert all(call["name"] == MOCK_FLIGHT for call in transport_calls)


@pytest.mark.asyncio
async def test_auth_failure_shows_card_without_options_or_train_queries():
    host = RouteResumeHost(real_tianyi=True, all_flights=ToolStatus.NEEDS_AUTH)
    outcome, _, saved = await _invoke_planner(host, _one_city_draft())
    assert outcome.artifact is not None
    assert outcome.extra.get("need_input") is None
    assert "更新天翼出行的 Key" in outcome.content
    assert "更新天翼出行的 Key" in outcome.summary
    assert "请求过于频繁" not in outcome.content
    assert any("更新天翼出行的 Key" in note for note in outcome.artifact.data["notes"])
    assert saved[-1]["pending"] is None
    assert all(
        leg["status"] == "auth"
        for route in outcome.artifact.data["routes"]
        for leg in route["legs"]
    )
    assert not any(call["name"] == TIANYI_TRAIN for call in host.calls)



@pytest.mark.asyncio
async def test_unconfirmed_party_uses_one_person_estimate_without_blocking_route_query():
    host = RouteResumeHost()
    draft = _one_city_draft(party_confirmed=False)

    outcome, _, saved = await _invoke_planner(host, draft)

    assert outcome.artifact is not None
    assert outcome.extra.get("need_input") is None
    request = outcome.artifact.data["request"]
    assert request["travelers"] == 1
    assert request["rooms"] == 1
    assert request["room_type"] == "大床房"
    assert request["party_confirmed"] is False
    assert host.calls
    assert host.effective
    final_draft = RouteDraft.model_validate(saved[-1])
    assert final_draft.travelers == 1
    assert final_draft.room_type == "大床房"
    assert final_draft.party_confirmed is False
    assert final_draft.pending is None




@pytest.mark.asyncio
async def test_route_planner_streams_artifacts_with_one_id_and_pending_placeholders():
    host = RouteResumeHost()
    draft = _one_city_draft()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())
    queue: asyncio.Queue = asyncio.Queue()

    async def save(_value):
        return None

    context = {
        "user_id": "route-user",
        "conversation_id": "route-conversation",
        "today": TODAY,
        "user_text": "比较路线",
        "route_draft": draft.model_dump(mode="json"),
        "save_route_draft": save,
        "_route_live_queue": queue,
    }
    outcome, nested = await runner.route._run_route_planner(
        DELEGATE_SPECS["route_planner"],
        {"request": "比较路线", "constraints": draft.model_dump(mode="json")},
        context,
        "route-parent",
    )

    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    live_artifacts = [
        data for kind, event, data in items
        if kind == "live" and event == "artifact"
    ]
    assert len(live_artifacts) >= 2
    assert len({item["id"] for item in live_artifacts}) == 1
    assert live_artifacts[-1]["id"] == outcome.artifact.id
    first = live_artifacts[0]["data"]
    assert first["routes"]
    assert all(route["complete"] is False for route in first["routes"])
    assert any(
        leg["status"] == "pending"
        for route in first["routes"]
        for leg in route["legs"]
    )
    assert all("stays" not in route and "hotel_cny" not in route for route in first["routes"])
    assert not any(call["name"] == MOCK_HOTEL for call in host.calls)
    final = live_artifacts[-1]["data"]
    assert all(route["complete"] for route in final["routes"])
    assert final["routes"][0]["total_cny"] is not None
    assert outcome.extra.get("artifact_already_emitted") is True
    assert nested == []
    assert any(
        kind == "live" and event == "progress"
        for kind, event, _ in items
    )

    plain_outcome, plain_nested, _ = await _invoke_planner(host, draft)
    plain_artifacts = [
        data for event, data in plain_nested if event == "artifact"
    ]
    assert len(plain_artifacts) == 1
    assert plain_artifacts[0]["id"] == plain_outcome.artifact.id
    assert all(route["complete"] for route in plain_artifacts[0]["data"]["routes"])


@pytest.mark.asyncio
async def test_mysql_incremental_artifact_events_upsert_the_same_row(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "route-artifact-owner"
    turn = await store.begin_turn(user, None, "比较路线")
    artifact = Artifact(
        id=f"a_{uuid.uuid4().hex[:12]}",
        renderer="route-compare",
        title="多城市路线参考价",
        data={"routes": [], "stats": {"flight_queries": 0}},
        provenance={"plugin": "route_planner"},
    )

    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "call-1", artifact,
    )
    artifact.data = {"routes": [{"index": 0}], "stats": {"flight_queries": 18}}
    artifact.title = "多城市路线参考价（完成）"
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "call-1", artifact,
    )

    stored = await store.get_artifact(user, artifact.id)
    assert stored["title"] == "多城市路线参考价（完成）"
    assert stored["data"] == {
        "routes": [{"index": 0}],
        "stats": {"flight_queries": 18},
    }
