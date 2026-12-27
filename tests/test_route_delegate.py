from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from src.agent.route import planner as route_planner
from src.agent.route import queries as route_queries
from src.agent.route.workflow import RouteWorkflow
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.route_plan import RouteDraft
from src.agent.route_tools import (
    classify,
    flight_args,
    hotel_args,
    resolve_capabilities,
    resolve_hotel_tool,
    tianyi_train_rows,
    train_args,
)
from src.agent.subagents import DELEGATE_SPECS
from src.agent.transcript import TurnRecorder
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from tests.agent_fakes import ScriptedLLM

MOCK_FLIGHT = "flight_hotel_mock__search_flights"
MOCK_HOTEL = "flight_hotel_mock__search_hotels"
TIANYI_FLIGHT = "tianyi_travel__check_flight"
TIANYI_HOTEL = "tianyi_travel__check_hotel"
PLAN_TIANYI_FLIGHT = "tianyi-travel__check_flight"
PLAN_MOCK_FLIGHT = "flight-hotel-mock__search_flights"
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


def _flight_price(origin: str, dest: str) -> int:
    return 300 + 10 * (len(origin) + len(dest))


def _hotel_price(city: str) -> int:
    return {"北京": 500, "上海": 400, "广州": 300}.get(city, 350)


class RouteHost:
    def __init__(
        self,
        *,
        flights: bool = True,
        hotels: bool = True,
        delay: float = 0,
        first_plugin_failure: str | None = None,
    ):
        self.flights = flights
        self.hotels = hotels
        self.delay = delay
        self.first_plugin_failure = first_plugin_failure
        self._first_failure_sent = False
        self.calls: list[tuple[str, dict[str, Any], str]] = []
        self.call_times: list[float] = []
        self.active = 0
        self.peak = 0
        self.plugin_active: dict[str, int] = {}
        self.plugin_peak: dict[str, int] = {}
        self.overrides: dict[tuple[Any, ...], ToolStatus] = {}
        self.empty_guides: set[str] = set()
        self.rate_limit_first: dict[str, int] = {}
        self.rate_limit_always: set[str] = set()
        self.rate_limit_retry_after_s = 0.0
        self.rate_limited_args: list[tuple[str, dict[str, Any]]] = []

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        if mount == "main":
            return []
        if mount == "research":
            return [_entry(GUIDE)]
        names = []
        if self.flights:
            names.append(MOCK_FLIGHT)
        if self.hotels:
            names.append(MOCK_HOTEL)
        return [_entry(name) for name in names]

    def entry(self, name: str):
        return _entry(name) if "__" in name else None

    async def call(self, name: str, args: dict[str, Any], *, mount: str, **kwargs):
        self.calls.append((name, dict(args), mount))
        self.call_times.append(time.monotonic())
        plugin = name.split("__", 1)[0]
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.plugin_active[plugin] = self.plugin_active.get(plugin, 0) + 1
        self.plugin_peak[plugin] = max(
            self.plugin_peak.get(plugin, 0),
            self.plugin_active[plugin],
        )
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
            self.plugin_active[plugin] -= 1
        if name in self.rate_limit_always or self.rate_limit_first.get(name, 0) > 0:
            if self.rate_limit_first.get(name, 0) > 0:
                self.rate_limit_first[name] -= 1
            self.rate_limited_args.append((name, dict(args)))
            outcome = failure(
                ToolStatus.ERROR,
                "请求过于频繁，请稍后重试",
                code="rate_limited",
            )
            outcome.extra["retry_after_s"] = self.rate_limit_retry_after_s
            return outcome
        if (
            self.first_plugin_failure
            and not self._first_failure_sent
            and name in {MOCK_FLIGHT, MOCK_HOTEL}
        ):
            self._first_failure_sent = True
            if self.first_plugin_failure == "auth":
                return failure(ToolStatus.NEEDS_AUTH, "测试插件需要连接授权")
            return ToolOutcome(
                ToolStatus.ERROR,
                "[ERROR] 今日额度已用完",
                error_code="quota_exceeded",
                extra={"summary": "今日额度已用完"},
            )
        if name == MOCK_FLIGHT:
            key = ("flight", args.get("origin"), args.get("dest"), args.get("date"))
            if key in self.overrides:
                return failure(self.overrides[key], "测试机票失败")
            price = _flight_price(args["origin"], args["dest"])
            return ToolOutcome(
                ToolStatus.OK,
                "航班结果已展示",
                artifact=Artifact(
                    id=f"flight-{args['dest']}",
                    renderer="flight-list",
                    title="演示航班",
                    data={"flights": [{
                        "airline": "测试航空 CA100",
                        "price_cny": price,
                        "depart": "08:00",
                        "arrive": "10:00",
                        "origin": args["origin"],
                        "dest": args["dest"],
                        "duration_min": 120,
                    }]},
                    provenance={
                        "plugin": "flight-hotel-mock",
                        "tool": "search_flights",
                        "demo": True,
                    },
                ),
            )
        if name == MOCK_HOTEL:
            key = ("hotel", args.get("city"), args.get("checkin"), args.get("checkout"))
            if key in self.overrides:
                return failure(self.overrides[key], "测试酒店失败")
            price = _hotel_price(args["city"])
            return ToolOutcome(
                ToolStatus.OK,
                "酒店结果已展示",
                artifact=Artifact(
                    id=f"hotel-{args['city']}",
                    renderer="hotel-list",
                    title="演示酒店",
                    data={"hotels": [{
                        "name": f"{args['city']}测试酒店",
                        "price_cny_per_night": price,
                        "rating": 4.5,
                        "area": args["city"],
                    }]},
                    provenance={
                        "plugin": "flight-hotel-mock",
                        "tool": "search_hotels",
                        "demo": True,
                    },
                ),
            )
        city = args["city"]
        if city in self.empty_guides:
            return failure(ToolStatus.EMPTY, "暂无采集攻略")
        return ToolOutcome(
            ToolStatus.OK,
            "攻略结果",
            artifact=Artifact(
                id=f"guide-{city}",
                renderer="markdown",
                title=f"{city}攻略",
                data={
                    "markdown": f"{city}攻略",
                    "snapshot_date": "2026-10-01",
                    "guides": [{
                        "title": f"{city}路线笔记",
                        "author": "测试作者",
                        "url": f"https://example.com/{city}",
                        "likes": 12,
                        "tags": [f"{city}地标", "城市漫步"],
                        "snippet": "笔记摘要",
                    }],
                },
                provenance={"plugin": "guide-search", "tool": "search_guides"},
            ),
        )


