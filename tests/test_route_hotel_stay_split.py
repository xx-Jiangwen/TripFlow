"""Hotel-stay split/merge validation and deterministic host execution."""

from __future__ import annotations

import copy
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from src.agent.loop import AgentRunner
from src.agent.route import actions as route_actions
from src.agent.route.workflow import RouteWorkflow
from src.agent.router import AgentChatRequest
from src.agent.route_itinerary import itinerary_anchor_keyword_for_stay
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus
from src.api import app
from tests.agent_fakes import MemoryStore, parse_sse
from tests.test_agent_api import Harness


def _stay(
    city: str,
    checkin: str,
    checkout: str,
    *,
    anchor: str = "",
    price: int = 400,
    hotels: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    nights = (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days
    row: dict[str, Any] = {
        "city": city,
        "checkin": checkin,
        "checkout": checkout,
        "nights": nights,
        "stayKey": f"{city}|{checkin}|{checkout}",
        "status": "ok",
        "anchor": anchor,
        "anchor_matched": bool(anchor),
        "anchor_fallback": False,
        "price_cny_per_night": price,
        "total_cny": price * nights,
        "hotels": copy.deepcopy(hotels) if hotels is not None else [{
            "name": f"{anchor or city}酒店",
            "price_cny_per_night": price,
            "area": city,
            "link": f"https://example.test/{city}/{price}",
        }],
        "message": "",
    }
    if extra:
        row.update(copy.deepcopy(extra))
    return row


def _hotel_data(
    stays: list[dict[str, Any]],
    *,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "stays": copy.deepcopy(stays),
        "hotels": [
            copy.deepcopy(hotel)
            for stay in stays
            for hotel in (stay.get("hotels") or [])
        ],
        "notes": list(notes or ["价格供参考"]),
        "generated_at": "2026-12-20T10:00:00+08:00",
    }


def _five_night_stays() -> list[dict[str, Any]]:
    return [
        _stay("广州", "2026-12-23", "2026-12-28", anchor="原广州锚点"),
        _stay(
            "上海",
            "2026-12-28",
            "2026-12-29",
            anchor="外滩",
            price=300,
            extra={"cached": True, "source": "kept-unchanged"},
        ),
    ]


def _draft_data() -> dict[str, Any]:
    return {
        "title": "广州→上海 · 6 天行程",
        "days": [
            {
                "day_index": 1,
                "city": "广州",
                "date": "2026-12-23",
                "theme": "广州1",
                "items": [{
                    "type": "poi",
                    "name": "广州塔",
                    "source": "rag:test",
                }],
            },
            {
                "day_index": 2,
                "city": "广州",
                "date": "2026-12-24",
                "theme": "广州2",
                "items": [{"type": "poi", "name": "沙面", "source": "rag:test"}],
            },
            {
                "day_index": 3,
                "city": "广州",
                "date": "2026-12-25",
                "theme": "广州3",
                "items": [{
                    "type": "museum",
                    "name": "越秀公园",
                    "source": "rag:test",
                }],
            },
            {
                "day_index": 4,
                "city": "广州",
                "date": "2026-12-26",
                "theme": "广州4",
                "items": [{"type": "poi", "name": "北京路", "source": "rag:test"}],
            },
            {
                "day_index": 5,
                "city": "广州",
                "date": "2026-12-27",
                "theme": "广州5",
                "items": [{"type": "poi", "name": "沙面", "source": "rag:test"}],
            },
            {
                "day_index": 6,
                "city": "上海",
                "date": "2026-12-28",
                "theme": "上海",
                "items": [{"type": "poi", "name": "外滩", "source": "rag:test"}],
            },
        ],
    }


def _seed_staged(store: MemoryStore) -> None:
    cid, user = "s-route", "owner-a"
    store.conversations[cid] = user
    store.artifacts.extend([
        {
            "id": "card-route",
            "conversation_id": cid,
            "user_id": user,
            "turn_index": 1,
            "tool_call_id": "route-call",
            "renderer": "route-compare",
            "title": "多城市路线参考价",
            "data": {
                "request": {
                    "origin": "成都",
                    "destinations": ["广州", "上海"],
                    "days_total": 6,
                    "start_date": "2026-12-23",
                    "end_date": "2026-12-28",
                    "travelers": 2,
                    "room_type": "双床房",
                    "party_confirmed": True,
                },
                "routes": [{
                    "index": 0,
                    "order": ["广州", "上海"],
                    "legs": [],
                    "stays": [],
                    "missing": [],
                }],
            },
            "provenance": {
                "plugin": "route_planner",
                "tool": "compare_routes",
                "demo": False,
            },
        },
        {
            "id": "draft-1",
            "conversation_id": cid,
            "user_id": user,
            "turn_index": 2,
            "tool_call_id": "draft-call",
            "renderer": "itinerary",
            "title": "广州→上海 · 6 天行程",
            "data": _draft_data(),
            "provenance": {
                "plugin": "trip_planner",
                "tool": "attraction_plan",
                "stage": "attraction",
                "route_artifact_id": "card-route",
                "route_index": 0,
                "anchors": {"广州": "广州塔", "上海": "外滩"},
            },
        },
        {
            "id": "hotel-1",
            "conversation_id": cid,
            "user_id": user,
            "turn_index": 3,
            "tool_call_id": "hotel-call",
            "renderer": "hotel-list",
            "title": "选择酒店",
            "data": _hotel_data(_five_night_stays()),
            "provenance": {
                "plugin": "fake-hotel",
                "tool": "recommend_hotels",
                "demo": False,
                "stage": "hotel_options",
                "itinerary_artifact_id": "draft-1",
                "route_artifact_id": "card-route",
            },
        },
    ])


@pytest.fixture
def route_harness():
    from tests.test_route_party_choice import _RouteHarnessContext

    def build():
        return _RouteHarnessContext()

    return build


def _force_mock_hotel_tool(monkeypatch) -> None:
    from src.agent import turn_service
    from src.agent.route import stages

    choose_mock = lambda _entries: "flight_hotel_mock__search_hotels"
    monkeypatch.setattr(turn_service, "resolve_hotel_tool", choose_mock)
    monkeypatch.setattr(stages, "resolve_hotel_tool", choose_mock)


def test_hotel_split_replaces_one_stay_and_accepts_every_legal_boundary():
    original = _five_night_stays()
    data = _hotel_data(original)
    untouched = copy.deepcopy(original[1])

    for boundary in ("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"):
        prepared = route_actions._prepare_hotel_split(
            data,
            "广州|2026-12-23|2026-12-28",
            boundary,
        )
        left, right, shanghai = prepared["stays"]
        assert left["stayKey"] == f"广州|2026-12-23|{boundary}"
        assert right["stayKey"] == f"广州|{boundary}|2026-12-28"
        assert left["nights"] + right["nights"] == 5
        assert shanghai == untouched
        assert prepared["affected_keys"] == [left["stayKey"], right["stayKey"]]

    without_nights = _hotel_data(_five_night_stays())
    without_nights["stays"][0].pop("nights")
    prepared = route_actions._prepare_hotel_split(
        without_nights,
        "广州|2026-12-23|2026-12-28",
        "2026-12-25",
    )
    assert prepared["affected_stays"][0]["nights"] == 2
    assert prepared["affected_stays"][1]["nights"] == 3


@pytest.mark.parametrize(
    "boundary",
    [
        "2026-12-23",
        "2026-12-28",
        "2026-12-29",
        "2026/12/25",
        "20261225",
        "2026-02-30",
        "2026-12-25T00:00:00",
    ],
)
def test_hotel_split_rejects_invalid_or_out_of_range_dates(boundary):
    data = _hotel_data(_five_night_stays())
    with pytest.raises(route_actions.HotelSplitInvalid):
        route_actions._prepare_hotel_split(
            data,
            "广州|2026-12-23|2026-12-28",
            boundary,
        )


def test_hotel_stay_validation_rejects_unknown_duplicate_discontinuous_and_excess_stays():
    data = _hotel_data(_five_night_stays())
    with pytest.raises(route_actions.HotelSplitInvalid):
        route_actions._prepare_hotel_split(data, "不存在", "2026-12-25")
    with pytest.raises(route_actions.HotelMergeInvalid):
        route_actions._prepare_hotel_merge(data, "不存在")

    duplicate = _hotel_data(_five_night_stays())
    duplicate["stays"][1]["stayKey"] = duplicate["stays"][0]["stayKey"]
    with pytest.raises(route_actions.HotelSplitInvalid):
        route_actions._prepare_hotel_split(
            duplicate,
            duplicate["stays"][0]["stayKey"],
            "2026-12-25",
        )

    gap = _hotel_data([
        _stay("广州", "2026-12-23", "2026-12-25"),
        _stay("广州", "2026-12-26", "2026-12-28"),
    ])
    with pytest.raises(route_actions.HotelMergeInvalid):
        route_actions._prepare_hotel_merge(gap, gap["stays"][0]["stayKey"])

    bad_nights = _hotel_data([_stay("广州", "2026-12-23", "2026-12-25")])
    bad_nights["stays"][0]["nights"] = 1
    with pytest.raises(route_actions.HotelSplitInvalid):
        route_actions._prepare_hotel_split(
            bad_nights,
            bad_nights["stays"][0]["stayKey"],
            "2026-12-24",
        )

    four = _hotel_data([
        _stay("广州", "2026-12-23", "2026-12-26"),
        _stay("广州", "2026-12-26", "2026-12-27"),
        _stay("广州", "2026-12-27", "2026-12-28"),
        _stay("广州", "2026-12-28", "2026-12-29"),
    ])
    with pytest.raises(route_actions.HotelSplitInvalid, match="最多拆分 4 段"):
        route_actions._prepare_hotel_split(
            four,
            four["stays"][0]["stayKey"],
            "2026-12-25",
        )
    five = copy.deepcopy(four)
    five["stays"].append(_stay("广州", "2026-12-29", "2026-12-30"))
    with pytest.raises(route_actions.HotelMergeInvalid, match="最多拆分 4 段"):
        route_actions._prepare_hotel_merge(five, five["stays"][0]["stayKey"])


def test_hotel_merge_prefers_previous_same_city_stay_then_next_and_sums_nights():
    stays = [
        _stay("广州", "2026-12-23", "2026-12-25"),
        _stay("广州", "2026-12-25", "2026-12-27"),
        _stay("广州", "2026-12-27", "2026-12-29"),
    ]
    data = _hotel_data(stays)
    middle = data["stays"][1]["stayKey"]
    merged = route_actions._prepare_hotel_merge(data, middle)
    assert [stay["stayKey"] for stay in merged["stays"]] == [
        "广州|2026-12-23|2026-12-27",
        "广州|2026-12-27|2026-12-29",
    ]
    assert merged["stays"][0]["nights"] == 4
    assert merged["affected_keys"] == ["广州|2026-12-23|2026-12-27"]

    first = route_actions._prepare_hotel_merge(
        data,
        data["stays"][0]["stayKey"],
    )
    assert first["affected_keys"] == ["广州|2026-12-23|2026-12-27"]
    assert len(first["stays"]) == 2

    isolated = _hotel_data([_stay("广州", "2026-12-23", "2026-12-25")])
    with pytest.raises(route_actions.HotelMergeInvalid, match="没有可合并"):
        route_actions._prepare_hotel_merge(
            isolated,
            isolated["stays"][0]["stayKey"],
        )


def test_itinerary_anchor_for_stay_is_half_open_city_scoped_and_prefers_poi():
    itinerary = {"days": [
        {
            "date": "2026-12-23",
            "city": "广州",
            "items": [{"type": "poi", "name": "广州塔"}],
        },
        {
            "date": "2026-12-24",
            "city": "广州",
            "items": [{"type": "transport", "name": "地铁"}],
        },
        {
            "date": "2026-12-25",
            "city": "广州",
            "items": [
                {"type": "meal", "name": "早茶"},
                {"type": "museum", "name": "越秀公园"},
            ],
        },
        {
            "date": "2026-12-28",
            "city": "广州",
            "items": [{"type": "poi", "name": "广州塔"}],
        },
        {
            "date": "2026-12-25",
            "city": "上海",
            "items": [{"type": "poi", "name": "外滩"}],
        },
    ]}

    assert itinerary_anchor_keyword_for_stay(
        itinerary, "广州", "2026-12-23", "2026-12-25",
    ) == "广州塔"
    assert itinerary_anchor_keyword_for_stay(
        itinerary, "广州", "2026-12-25", "2026-12-27",
    ) == "越秀公园"
    assert itinerary_anchor_keyword_for_stay(
        itinerary, "广州", "2026-12-28", "2026-12-29",
    ) == "广州塔"
    assert itinerary_anchor_keyword_for_stay(
        itinerary, "上海", "2026-12-25", "2026-12-26",
    ) == "外滩"
    assert itinerary_anchor_keyword_for_stay(
        itinerary, "上海", "2026-12-23", "2026-12-24",
    ) == ""


def test_hotel_split_merge_actions_are_mutually_exclusive_and_forbid_extra_fields():
    split = {"artifact_id": "hotel-1", "stay_key": "k", "split_date": "2026-12-25"}
    merge = {"artifact_id": "hotel-1", "stay_key": "k"}
    with pytest.raises(ValidationError):
        AgentChatRequest(
            session_id="s",
            hotel_split=split,
            hotel_merge=merge,
        )
    with pytest.raises(ValidationError):
        AgentChatRequest(
            session_id="s",
            resume={"task_id": "t", "version": 1},
            hotel_split=split,
        )
    with pytest.raises(ValidationError):
        AgentChatRequest(
            session_id="s",
            hotel_split={**split, "unexpected": True},
        )
    with pytest.raises(ValidationError):
        AgentChatRequest(hotel_merge=merge)


def test_hotel_select_nights_action_schema_is_exclusive_and_validated():
    payload = {
        "artifact_id": "hotel-1",
        "stay_key": "广州|2026-12-23|2026-12-28",
        "hotel_index": 1,
        "nights": 2,
    }
    action = AgentChatRequest(
        session_id="s", hotel_select_nights=payload,
    )
    assert action.hotel_select_nights is not None
    assert action.hotel_select_nights.nights == 2
    assert action.hotel_select_nights.start_night == 0
    for invalid in (
        {**payload, "nights": 0},
        {**payload, "nights": -1},
        {**payload, "nights": 366},
        {**payload, "hotel_index": -1},
        {**payload, "extra": True},
    ):
        with pytest.raises(ValidationError):
            AgentChatRequest(session_id="s", hotel_select_nights=invalid)
    with pytest.raises(ValidationError):
        AgentChatRequest(hotel_select_nights=payload)
    with pytest.raises(ValidationError):
        AgentChatRequest(
            session_id="s",
            hotel_select_nights=payload,
            hotel_merge={"artifact_id": "hotel-1", "stay_key": payload["stay_key"]},
        )


def test_prepare_hotel_select_nights_retains_chosen_prefix_and_requeries_only_remainder():
    stays = _five_night_stays()
    stays[0]["hotels"] = [
        {"name": "塔景酒店", "price_cny_per_night": 400, "area": "海珠区"},
        {"name": "江景酒店", "price_cny_per_night": 550, "area": "天河区"},
    ]
    data = _hotel_data(stays)

    prepared = route_actions._prepare_hotel_select_nights(
        data, stays[0]["stayKey"], 1, 2,
    )

    assert prepared["kind"] == "select_nights"
    assert [stay["stayKey"] for stay in prepared["stays"]] == [
        "广州|2026-12-23|2026-12-25",
        "广州|2026-12-25|2026-12-28",
        "上海|2026-12-28|2026-12-29",
    ]
    left, right, shanghai = prepared["stays"]
    assert left["nights"] == 2
    assert right["nights"] == 3
    assert left["nights"] + right["nights"] == 5
    assert left["selectedHotelIndex"] == 0
    assert left["hotels"] == [{
        "name": "江景酒店",
        "price_cny_per_night": 550,
        "area": "天河区",
        "total_cny": 1100,
    }]
    assert left["price_cny_per_night"] == 550
    assert left["total_cny"] == 1100
    assert right["stayKey"] == "广州|2026-12-25|2026-12-28"
    assert shanghai == stays[1]
    assert [stay["stayKey"] for stay in prepared["affected_stays"]] == [
        "广州|2026-12-25|2026-12-28",
    ]
    assert prepared["affected_keys"] == ["广州|2026-12-25|2026-12-28"]
    assert prepared["preserved_keys"] == ["广州|2026-12-23|2026-12-25"]
    assert prepared["selected_key"] == "广州|2026-12-23|2026-12-25"


@pytest.mark.parametrize("nights", [-2, 0, 6, 99])
def test_prepare_hotel_select_nights_rejects_out_of_range_nights(nights):
    stays = _five_night_stays()
    with pytest.raises(route_actions.HotelSelectNightsInvalid):
        route_actions._prepare_hotel_select_nights(
            _hotel_data(stays), stays[0]["stayKey"], 0, nights,
        )


def test_prepare_hotel_select_nights_retains_last_two_nights():
    stays = _five_night_stays()
    stays[0]["hotels"] = [{"name": "后段酒店", "price_cny_per_night": 500}]
    prepared = route_actions._prepare_hotel_select_nights(
        _hotel_data(stays), stays[0]["stayKey"], 0, 2, 3,
    )

    assert [stay["stayKey"] for stay in prepared["stays"]] == [
        "广州|2026-12-23|2026-12-26",
        "广州|2026-12-26|2026-12-28",
        "上海|2026-12-28|2026-12-29",
    ]
    left, selected, _ = prepared["stays"]
    assert left["nights"] == 3 and left.get("hotels", []) == []
    assert selected["nights"] == 2
    assert selected["hotels"] == [{
        "name": "后段酒店",
        "price_cny_per_night": 500,
        "total_cny": 1000,
    }]
    assert prepared["selected_key"] == selected["stayKey"]
    assert prepared["affected_keys"] == [left["stayKey"]]
    assert prepared["preserved_keys"] == [selected["stayKey"]]


def test_prepare_hotel_select_nights_supports_middle_window_and_both_sides():
    stays = _five_night_stays()
    stays[0]["hotels"] = [{"name": "中段酒店", "price_cny_per_night": 450}]
    prepared = route_actions._prepare_hotel_select_nights(
        _hotel_data(stays), stays[0]["stayKey"], 0, 2, 1,
    )

    before, selected, after = prepared["stays"][:3]
    assert [before["nights"], selected["nights"], after["nights"]] == [1, 2, 2]
    assert [before["stayKey"], selected["stayKey"], after["stayKey"]] == [
        "广州|2026-12-23|2026-12-24",
        "广州|2026-12-24|2026-12-26",
        "广州|2026-12-26|2026-12-28",
    ]
    assert before["checkout"] == selected["checkin"]
    assert selected["checkout"] == after["checkin"]
    assert selected["hotels"][0]["name"] == "中段酒店"
    assert selected["selectedHotelIndex"] == 0
    assert prepared["affected_keys"] == [before["stayKey"], after["stayKey"]]
    assert prepared["preserved_keys"] == [selected["stayKey"]]
    assert [stay["stayKey"] for stay in prepared["affected_stays"]] == prepared["affected_keys"]


def test_prepare_hotel_select_nights_full_window_preserves_all_candidates():
    stays = _five_night_stays()
    stays[0]["hotels"] = [
        {"name": "整段酒店", "price_cny_per_night": 600},
        {"name": "另一家", "price_cny_per_night": 700},
    ]
    prepared = route_actions._prepare_hotel_select_nights(
        _hotel_data(stays), stays[0]["stayKey"], 1, 5, 0,
    )

    assert prepared["needs_query"] is False
    assert prepared["affected_stays"] == []
    assert prepared["affected_keys"] == []
    assert len(prepared["stays"]) == 2
    selected = prepared["stays"][0]
    assert selected["stayKey"] == stays[0]["stayKey"]
    assert selected["nights"] == 5
    assert selected["hotels"] == stays[0]["hotels"]
    assert len(selected["hotels"]) == 2
    assert selected["selectedHotelIndex"] == 1
    assert selected["total_cny"] == stays[0]["total_cny"]
    assert prepared["preserved_keys"] == [selected["stayKey"]]


@pytest.mark.parametrize("start,nights", [(-1, 2), (0, 6), (4, 2), (5, 1)])
def test_prepare_hotel_select_nights_rejects_invalid_window(start, nights):
    stays = _five_night_stays()
    with pytest.raises(
        route_actions.HotelSelectNightsInvalid,
        match="所选时间段",
    ):
        route_actions._prepare_hotel_select_nights(
            _hotel_data(stays), stays[0]["stayKey"], 0, nights, start,
        )


def test_prepare_hotel_select_nights_enforces_four_segments_after_middle_split():
    first = _stay("广州", "2026-12-23", "2026-12-28")
    stays = [
        first,
        _stay("广州", "2026-12-28", "2026-12-29"),
        _stay("广州", "2026-12-29", "2026-12-30"),
    ]
    with pytest.raises(
        route_actions.HotelSelectNightsInvalid,
        match="最多拆分 4 段",
    ):
        route_actions._prepare_hotel_select_nights(
            _hotel_data(stays), first["stayKey"], 0, 2, 1,
        )


def test_prepare_hotel_select_nights_handles_one_night_and_rejects_hotel_and_four_segments():
    stays = _five_night_stays()
    data = _hotel_data(stays)
    for hotel_index in (-1, 1, 99):
        with pytest.raises(route_actions.HotelSelectNightsInvalid):
            route_actions._prepare_hotel_select_nights(
                data, stays[0]["stayKey"], hotel_index, 2,
            )
    one_night = _stay("上海", "2026-12-28", "2026-12-29")
    one = route_actions._prepare_hotel_select_nights(
        _hotel_data([one_night]), one_night["stayKey"], 0, 1,
    )
    assert one["needs_query"] is False
    assert one["stays"][0]["hotels"][0]["name"] == "上海酒店"

    first = _stay("广州", "2026-12-23", "2026-12-26")
    four = [first] + [
        _stay("广州", f"2026-12-{day}", f"2026-12-{day + 1}")
        for day in (26, 27, 28)
    ]
    with pytest.raises(route_actions.HotelSelectNightsInvalid):
        route_actions._prepare_hotel_select_nights(
            _hotel_data(four), first["stayKey"], 0, 1,
        )


@pytest.mark.asyncio
async def test_hotel_select_nights_keeps_selection_and_requeries_only_remainder_end_to_end(
    route_harness,
    monkeypatch,
):
    calls: list[dict[str, Any]] = []
    _force_mock_hotel_tool(monkeypatch)

    async def fake_call_query(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        context: dict[str, Any],
        refresh: bool = False,
    ) -> ToolOutcome:
        calls.append(copy.deepcopy(args))
        return ToolOutcome(
            ToolStatus.OK,
            "酒店结果已展示",
            artifact=Artifact(
                id="query-remainder",
                renderer="hotel-list",
                title="查询结果",
                data={"hotels": [{
                    "name": "剩余晚数酒店",
                    "area": "广州",
                    "price_cny_per_night": 500,
                    "link": "https://example.test/remainder",
                }]},
                provenance={
                    "plugin": "flight-hotel-mock",
                    "tool": "search_hotels",
                    "demo": True,
                },
            ),
            extra={"summary": "酒店结果已展示"},
        )

    monkeypatch.setattr(RouteWorkflow, "_call_route_query", fake_call_query)
    async with route_harness() as h:
        _seed_staged(h.store)
        hotel = next(item for item in h.store.artifacts if item["id"] == "hotel-1")
        hotel["data"]["stays"][0]["hotels"] = [
            {
                "name": "广州塔酒店",
                "area": "海珠区",
                "price_cny_per_night": 400,
                "link": "https://example.test/tower",
            },
            {
                "name": "珠江江景酒店",
                "area": "天河区",
                "price_cny_per_night": 550,
                "link": "https://example.test/river",
            },
        ]
        hotel["data"]["hotels"] = [
            row
            for stay in hotel["data"]["stays"]
            for row in stay["hotels"]
        ]

        response = await h.post({
            "session_id": "s-route",
            "hotel_select_nights": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "hotel_index": 1,
                "nights": 2,
            },
        })
        assert response.status_code == 200, response.text
        events = parse_sse(response.text)
        updated = next(data for event, data in events if event == "artifact")
        assert updated["id"] == "hotel-1"
        stays = updated["data"]["stays"]
        assert [stay["stayKey"] for stay in stays] == [
            "广州|2026-12-23|2026-12-25",
            "广州|2026-12-25|2026-12-28",
            "上海|2026-12-28|2026-12-29",
        ]
        assert [stay["nights"] for stay in stays] == [2, 3, 1]
        left, remainder, shanghai = stays
        assert left["selectedHotelIndex"] == 0
        assert [hotel["name"] for hotel in left["hotels"]] == ["珠江江景酒店"]
        assert left["total_cny"] == 1100
        assert remainder["hotels"][0]["name"] == "剩余晚数酒店"
        assert remainder["status"] == "ok"
        assert shanghai == _five_night_stays()[1]
        assert calls == [{
            "city": "广州",
            "checkin": "2026-12-25",
            "checkout": "2026-12-28",
            "keyword": "越秀公园",
        }]
        assert any(
            "已按所选时间段保留酒店" in note
            for note in updated["data"]["notes"]
        )
        assert h.llms[-1].calls == []
        assert [row["content"] for row in h.store.rows if row["role"] == "user"][-1] == (
            "选择酒店并住 2 晚"
        )
        assert "已选择酒店并拆分住宿段" in next(
            data["delta"] for event, data in events if event == "text_delta"
        )

        h.script_agents(main=["已生成最终行程。"])
        choice = await h.post({
            "session_id": "s-route",
            "hotel_choice": {
                "artifact_id": "hotel-1",
                "selections": [
                    {"stay_key": left["stayKey"], "hotel_index": 0},
                    {"stay_key": remainder["stayKey"], "hotel_index": 0},
                    {"stay_key": shanghai["stayKey"], "hotel_index": 0},
                ],
            },
        })
        assert choice.status_code == 200, choice.text
        final = next(
            data for event, data in parse_sse(choice.text)
            if event == "artifact" and data["renderer"] == "itinerary"
        )
        assert [row["name"] for row in final["data"]["hotels"]] == [
            "珠江江景酒店",
            "剩余晚数酒店",
            "外滩酒店",
        ]
        assert [row["total_cny"] for row in final["data"]["hotels"]] == [
            1100,
            1500,
            300,
        ]


@pytest.mark.asyncio
async def test_hotel_select_nights_full_stay_updates_without_querying(
    route_harness,
    monkeypatch,
):
    calls: list[dict[str, Any]] = []

    async def should_not_query(*_args, **_kwargs):
        calls.append({"unexpected": True})
        raise AssertionError("整段选择不应重新查询酒店")

    monkeypatch.setattr(RouteWorkflow, "_call_route_query", should_not_query)
    async with route_harness() as h:
        _seed_staged(h.store)
        hotel = next(item for item in h.store.artifacts if item["id"] == "hotel-1")
        hotel["data"]["stays"][0]["hotels"] = [
            {
                "name": "整段保留酒店",
                "area": "海珠区",
                "price_cny_per_night": 450,
                "link": "https://example.test/full",
            },
            {
                "name": "整段备选酒店",
                "area": "天河区",
                "price_cny_per_night": 520,
                "link": "https://example.test/full-alt",
            },
        ]
        hotel["data"]["hotels"] = [
            row for stay in hotel["data"]["stays"] for row in stay["hotels"]
        ]
        response = await h.post({
            "session_id": "s-route",
            "hotel_select_nights": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "hotel_index": 1,
                "nights": 5,
                "start_night": 0,
            },
        })

        assert response.status_code == 200, response.text
        assert calls == []
        events = parse_sse(response.text)
        updated = next(data for event, data in events if event == "artifact")
        guangzhou, shanghai = updated["data"]["stays"]
        assert guangzhou["stayKey"] == "广州|2026-12-23|2026-12-28"
        assert guangzhou["nights"] == 5
        assert guangzhou["selectedHotelIndex"] == 1
        assert [hotel["name"] for hotel in guangzhou["hotels"]] == [
            "整段保留酒店",
            "整段备选酒店",
        ]
        assert guangzhou["hotels"][0]["price_cny_per_night"] == 450
        assert guangzhou["hotels"][1]["price_cny_per_night"] == 520
        assert updated["data"]["hotels"][:2] == guangzhou["hotels"]
        assert shanghai == _five_night_stays()[1]
        stored = next(item for item in h.store.artifacts if item["id"] == "hotel-1")
        assert stored["data"]["stays"][0]["hotels"] == guangzhou["hotels"]
        assert stored["data"]["stays"][0]["selectedHotelIndex"] == 1
        assert any(
            "已选择该酒店并保留整段住宿" in note
            for note in updated["data"]["notes"]
        )
        assert "已选择该酒店并保留整段住宿" in next(
            data["delta"] for event, data in events if event == "text_delta"
        )
        assert [row["content"] for row in h.store.rows if row["role"] == "user"][-1] == (
            "选择酒店并住 5 晚"
        )