class TianyiPriceHost(RouteHost):
    async def tools_for_async(self, mount: str, user_id: str | None = None):
        if mount == "transport":
            return [_entry(TIANYI_FLIGHT), _entry(TIANYI_HOTEL)]
        return []

    async def call(self, name: str, args: dict[str, Any], *, mount: str, **kwargs):
        self.calls.append((name, dict(args), mount))
        if name == TIANYI_FLIGHT:
            itineraries = []
            for price in (520, 410, 450):
                itineraries.append({
                    "detailUrl": f"https://example.com/flight/{price}",
                    "flightSegments": [{
                        "duration": 130,
                        "flightList": [{
                            "carrierCode": "CA",
                            "flightNo": "100",
                            "takeoffTime": "2027-10-01 08:00",
                            "arriveTime": "2027-10-01 10:10",
                            "depAirportName": "虹桥",
                            "depTerminal": "T2",
                            "arrAirportName": "首都",
                            "arrTerminal": "T3",
                        }],
                    }],
                    "priceList": [{"cabinName": "经济舱", "totalSalePrice": price}],
                })
            return ToolOutcome(
                ToolStatus.OK,
                "航班",
                artifact=Artifact(
                    id="real-flight",
                    renderer="markdown",
                    title="天翼出行 · 查机票",
                    provenance={"plugin": "tianyi-travel", "tool": "check_flight"},
                    data={"data": {
                        "ai_flightDate": args["date"],
                        "carrierInfos": [{"carrierCode": "CA", "carrierShortName": "国航"}],
                        "tripList": [{"flightItineraryList": itineraries}],
                    }},
                ),
            )
        if name == TIANYI_HOTEL:
            return ToolOutcome(
                ToolStatus.OK,
                "酒店",
                artifact=Artifact(
                    id="real-hotel",
                    renderer="markdown",
                    title="天翼出行 · 查酒店",
                    provenance={"plugin": "tianyi-travel", "tool": "check_hotel"},
                    data={"data": {"hotelList": [
                        {
                            "hotelName": f"酒店{index}",
                            "memberLowestRoomPrice": price,
                            "coverImage": f"https://example.test/hotel-{index}.jpg",
                            "summary": f"近地铁 {index}",
                            "tagList": ["含早餐", "近地铁"],
                        }
                        for index, price in enumerate((100, 200, 300, 400, 500, 600, 700))
                    ]}},
                ),
            )
        raise AssertionError(name)


def _constraints(**overrides) -> dict[str, Any]:
    result = {
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-10-01",
        "preferences": "经典景点",
        "days_per_city": [3, 3, 4],
        "party_confirmed": True,
    }
    result.update(overrides)
    return result


async def _plan(
    host: RouteHost,
    constraints: dict[str, Any] | None = None,
    *,
    split_llm=None,
    **kwargs,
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
    spec = DELEGATE_SPECS["route_planner"]
    context = {"user_id": "u1", "conversation_id": "c1", "today": date(2027, 9, 30)}
    return await runner.route._run_route_planner(
        spec,
        {"request": "比较路线", "constraints": constraints or _constraints()},
        context,
        "route-parent",
        **kwargs,
    )


async def _capture_saved(saved: list[dict[str, Any]], payload: dict[str, Any]) -> None:
    saved.append(payload)


@pytest.mark.asyncio
async def test_direct_hotel_delegate_pauses_for_unconfirmed_party_before_query():
    host = RouteHost()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())
    saved: list[dict[str, Any]] = []
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        start_date="2028-01-15",
        days_total=2,
        days_per_city=[2],
        party_confirmed=False,
    )
    constraints = {
        "itinerary_artifact_id": "attraction-1",
        "stays": [{
            "city": "北京",
            "checkin": "2028-01-15",
            "checkout": "2028-01-16",
            "nights": 1,
        }],
        "anchors": {"北京": "故宫"},
        "route_artifact_id": "route-1",
    }
    outcome, emitted = await runner.route._run_hotel_planner(
        DELEGATE_SPECS["hotel_planner"],
        {"request": "推荐酒店", "constraints": constraints},
        {
            "user_id": "u1",
            "conversation_id": "c1",
            "today": date(2027, 9, 30),
            "route_draft": draft.model_dump(mode="json"),
            "save_route_draft": lambda payload: _capture_saved(saved, payload),
        },
        "hotel-parent",
    )

    assert outcome.status is ToolStatus.DENIED
    assert outcome.error_code == "need_input"
    assert outcome.extra["need_input"]["field"] == "route_party"
    assert outcome.extra["need_input"]["travelers"] == 1
    assert outcome.extra["need_input"]["room_type"] == "大床房"
    assert host.calls == []
    assert emitted == []
    pending = RouteDraft.model_validate(saved[-1])
    assert pending.pending == "party"
    assert pending.pending_attraction_artifact_id == "attraction-1"
    assert pending.pending_hotel_constraints == constraints