@pytest.mark.asyncio
async def test_hotel_select_nights_keeps_selected_prefix_when_remainder_query_fails(
    route_harness,
    monkeypatch,
):
    calls: list[dict[str, Any]] = []
    _force_mock_hotel_tool(monkeypatch)

    async def needs_auth(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        context: dict[str, Any],
        refresh: bool = False,
    ) -> ToolOutcome:
        calls.append(copy.deepcopy(args))
        return ToolOutcome(
            ToolStatus.NEEDS_AUTH,
            "需要先连接授权",
            extra={"summary": "需要先连接授权"},
        )

    monkeypatch.setattr(RouteWorkflow, "_call_route_query", needs_auth)
    async with route_harness() as h:
        _seed_staged(h.store)
        response = await h.post({
            "session_id": "s-route",
            "hotel_select_nights": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "hotel_index": 0,
                "nights": 2,
            },
        })
        assert response.status_code == 200, response.text
        events = parse_sse(response.text)
        updated = next(data for event, data in events if event == "artifact")
        left, remainder = updated["data"]["stays"][:2]
        assert left["selectedHotelIndex"] == 0
        assert left["hotels"][0]["name"] == "原广州锚点酒店"
        assert remainder["status"] == "auth"
        assert remainder["hotels"] == []
        assert remainder["message"] == "需要先连接授权"
        assert updated["data"]["stays"][-1] == _five_night_stays()[-1]
        assert len(calls) == 1
        assert calls[0]["checkin"] == "2026-12-25"
        assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_hotel_select_nights_rejects_invalid_artifacts_without_side_effects(
    route_harness,
):
    async with route_harness() as h:
        _seed_staged(h.store)
        original = copy.deepcopy(h.store.artifacts)
        rows_before = copy.deepcopy(h.store.rows)
        base = {
            "artifact_id": "hotel-1",
            "stay_key": "广州|2026-12-23|2026-12-28",
            "hotel_index": 0,
            "nights": 2,
        }
        missing = await h.post({
            "session_id": "s-route",
            "hotel_select_nights": {**base, "artifact_id": "missing"},
        })
        assert missing.status_code == 404
        foreign_session = await h.post({
            "session_id": "unknown",
            "hotel_select_nights": base,
        })
        assert foreign_session.status_code == 404
        hotel = next(item for item in h.store.artifacts if item["id"] == "hotel-1")
        hotel["renderer"] = "itinerary"
        wrong_renderer = await h.post({
            "session_id": "s-route",
            "hotel_select_nights": base,
        })
        assert wrong_renderer.status_code == 409
        assert wrong_renderer.json()["error"]["code"] == "artifact_renderer_mismatch"
        hotel["renderer"] = "hotel-list"
        hotel["provenance"]["stage"] = "final"
        wrong_stage = await h.post({
            "session_id": "s-route",
            "hotel_select_nights": base,
        })
        assert wrong_stage.status_code == 422
        assert wrong_stage.json()["error"]["code"] == "hotel_select_nights_invalid"
        hotel["provenance"]["stage"] = "hotel_options"
        for nights in (0, -1, 6):
            invalid = await h.post({
                "session_id": "s-route",
                "hotel_select_nights": {**base, "nights": nights},
            })
            assert invalid.status_code == 422
        for start_night in (-1, 4):
            invalid_window = await h.post({
                "session_id": "s-route",
                "hotel_select_nights": {**base, "start_night": start_night},
            })
            assert invalid_window.status_code == 422
            assert invalid_window.json()["error"]["code"] == "hotel_select_nights_invalid"
        no_session = await h.post({"hotel_select_nights": base})
        assert no_session.status_code == 422
        assert h.store.artifacts == original
        assert h.store.rows == rows_before


@pytest.mark.asyncio
async def test_hotel_split_merge_end_to_end_updates_same_artifact_and_final_itinerary(
    route_harness,
    monkeypatch,
):
    calls: list[dict[str, Any]] = []
    _force_mock_hotel_tool(monkeypatch)

    async def fake_call_query(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        context: dict[str, Any],
        refresh: bool = False,
    ) -> ToolOutcome:
        calls.append(copy.deepcopy(args))
        keyword = str(args.get("keyword") or "")
        city = str(args.get("city") or "")
        price = 400 if keyword == "广州塔" else 500 if keyword == "越秀公园" else 350
        label = keyword or city
        return ToolOutcome(
            ToolStatus.OK,
            "酒店结果已展示",
            artifact=Artifact(
                id=f"query-{len(calls)}",
                renderer="hotel-list",
                title="查询结果",
                data={"hotels": [
                    {
                        "name": f"{label}酒店",
                        "area": city,
                        "price_cny_per_night": price,
                        "link": f"https://example.test/{len(calls)}-a",
                    },
                    {
                        "name": f"{args.get('checkin', '')}备选酒店",
                        "area": city,
                        "price_cny_per_night": price,
                        "link": f"https://example.test/{len(calls)}-b",
                    },
                ]},
                provenance={
                    "plugin": "flight-hotel-mock",
                    "tool": "search_hotels",
                    "demo": True,
                },
            ),
            extra={"summary": "酒店结果已展示"},
        )

    monkeypatch.setattr(RouteWorkflow, "_call_route_query", fake_call_query)

    async with route_harness() as h:
        _seed_staged(h.store)
        before = copy.deepcopy(h.store.artifacts[-1])
        resp = await h.post({
            "session_id": "s-route",
            "hotel_split": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "split_date": "2026-12-25",
            },
        })
        assert resp.status_code == 200, resp.text
        events = parse_sse(resp.text)
        artifacts = [data for event, data in events if event == "artifact"]
        assert len(artifacts) == 1
        updated = artifacts[0]
        assert updated["id"] == "hotel-1"
        assert updated["renderer"] == "hotel-list"
        assert updated["title"] == "选择酒店"
        assert updated["provenance"] == before["provenance"]
        assert [stay["stayKey"] for stay in updated["data"]["stays"]] == [
            "广州|2026-12-23|2026-12-25",
            "广州|2026-12-25|2026-12-28",
            "上海|2026-12-28|2026-12-29",
        ]
        assert updated["data"]["stays"][-1] == before["data"]["stays"][-1]
        assert updated["data"]["hotels"][-1]["name"] == "外滩酒店"
        assert updated["data"]["generated_at"] != before["data"]["generated_at"]
        assert any("已按拆分后的住宿段" in note for note in updated["data"]["notes"])
        assert [(call["city"], call["checkin"], call.get("keyword")) for call in calls] == [
            ("广州", "2026-12-23", "广州塔"),
            ("广州", "2026-12-25", "越秀公园"),
        ]
        assert all(call["city"] != "上海" for call in calls)
        assert h.llms[-1].calls == []
        assert not [data for event, data in events if event == "tool_call"]
        assert events[-1] == ("done", {"reason": "completed"})
        assert [
            row["content"] for row in h.store.rows if row["role"] == "user"
        ] == ["拆分住宿并更新酒店推荐"]
        assistant = [row["content"] for row in h.store.rows if row["role"] == "assistant"]
        assert len(assistant) == 1
        assert "2026-12-23 至 2026-12-25（2 晚）" in assistant[0]
        assert "2026-12-25 至 2026-12-28（3 晚）" in assistant[0]

        # Confirm one different hotel for each same-city segment, plus the
        # untouched Shanghai segment, and compose the final itinerary.
        h.script_agents(main=["已生成最终行程。"])
        choice_resp = await h.post({
            "session_id": "s-route",
            "hotel_choice": {
                "artifact_id": "hotel-1",
                "selections": [
                    {
                        "stay_key": "广州|2026-12-23|2026-12-25",
                        "hotel_index": 0,
                    },
                    {
                        "stay_key": "广州|2026-12-25|2026-12-28",
                        "hotel_index": 1,
                    },
                    {
                        "stay_key": "上海|2026-12-28|2026-12-29",
                        "hotel_index": 0,
                    },
                ],
            },
        })
        assert choice_resp.status_code == 200, choice_resp.text
        choice_events = parse_sse(choice_resp.text)
        final = next(
            data for event, data in choice_events
            if event == "artifact" and data["renderer"] == "itinerary"
        )
        assert final["provenance"]["stage"] == "final"
        assert final["title"].endswith("· 最终版")
        confirmed = final["data"]["hotels"]
        assert [row["stayKey"] for row in confirmed] == [
            "广州|2026-12-23|2026-12-25",
            "广州|2026-12-25|2026-12-28",
            "上海|2026-12-28|2026-12-29",
        ]
        assert [row["name"] for row in confirmed] == [
            "广州塔酒店",
            "2026-12-25备选酒店",
            "外滩酒店",
        ]
        assert [row["total_cny"] for row in confirmed] == [800, 1500, 300]
        assert final["data"]["total_cost_estimate"] == 2600
        stay_items = [
            (day["date"], item["name"])
            for day in final["data"]["days"]
            for item in day["items"]
            if item["type"] == "stay" and item["source"] == "confirmed:hotel"
        ]
        assert stay_items == [
            ("2026-12-23", "广州塔酒店"),
            ("2026-12-25", "2026-12-25备选酒店"),
            ("2026-12-28", "外滩酒店"),
        ]

        # Merge the later Guangzhou segment into its preceding segment.
        call_count_before_merge = len(calls)
        merge_resp = await h.post({
            "session_id": "s-route",
            "hotel_merge": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-25|2026-12-28",
            },
        })
        assert merge_resp.status_code == 200, merge_resp.text
        merge_events = parse_sse(merge_resp.text)
        merged = next(data for event, data in merge_events if event == "artifact")
        assert merged["id"] == "hotel-1"
        assert [stay["stayKey"] for stay in merged["data"]["stays"]] == [
            "广州|2026-12-23|2026-12-28",
            "上海|2026-12-28|2026-12-29",
        ]
        assert merged["data"]["stays"][1] == before["data"]["stays"][-1]
        assert len(calls) == call_count_before_merge + 1
        assert calls[-1] == {
            "city": "广州",
            "checkin": "2026-12-23",
            "checkout": "2026-12-28",
            "keyword": "广州塔",
        }
        assert h.llms[-1].calls == []
        assert [row["content"] for row in h.store.rows if row["role"] == "user"][-1] == (
            "合并住宿段并更新酒店推荐"
        )
        assert "已合并住宿段并更新酒店推荐" in [
            data["delta"] for event, data in merge_events
            if event == "text_delta"
        ][0]
        assert merge_events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_hotel_split_falls_back_to_old_and_city_anchor_without_sharing(
    route_harness,
    monkeypatch,
):
    calls: list[dict[str, Any]] = []
    _force_mock_hotel_tool(monkeypatch)

    async def fake_call_query(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        context: dict[str, Any],
        refresh: bool = False,
    ) -> ToolOutcome:
        calls.append(copy.deepcopy(args))
        return ToolOutcome(
            ToolStatus.OK,
            "ok",
            artifact=Artifact(
                id=f"q-{len(calls)}",
                renderer="hotel-list",
                title="酒店",
                data={"hotels": [{
                    "name": f"{args.get('keyword') or args['city']}酒店",
                    "price_cny_per_night": 300,
                }]},
                provenance={"plugin": "flight-hotel-mock"},
            ),
        )

    monkeypatch.setattr(RouteWorkflow, "_call_route_query", fake_call_query)
    async with route_harness() as h:
        _seed_staged(h.store)
        draft = next(item for item in h.store.artifacts if item["id"] == "draft-1")
        draft["data"]["days"] = [
            {
                "day_index": 1,
                "city": "广州",
                "date": "2026-12-23",
                "theme": "交通",
                "items": [{"type": "transport", "name": "地铁"}],
            },
            {
                "day_index": 2,
                "city": "广州",
                "date": "2026-12-25",
                "theme": "休息",
                "items": [{"type": "stay", "name": "酒店"}],
            },
            {
                "day_index": 3,
                "city": "广州",
                "date": "2026-12-29",
                "theme": "城市",
                "items": [{"type": "poi", "name": "城市级景点"}],
            },
        ]
        hotel = next(item for item in h.store.artifacts if item["id"] == "hotel-1")
        hotel["data"]["stays"] = [
            _stay(
                "广州",
                "2026-12-23",
                "2026-12-28",
                anchor="原段锚点",
            ),
            _stay(
                "广州",
                "2026-12-28",
                "2026-12-29",
                anchor="",
            ),
        ]
        hotel["data"]["hotels"] = [
            hotel_row
            for stay in hotel["data"]["stays"]
            for hotel_row in stay["hotels"]
        ]

        resp = await h.post({
            "session_id": "s-route",
            "hotel_split": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "split_date": "2026-12-25",
            },
        })
        assert resp.status_code == 200, resp.text
        assert [(call["checkin"], call.get("keyword")) for call in calls] == [
            ("2026-12-23", "原段锚点"),
            ("2026-12-25", "城市级景点"),
        ]
        assert len({call.get("keyword") for call in calls}) == 2