@pytest.mark.asyncio
async def test_route_delegate_builds_one_complete_card_and_hides_raw_query_artifacts():
    host = RouteHost(delay=0.003)

    outcome, nested = await _plan(host)

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "route-compare"
    assert outcome.extra["artifact_already_emitted"] is True
    card = outcome.artifact.data
    assert len(card["routes"]) == 6
    assert card["request"]["days_per_city"] == {"北京": 3, "上海": 3, "广州": 4}
    assert card["request"]["preferences"] == "经典景点"
    assert card["request"]["nights"] == 9
    assert card["stats"]["flight_queries"] == 18
    assert "hotel_queries" not in card["stats"]
    assert card["stats"]["failed"] == 0
    assert outcome.artifact.provenance == {
        "plugin": "route_planner",
        "tool": "compare_routes",
        "demo": True,
        "fallback": False,
        "sources": ["flight-hotel-mock"],
    }
    artifacts = [data for event, data in nested if event == "artifact"]
    assert len(artifacts) == 1 and artifacts[0]["renderer"] == "route-compare"
    progress = [data for event, data in nested if event == "progress"]
    assert progress[-1]["steps"][-1]["status"] == "done"
    assert [item["name"] for item in progress[-1]["steps"]] == [
        "确认行程", "查询机票", "汇总排序",
    ]
    assert progress[-1]["steps"][1]["desc"].startswith("已查 18/18")

    flight_calls = [call for call in host.calls if call[0] == MOCK_FLIGHT]
    hotel_calls = [call for call in host.calls if call[0] == MOCK_HOTEL]
    guide_calls = [call for call in host.calls if call[0] == GUIDE]
    assert len(flight_calls) == 18
    assert len(hotel_calls) == 0
    assert len(guide_calls) == 0
    assert len({tuple(sorted(args.items())) for _, args, _ in flight_calls}) == 18
    assert host.peak <= 4
    assert host.plugin_peak.get("flight_hotel_mock", 0) <= 2

    routes = card["routes"]
    assert [route["rank"] for route in routes] == list(range(1, 7))
    assert routes[0]["total_cny"] == min(route["total_cny"] for route in routes)
    for route in routes:
        flight = sum(leg["price_cny"] for leg in route["legs"])
        assert route["total_cny"] == flight
        assert route["flight_cny"] == flight
        assert "hotel_cny" not in route
        assert "stays" not in route
        assert route["complete"] is True
    assert "guides" not in card
    assert "攻略" not in outcome.content
    assert len(outcome.content) <= 1800
    assert outcome.content.endswith("卡片已展示明细，不要逐条复述；价格以卡片为准。")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("return_to_origin", "expected_end", "expected_nights"),
    [
        (True, "2028-01-23", 8),
        (False, "2028-01-24", 9),
    ],
)
async def test_card_end_date_always_matches_total_days_not_a_stale_draft_end(
    return_to_origin, expected_end, expected_nights,
):
    constraints = {
        "origin": "成都",
        "destinations": ["北京", "上海"],
        "days_total": 9,
        "start_date": "2028-01-15",
        "end_date": "2028-01-24",
        "preferences": "经典景点",
        "days_per_city": [4, 5],
        "return_to_origin": return_to_origin,
        "party_confirmed": True,
    }

    outcome, _ = await _plan(RouteHost(), constraints)

    assert outcome.artifact is not None
    request = outcome.artifact.data["request"]
    assert request["end_date"] == expected_end
    assert request["nights"] == expected_nights
    if return_to_origin:
        routes = outcome.artifact.data["routes"]
        assert all(route["legs"][-1]["date"] == expected_end for route in routes)


@pytest.mark.asyncio
async def test_tianyi_route_compare_uses_cheapest_economy_fare_and_skips_hotels():
    host = TianyiPriceHost()
    constraints = {
        "origin": "上海",
        "destinations": ["北京"],
        "days_total": 2,
        "start_date": "2027-10-01",
        "preferences": "经典景点",
        "days_per_city": [2],
        "travelers": 2,
        "party_confirmed": True,
    }

    outcome, _ = await _plan(host, constraints)

    assert outcome.artifact is not None
    route = outcome.artifact.data["routes"][0]
    assert all(leg["price_cny"] == 410 for leg in route["legs"])
    assert all(leg["duration_min"] == 130 for leg in route["legs"])
    assert "stays" not in route
    assert "hotel_cny" not in route
    assert route["flight_cny"] == 410 * 2 * 2
    assert route["total_cny"] == 410 * 2 * 2
    assert {name for name, _, _ in host.calls} == {TIANYI_FLIGHT}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_status", "expected"),
    [
        (ToolStatus.EMPTY, "empty"),
        (ToolStatus.ERROR, "error"),
        (ToolStatus.TIMEOUT, "timeout"),
        (ToolStatus.NEEDS_AUTH, "auth"),
    ],
)
async def test_missing_flight_statuses_are_distinct_and_never_priced_as_zero(
    tool_status, expected,
):
    host = RouteHost()
    key = ("flight", "成都", "北京", "2027-10-01")
    host.overrides[key] = tool_status

    outcome, _ = await _plan(host)

    assert outcome.artifact is not None
    affected = [
        route for route in outcome.artifact.data["routes"]
        if "成都-北京-2027-10-01" in route["missing"]
    ]
    assert len(affected) == 2
    for route in affected:
        leg = next(item for item in route["legs"] if item["key"] == "成都-北京-2027-10-01")
        assert leg["status"] == expected
        assert leg["mode"] == "missing"
        assert leg["price_cny"] is None
        assert route["complete"] is False
        assert route["total_cny"] is None
        known = 0
        for item in route["legs"]:
            if item["status"] == "ok":
                known += item["price_cny"]
        assert route["partial_cny"] == known
        assert "stays" not in route
    if expected == "auth":
        assert all(not route["complete"] for route in outcome.artifact.data["routes"])
        assert all(
            leg["status"] in {"ok", "auth"}
            for route in outcome.artifact.data["routes"]
            for leg in route["legs"]
        )
    else:
        assert all(
            route["complete"]
            for route in outcome.artifact.data["routes"]
            if route not in affected
        )
    assert outcome.artifact.data["routes"][-1]["complete"] is False
    if expected == "empty":
        assert any(leg["message"] == "未查到航班" for route in affected for leg in route["legs"])
    elif expected == "auth":
        assert all(leg["message"] for route in affected for leg in route["legs"])
    else:
        assert any(leg["message"] in {"查询失败", "查询超时"}
                   for route in affected for leg in route["legs"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_status", "expected"),
    [
        (ToolStatus.TIMEOUT, "查询超时"),
        (ToolStatus.ERROR, "查询失败"),
    ],
)
async def test_single_missing_leg_question_uses_clear_non_duplicated_reason(
    tool_status, expected,
):
    host = RouteHost()
    host.overrides[("flight", "成都", "北京", "2027-10-01")] = tool_status

    outcome, _ = await _plan(host)

    question = outcome.extra["need_input"]["question"]
    assert expected in question
    assert "查询失败（查询失败）" not in question
    assert "查询失败（查询超时）" not in question


@pytest.mark.asyncio
async def test_single_missing_leg_rate_limit_question_explains_upstream_limit():
    host = RouteHost()
    host.rate_limit_always.add(MOCK_FLIGHT)
    constraints = _constraints(
        destinations=["北京"],
        days_total=2,
        days_per_city=[2],
    )

    outcome, _ = await _plan(host, constraints)

    question = outcome.extra["need_input"]["question"]
    assert "请求过于频繁" in question
    assert "上游限流" in question
    assert "rate_limited" not in question
    assert "查询失败（查询失败）" not in question


@pytest.mark.asyncio
async def test_many_rate_limited_legs_question_is_user_facing():
    host = RouteHost()
    host.rate_limit_always.add(MOCK_FLIGHT)

    outcome, _ = await _plan(host)

    question = outcome.extra["need_input"]["question"]
    assert question.startswith("有 18 个航段暂未取得可用交通结果")
    assert "上游限流（请求过于频繁）" in question
    assert "rate_limited" not in question
    assert "没查到（原因：rate_limited）" not in question


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_kind", "expected_status", "message"),
    [
        ("auth", "auth", "需要连接授权"),
        ("quota", "error", "额度已用完"),
    ],
)
async def test_plugin_auth_or_quota_failure_short_circuits_remaining_queries(
    failure_kind, expected_status, message,
):
    host = RouteHost(delay=0.01, first_plugin_failure=failure_kind)

    outcome, _ = await _plan(host)

    assert outcome.artifact is not None
    plugin_calls = [
        item for item in host.calls
        if item[0] == MOCK_FLIGHT
    ]
    assert 1 <= len(plugin_calls) <= 5
    assert not any(item[0] == MOCK_HOTEL for item in host.calls)
    legs = [
        leg
        for route in outcome.artifact.data["routes"]
        for leg in route["legs"]
    ]
    assert {leg["status"] for leg in legs} <= {"ok", expected_status}
    failed = [leg for leg in legs if leg["status"] == expected_status]
    assert failed
    assert all(message in leg["message"] for leg in failed)
    assert all(
        "stays" not in route and "hotel_cny" not in route
        for route in outcome.artifact.data["routes"]
    )


@pytest.mark.asyncio
async def test_route_plugin_concurrency_defaults_to_two_and_spaces_call_starts():
    host = RouteHost(delay=0.32)
    constraints = _constraints(
        destinations=["北京"],
        days_total=2,
        days_per_city=[2],
    )

    outcome, _ = await _plan(host, constraints)

    assert AgentConfig.load("route_planner").route_plugin_parallel == 2
    assert outcome.artifact is not None
    assert host.plugin_peak["flight_hotel_mock"] == 2
    starts = [
        started
        for (name, _, _), started in zip(host.calls, host.call_times, strict=True)
        if name == MOCK_FLIGHT
    ]
    assert len(starts) >= 2
    assert all(
        later - earlier >= 0.24
        for earlier, later in zip(starts, starts[1:])
    )


@pytest.mark.asyncio
async def test_rate_limit_pauses_and_blocks_other_same_source_queries_until_probe_recovers():
    host = RouteHost()
    host.rate_limit_first[MOCK_FLIGHT] = 1
    host.rate_limit_retry_after_s = 0.36
    constraints = _constraints(
        destinations=["北京"],
        days_total=2,
        days_per_city=[2],
    )

    outcome, _ = await _plan(host, constraints)

    assert outcome.artifact is not None
    failed = outcome.artifact.data["stats"]["failed"]
    assert 1 <= failed < outcome.artifact.data["stats"]["flight_queries"]
    limited_name, limited_args = host.rate_limited_args[0]
    matching = [
        index
        for index, (name, args, _) in enumerate(host.calls)
        if name == limited_name and args == limited_args
    ]
    assert len(matching) == 2
    assert host.call_times[matching[1]] - host.call_times[matching[0]] >= 0.34
    assert 2 <= len([call for call in host.calls if call[0] == MOCK_FLIGHT]) < 18 * 3
    assert not any(call[0] == MOCK_HOTEL for call in host.calls)
    assert all(
        leg["status"] == "rate_limited"
        for route in outcome.artifact.data["routes"]
        for leg in route["legs"]
        if leg["status"] != "ok"
    )
    assert "请求过于频繁" in outcome.content
    assert any("请求过于频繁" in note for note in outcome.artifact.data["notes"])