@pytest.mark.asyncio
async def test_hotel_split_auth_failure_still_updates_segment_states_without_retrying(
    route_harness,
    monkeypatch,
):
    calls: list[dict[str, Any]] = []
    _force_mock_hotel_tool(monkeypatch)

    async def needs_auth(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        context: dict[str, Any],
        refresh: bool = False,
    ) -> ToolOutcome:
        calls.append(copy.deepcopy(args))
        return ToolOutcome(
            ToolStatus.NEEDS_AUTH,
            "需要先连接授权",
            extra={"summary": "需要先连接授权"},
        )

    monkeypatch.setattr(RouteWorkflow, "_call_route_query", needs_auth)
    async with route_harness() as h:
        _seed_staged(h.store)
        resp = await h.post({
            "session_id": "s-route",
            "hotel_split": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "split_date": "2026-12-25",
            },
        })

        assert resp.status_code == 200
        events = parse_sse(resp.text)
        artifact = next(data for event, data in events if event == "artifact")
        split_records = artifact["data"]["stays"][:2]
        assert [record["status"] for record in split_records] == ["auth", "auth"]
        assert [record["hotels"] for record in split_records] == [[], []]
        assert all(record["message"] == "需要先连接授权" for record in split_records)
        assert artifact["data"]["stays"][-1] == _five_night_stays()[-1]
        assert len(calls) == 1
        delta = next(
            data["delta"] for event, data in events if event == "text_delta"
        )
        assert "需要先连接授权" in delta
        assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_hotel_stay_action_error_matrix_has_no_side_effects(
    route_harness,
    monkeypatch,
):
    async with route_harness() as h:
        _seed_staged(h.store)
        original = copy.deepcopy(h.store.artifacts)
        rows_before = copy.deepcopy(h.store.rows)

        async def expect(body, status, code):
            response = await h.post(body)
            assert response.status_code == status, response.text
            if status >= 400:
                assert response.json()["error"]["code"] == code

        await expect({
            "session_id": "s-route",
            "hotel_merge": {"artifact_id": "missing", "stay_key": "k"},
        }, 404, "not_found")
        await expect({
            "session_id": "unknown",
            "hotel_merge": {"artifact_id": "hotel-1", "stay_key": "k"},
        }, 404, "not_found")

        hotel = next(item for item in h.store.artifacts if item["id"] == "hotel-1")
        original_renderer = hotel["renderer"]
        hotel["renderer"] = "itinerary"
        await expect({
            "session_id": "s-route",
            "hotel_split": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "split_date": "2026-12-25",
            },
        }, 409, "artifact_renderer_mismatch")
        hotel["renderer"] = original_renderer

        original_stage = hotel["provenance"]["stage"]
        hotel["provenance"]["stage"] = "final"
        await expect({
            "session_id": "s-route",
            "hotel_merge": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
            },
        }, 422, "hotel_merge_invalid")
        hotel["provenance"]["stage"] = original_stage

        for split_date in ("bad", "2026-12-23", "2026-12-28"):
            await expect({
                "session_id": "s-route",
                "hotel_split": {
                    "artifact_id": "hotel-1",
                    "stay_key": "广州|2026-12-23|2026-12-28",
                    "split_date": split_date,
                },
            }, 422, "hotel_split_invalid")
        await expect({
            "session_id": "s-route",
            "hotel_split": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
                "split_date": "2026-12-25",
            },
            "hotel_merge": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
            },
        }, 422, "validation_error")

        async def no_hotel_tools(self, mount: str, user_id: str | None = None):
            return []

        monkeypatch.setattr(AgentRunner, "_mount_entries", no_hotel_tools)
        await expect({
            "session_id": "s-route",
            "hotel_merge": {
                "artifact_id": "hotel-1",
                "stay_key": "广州|2026-12-23|2026-12-28",
            },
        }, 422, "hotel_merge_invalid")

        assert h.store.artifacts == original
        assert h.store.rows == rows_before
        assert all(llm.calls == [] for llm in h.llms)