@pytest.mark.asyncio
async def test_exhausted_rate_limit_retries_twice_then_continues_other_queries():
    host = RouteHost()
    host.rate_limit_always.add(MOCK_FLIGHT)
    host.rate_limit_retry_after_s = 0

    outcome, _ = await _plan(host)

    assert outcome.artifact is not None
    flight_queries = outcome.artifact.data["stats"]["flight_queries"]
    assert flight_queries == 18
    limited_calls = [
        call for call in host.calls if call[0] == MOCK_FLIGHT
    ]
    assert 2 <= len(limited_calls) < flight_queries * 3
    assert all(
        "stays" not in route and "hotel_cny" not in route
        for route in outcome.artifact.data["routes"]
    )
    assert not any(call[0] == MOCK_HOTEL for call in host.calls)
    assert all(
        leg["status"] == "rate_limited"
        and leg["message"] == "演示交通请求过于频繁，已暂停查询，请稍后重试"
        for route in outcome.artifact.data["routes"]
        for leg in route["legs"]
        if leg["status"] != "ok"
    )
    assert "演示交通请求过于频繁，已暂停查询，请稍后重试" in outcome.content
    assert "请更新天翼出行的 Key" not in outcome.content
    assert any(
        note == "演示交通请求过于频繁，已暂停查询，请稍后重试。"
        for note in outcome.artifact.data["notes"]
    )
    assert not any("天翼出行" in note for note in outcome.artifact.data["notes"])
    assert route_queries.route_rate_limit_message("tianyi-travel") == (
        "天翼出行请求过于频繁，已暂停查询，请稍后重试"
    )


def test_rate_limit_pause_defaults_to_ten_seconds_and_caps_retry_after_at_thirty():
    default_schedule = route_queries._RoutePluginSchedule(2, 0)
    default_schedule.pause()
    assert 9.5 < default_schedule.paused_until - time.monotonic() <= 10.0

    capped_schedule = route_queries._RoutePluginSchedule(2, 0)
    capped_schedule.pause(120)
    assert 29.5 < capped_schedule.paused_until - time.monotonic() <= 30.0

    override_schedule = route_queries._RoutePluginSchedule(2, 0)
    override_schedule.pause(2)
    assert 1.5 < override_schedule.paused_until - time.monotonic() <= 2.0


@pytest.mark.asyncio
async def test_overall_deadline_keeps_finished_results_and_marks_the_rest_timeout():
    host = RouteHost(delay=0.04)
    deadline = time.monotonic() + 0.065

    outcome, nested = await _plan(host, deadline=deadline)

    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "route-compare"
    messages = [
        leg["message"]
        for route in outcome.artifact.data["routes"]
        for leg in route["legs"]
    ]
    assert "查询超时" in messages
    assert any(event == "artifact" and data["renderer"] == "route-compare"
               for event, data in nested)
    assert outcome.artifact.data["stats"]["elapsed_ms"] < 2000


@pytest.mark.asyncio
async def test_route_delegate_reports_a_missing_flight_plugin_without_querying():
    host = RouteHost(flights=False)

    outcome, nested = await _plan(host)

    assert outcome.status is ToolStatus.ERROR
    assert "没有可用的机票查询插件" in outcome.content
    assert outcome.artifact is None
    assert not any(name in {MOCK_FLIGHT, MOCK_HOTEL, GUIDE} for name, _, _ in host.calls)
    assert not any(event == "artifact" for event, _ in nested)


@pytest.mark.asyncio
async def test_empty_candidate_expansion_is_an_explicit_error_without_a_card(monkeypatch):
    host = RouteHost()
    monkeypatch.setattr(route_planner, "build_candidates", lambda draft: [])

    outcome, nested = await _plan(host)

    assert outcome.status is ToolStatus.ERROR
    assert "无法生成候选路线" in outcome.content
    assert outcome.artifact is None
    assert host.calls == []
    assert not any(event == "artifact" for event, _ in nested)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("updates", "field"),
    [
        ({"days_per_city": [3, 3]}, "route_days_per_city"),
        ({"days_per_city": [3, 3, "4"]}, "route_days_per_city"),
        ({"days_per_city": [3, 0, 7]}, "route_days_per_city"),
        ({"start_date": "not-an-iso-date"}, "route_start_date"),
    ],
)
async def test_invalid_constraint_fields_are_dropped_and_turned_into_questions(
    updates, field,
):
    host = RouteHost()
    constraints = _constraints()
    constraints.update(updates)

    outcome, nested = await _plan(host, constraints)

    assert outcome.status is ToolStatus.DENIED
    assert outcome.extra["need_input"]["field"] == field
    assert outcome.artifact is None
    if field == "route_days_per_city":
        assert [name for name, _, _ in host.calls] == [GUIDE, GUIDE, GUIDE]
    else:
        assert host.calls == []
    assert not any(event == "artifact" for event, _ in nested)
    if field == "route_days_per_city":
        assert outcome.extra["need_input"]["options"]
        assert outcome.extra["route_draft"]["days_per_city"] is None
    else:
        assert outcome.extra["route_draft"]["start_date"] is None


@pytest.mark.asyncio
async def test_persistent_validation_failure_returns_an_error_after_one_retry(monkeypatch):
    host = RouteHost()
    attempts: list[dict[str, Any]] = []

    def reject(cls, data):
        attempts.append(data)
        raise ValidationError.from_exception_data(
            cls.__name__,
            [{
                "type": "value_error",
                "loc": ("days_per_city",),
                "input": data,
                "ctx": {"error": ValueError("仍有错误")},
            }],
        )

    monkeypatch.setattr(route_planner.RouteDraft, "model_validate", classmethod(reject))

    outcome, nested = await _plan(host)

    assert outcome.status is ToolStatus.ERROR
    assert "路线比较约束不合法" in outcome.content
    assert len(attempts) == 2
    assert "days_per_city" not in attempts[1]
    assert host.calls == []
    assert not any(event == "artifact" for event, _ in nested)


@pytest.mark.asyncio
async def test_missing_city_split_pauses_with_guided_fallback_without_route_queries():
    host = RouteHost()
    constraints = _constraints()
    constraints.pop("days_per_city")

    outcome, nested = await _plan(host, constraints)

    assert outcome.artifact is None
    assert outcome.extra["need_input"]["field"] == "route_days_per_city"
    assert outcome.extra["need_input"]["options"] == [
        "北京 3 天 · 上海 3 天 · 广州 4 天｜"
        "按城市均分，多出的 1 天给最后一个城市",
        "北京 4 天 · 上海 3 天 · 广州 3 天｜"
        "按城市均分，多出的 1 天给第一个城市",
    ]
    assert all("｜" in option for option in outcome.extra["need_input"]["options"])
    assert outcome.extra["route_draft"]["days_per_city"] is None
    assert outcome.extra["route_draft"]["pending"] == "days_per_city"
    assert [name for name, _, _ in host.calls] == [GUIDE, GUIDE, GUIDE]
    assert not any(event == "artifact" for event, _ in nested)


@pytest.mark.asyncio
async def test_guide_backed_split_is_the_first_option_and_is_not_written_to_the_draft():
    host = RouteHost()
    constraints = _constraints()
    constraints.pop("days_per_city")
    split_llm = ScriptedLLM([json.dumps({
        "days": [2, 5, 3],
        "reasons": [" 故宫和长城集中 ", "适合多留一天", "美食与街巷丰富"],
    }, ensure_ascii=False)])

    outcome, _ = await _plan(host, constraints, split_llm=split_llm)

    assert outcome.status is ToolStatus.DENIED
    need = outcome.extra["need_input"]
    assert need["field"] == "route_days_per_city"
    assert need["options"] == [
        "北京 2 天 · 上海 5 天 · 广州 3 天｜"
        "北京：故宫和长城集中；上海：适合多留一天；广州：美食与街巷丰富",
        "北京 3 天 · 上海 3 天 · 广州 4 天｜"
        "按城市均分，多出的 1 天给最后一个城市",
        "北京 4 天 · 上海 3 天 · 广州 3 天｜"
        "按城市均分，多出的 1 天给第一个城市",
    ]
    sources = need["option_sources"]
    assert len(sources) == len(need["options"])
    assert [group["city"] for group in sources[0]] == ["北京", "上海", "广州"]
    assert [group["reason"] for group in sources[0]] == [
        "故宫和长城集中", "适合多留一天", "美食与街巷丰富",
    ]
    assert sources[0][0]["snapshot_date"] == "2026-10-01"
    assert sources[0][0]["notes"] == [{
        "title": "北京路线笔记",
        "author": "测试作者",
        "url": "https://example.com/北京",
        "likes": 12,
        "excerpt": "笔记摘要",
    }]
    assert sources[1] == []
    assert sources[2] == []
    assert len(split_llm.calls) == 1
    assert split_llm.calls[0]["disable_thinking"] is True
    assert split_llm.calls[0]["response_format"] == {"type": "json_object"}
    assert constrained_guide_calls(host) == 3
    assert outcome.extra["route_draft"]["preferences"] == "经典景点"
    assert outcome.extra["route_draft"]["days_per_city"] is None
    assert outcome.extra["route_draft"]["pending"] == "days_per_city"


@pytest.mark.asyncio
async def test_multiple_model_splits_keep_order_evidence_and_the_three_option_cap():
    host = RouteHost()
    constraints = _constraints()
    constraints.pop("days_per_city")
    split_llm = ScriptedLLM([json.dumps({
        "options": [
            {"days": [2, 5, 3], "reasons": ["集中", "多留一天", "收尾"]},
            {"days": [3, 2, 5], "reasons": ["适中", "短暂", "慢游"]},
            {"days": [4, 3, 3], "reasons": ["景点多", "均衡", "适中"]},
        ],
    }, ensure_ascii=False)])

    outcome, _ = await _plan(host, constraints, split_llm=split_llm)

    options = outcome.extra["need_input"]["options"]
    assert len(options) == 3
    assert [option.split("｜", 1)[0] for option in options] == [
        "北京 2 天 · 上海 5 天 · 广州 3 天",
        "北京 3 天 · 上海 2 天 · 广州 5 天",
        "北京 4 天 · 上海 3 天 · 广州 3 天",
    ]
    assert all("｜" in option and option.split("｜", 1)[1] for option in options)


def constrained_guide_calls(host: RouteHost) -> int:
    return sum(
        name == GUIDE and set(args) == {"city"}
        for name, args, _ in host.calls
    )


def test_recommended_split_option_keeps_the_label_and_caps_only_the_description():
    option = RouteWorkflow._route_split_option(
        ["北京", "上海", "南京"],
        [4, 2, 4],
        ["理由" * 50, "理由" * 50, "理由" * 50],
    )
    label, description = option.split("｜", 1)

    assert label == "北京 4 天 · 上海 2 天 · 南京 4 天"
    assert len(option) > 80
    assert len(description) == 160
    assert description.startswith("北京：")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        json.dumps({"days": [3, 3, 4], "reasons": ["集中", "适中", "充分"]}),
        json.dumps({"days": [4, 3, 3], "reasons": ["集中", "适中", "充分"]}),
    ],
)
async def test_split_option_list_deduplicates_the_suggested_equal_plan(response):
    constraints = _constraints()
    constraints.pop("days_per_city")

    outcome, _ = await _plan(
        RouteHost(), constraints, split_llm=ScriptedLLM([response]),
    )

    options = outcome.extra["need_input"]["options"]
    assert len(options) == 2
    assert "｜" in options[0]
    assert "均分" not in options[0]
    assert len(set(option.split("｜", 1)[0] for option in options)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        json.dumps({"days": [4, 2, 3], "reasons": []}),
        RuntimeError("split model unavailable"),
    ],
)
async def test_invalid_or_failed_split_uses_equal_fallback_with_explicit_note(response):
    constraints = _constraints()
    constraints.pop("days_per_city")

    outcome, _ = await _plan(
        RouteHost(), constraints, split_llm=ScriptedLLM([response]),
    )

    assert outcome.extra["need_input"]["options"] == [
        "北京 3 天 · 上海 3 天 · 广州 4 天｜"
        "按城市均分，多出的 1 天给最后一个城市",
        "北京 4 天 · 上海 3 天 · 广州 3 天｜"
        "按城市均分，多出的 1 天给第一个城市",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("updates", "field"),
    [
        ({"start_date": None}, "route_start_date"),
        ({"preferences": None}, "route_preferences"),
    ],
)
async def test_non_split_questions_do_not_call_the_split_model(updates, field):
    constraints = _constraints()
    constraints.update(updates)
    split_llm = ScriptedLLM(["不应调用"])

    outcome, _ = await _plan(
        RouteHost(), constraints, split_llm=split_llm,
    )

    assert outcome.extra["need_input"]["field"] == field
    assert split_llm.calls == []


@pytest.mark.asyncio
async def test_missing_guide_tool_is_skipped_before_asking_for_a_split():
    class NoGuideHost(RouteHost):
        async def tools_for_async(self, mount, user_id=None):
            if mount == "research":
                return []
            return await super().tools_for_async(mount, user_id)

    host = NoGuideHost()
    constraints = _constraints()
    constraints.pop("days_per_city")
    split_llm = ScriptedLLM([json.dumps({
        "days": [4, 3, 3],
        "reasons": ["理由一", "理由二", "理由三"],
    }, ensure_ascii=False)])

    outcome, _ = await _plan(host, constraints, split_llm=split_llm)

    assert len(split_llm.calls) == 1
    assert host.calls == []
    assert outcome.extra["need_input"]["options"][0].startswith(
        "北京 4 天 · 上海 3 天 · 广州 3 天｜",
    )
    assert outcome.extra["need_input"]["options"][0].endswith("；未参考攻略")
    assert outcome.extra["need_input"]["options"][1].endswith("；未参考攻略")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "北京和上海，3天时间够吗",
        "北京和上海玩3天，哪个更值得",
    ],
)
async def test_route_prefetch_does_not_trigger_without_an_origin(text):
    host = RouteHost()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())

    call = await runner.route._route_prefetch_call({
        "user_id": "u1",
        "conversation_id": "c1",
        "today": date(2027, 9, 30),
        "user_text": text,
    })

    assert call is None
    assert host.calls == []


@pytest.mark.asyncio
async def test_route_prefetch_serializes_reduced_dates_as_iso_strings():
    host = RouteHost()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())

    call = await runner.route._route_prefetch_call({
        "user_id": "u1",
        "conversation_id": "c1",
        "today": date(2027, 9, 30),
        "user_text": "按已确认的路线规划",
        "semantic_route_resume": True,
        "route_draft": {
            "origin": "成都",
            "destinations": ["北京", "上海", "广州"],
            "days_total": 10,
            "start_date": date(2027, 12, 21),
            "end_date": date(2027, 12, 30),
        },
    })

    assert call is not None
    assert call["name"] == "delegate_route_planner"
    args = json.loads(call["arguments"])
    assert args["constraints"]["origin"] == "成都"
    assert args["constraints"]["destinations"] == ["北京", "上海", "广州"]
    assert args["constraints"]["start_date"] == "2027-12-21"
    assert args["constraints"]["end_date"] == "2027-12-30"
    assert args["constraints"]["days_total"] == 10
    assert host.calls == []


@pytest.mark.asyncio
async def test_main_run_injects_route_delegate_once_and_asks_for_missing_date():
    host = RouteHost()
    llm = ScriptedLLM([])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=2))
    recorder = TurnRecorder()
    route_draft = {
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
    }

    events = [event async for event in runner.run(
        [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "按已确认的路线规划"},
        ],
        recorder,
        context={
            "user_id": "u1",
            "conversation_id": "c1",
            "today": date(2027, 9, 30),
            "user_text": "按已确认的路线规划",
            "semantic_route_resume": True,
            "route_draft": route_draft,
        },
    )]

    need = [data for event, data in events if event == "need_input"]
    assert len(need) == 1
    assert need[0]["field"] == "route_start_date"
    assert llm.calls == []
    assert host.calls == []
    calls = [row for row in recorder.rows if row["role"] == "tool"]
    assert len(calls) == 1
    assert calls[0]["tool_calls"]["name"] == "delegate_route_planner"


def test_capability_selection_prefers_tianyi_and_requires_flights():
    assert resolve_capabilities([]) is None
    assert resolve_capabilities([MOCK_HOTEL, GUIDE]) is None
    caps = resolve_capabilities([
        MOCK_FLIGHT, MOCK_HOTEL, TIANYI_FLIGHT, TIANYI_HOTEL,
        "tianyi-travel__check_train",
    ])
    assert caps.flight == TIANYI_FLIGHT
    assert caps.hotel == TIANYI_HOTEL
    assert caps.train == "tianyi-travel__check_train"
    demo = resolve_capabilities([MOCK_FLIGHT, MOCK_HOTEL])
    assert demo.is_demo is True
    assert resolve_capabilities([PLAN_TIANYI_FLIGHT, PLAN_MOCK_FLIGHT]).flight == PLAN_TIANYI_FLIGHT
    assert caps.sources == ["tianyi-travel"]
    assert resolve_hotel_tool([GUIDE]) is None
    assert resolve_hotel_tool([MOCK_HOTEL]) == MOCK_HOTEL
    assert resolve_hotel_tool([MOCK_HOTEL, TIANYI_HOTEL]) == TIANYI_HOTEL


def test_tool_argument_builders_follow_each_plugin_schema():
    leg = {"origin": "成都", "dest": "北京", "date": "2027-10-01"}
    stay = {"city": "北京", "checkin": "2027-10-01", "checkout": "2027-10-04"}
    assert flight_args(TIANYI_FLIGHT, leg) == {
        "ori_cityname": "成都", "des_cityname": "北京", "date": "2027-10-01",
        "orderField": "amount",
    }
    assert flight_args(MOCK_FLIGHT, leg) == {
        "dest": "北京", "origin": "成都", "date": "2027-10-01",
    }
    assert hotel_args(TIANYI_HOTEL, stay) == {
        "cityname": "北京", "datein": "2027-10-01", "dateout": "2027-10-04",
    }
    assert hotel_args(MOCK_HOTEL, stay) == {
        "city": "北京", "checkin": "2027-10-01", "checkout": "2027-10-04",
    }
    assert hotel_args(TIANYI_HOTEL, {**stay, "keyword": "故宫"}) == {
        "cityname": "北京", "datein": "2027-10-01", "dateout": "2027-10-04",
        "keyword": "故宫",
    }
    assert hotel_args(MOCK_HOTEL, {**stay, "keyword": "故宫"}) == {
        "city": "北京", "checkin": "2027-10-01", "checkout": "2027-10-04",
        "keyword": "故宫",
    }
    assert train_args("tianyi-travel__check_train", leg) == {
        "ori_cityname": "成都",
        "des_cityname": "北京",
        "date": "2027-10-01",
        "orderField": "amount",
    }


@pytest.mark.parametrize(
    ("status", "rows", "expected"),
    [
        (ToolStatus.OK, [{"x": 1}], "ok"),
        (ToolStatus.OK, [], "empty"),
        (ToolStatus.EMPTY, [], "empty"),
        (ToolStatus.ERROR, [], "error"),
        (ToolStatus.DENIED, [], "error"),
        (ToolStatus.SKIPPED, [], "error"),
        (ToolStatus.TIMEOUT, [], "timeout"),
        (ToolStatus.NEEDS_AUTH, [], "auth"),
    ],
)
def test_classify_separates_empty_from_every_failure(status, rows, expected):
    assert classify(ToolOutcome(status, ""), rows) == expected


def test_train_rows_fall_back_to_candidate_fields_and_drop_unpriced_rows():
    artifact = Artifact(
        id="train",
        renderer="markdown",
        title="火车",
        data={"data": {"trainList": [
            {
                "trainCode": "G123",
                "depStationName": "成都东",
                "arrStationName": "北京西",
                "startTime": "2027-10-01 08:00:00",
                "arriveTime": "2027-10-01 15:30:00",
                "durationMin": 450,
                "detailUrl": "https://example.com/g123",
                "seatList": [
                    {"seatName": "一等座", "price": "¥932"},
                    {"seatName": "二等座", "price": 553},
                ],
            },
            {"trainCode": "G999", "depStation": "成都东", "arrStation": "北京西"},
        ]}},
        provenance={"plugin": "tianyi-travel", "tool": "check_train"},
    )

    rows = tianyi_train_rows(artifact)

    assert rows == [{
        "carrier": "G123",
        "dep_place": "成都东",
        "arr_place": "北京西",
        "dep_time": "08:00",
        "arr_time": "15:30",
        "price_cny": 553,
        "duration_min": 450,
        "url": "https://example.com/g123",
    }]


def test_train_duration_accepts_only_numeric_values_or_pure_numeric_strings():
    rows = [
        {
            "trainCode": "G1",
            "duration": "2小时15分",
            "seatList": [{"price": 100}],
        },
        {
            "trainCode": "G2",
            "duration": "135",
            "seatList": [{"price": 200}],
        },
        {
            "trainCode": "G3",
            "durationMin": 90,
            "seatList": [{"price": 300}],
        },
    ]
    artifact = Artifact(
        id="train-durations",
        renderer="markdown",
        title="火车",
        data={"data": {"trainList": rows}},
        provenance={"plugin": "tianyi-travel", "tool": "check_train"},
    )

    parsed = tianyi_train_rows(artifact)

    assert "duration_min" not in parsed[0]
    assert parsed[1]["duration_min"] == 135
    assert parsed[2]["duration_min"] == 90


def test_route_today_fallback_uses_shanghai_time(monkeypatch):
    captured: dict[str, Any] = {}

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            captured["tz"] = tz
            return cls(2026, 12, 21, 0, 30, tzinfo=tz)

    monkeypatch.setattr(route_queries, "datetime", FixedDateTime)

    assert route_queries._route_today({}) == date(2026, 12, 21)
    assert captured["tz"] == ZoneInfo("Asia/Shanghai")


def test_route_delegate_description_lists_constraint_keys_and_fill_rule():
    description = DELEGATE_SPECS["route_planner"].description

    for key in (
        "origin", "destinations", "days_total", "start_date", "days_per_city",
        "order", "return_to_origin", "travelers",
    ):
        assert key in description
    assert "缺的就不要填，宿主会问用户" in description
