from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.route_plan import RouteDraft, build_candidates, query_plan
from src.agent.route_tools import (
    TIANYI_FLIGHT,
    TIANYI_HOTEL,
    TIANYI_TRAIN,
    flight_args,
    flight_rows,
    hotel_args,
    hotel_rows,
    train_args,
    tianyi_train_rows,
)
from src.agent.subagents import DELEGATE_SPECS
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus
from tests.agent_fakes import ScriptedLLM
from tests.route_replay import ReplayHost, ReplayMiss


def _flight_outcome(origin: str, dest: str, travel_date: str, price: int) -> ToolOutcome:
    artifact = Artifact(
        id=f"flight-{origin}-{dest}-{travel_date}",
        renderer="markdown",
        title="天翼出行 · 查机票",
        provenance={"plugin": "tianyi-travel", "tool": "check_flight", "demo": False},
        data={
            "code": 200,
            "data": {
                "ai_flightDate": travel_date,
                "carrierInfos": [{
                    "carrierCode": "CA",
                    "carrierShortName": "国航",
                }],
                "tripList": [{
                    "flightItineraryList": [{
                        "minPrice": price,
                        "detailUrl": f"https://example.test/flight/{origin}/{dest}",
                        "flightSegments": [{
                            "duration": 130,
                            "flightList": [{
                                "carrierCode": "CA",
                                "flightNo": "100",
                                "takeoffTime": f"{travel_date} 08:00",
                                "arriveTime": f"{travel_date} 10:10",
                                "depAirportName": origin,
                                "depTerminal": "T1",
                                "arrAirportName": dest,
                                "arrTerminal": "T2",
                            }],
                        }],
                        "priceList": [{
                            "cabinName": "经济舱",
                            "totalSalePrice": price,
                        }],
                    }],
                }],
            },
        },
    )
    return ToolOutcome(ToolStatus.OK, "[OK] 航班", artifact=artifact, duration_ms=12)


def _hotel_outcome(city: str, checkin: str, checkout: str, price: int) -> ToolOutcome:
    del checkin, checkout
    artifact = Artifact(
        id=f"hotel-{city}",
        renderer="markdown",
        title="天翼出行 · 查酒店",
        provenance={"plugin": "tianyi-travel", "tool": "check_hotel", "demo": False},
        data={
            "code": 200,
            "data": {
                "hotelList": [{
                    "hotelName": f"{city}测试酒店",
                    "memberLowestRoomPrice": price,
                    "detailUrl": f"https://example.test/hotel/{city}",
                    "score": 4.5,
                    "star": 4,
                    "busiZoneName": city,
                }],
            },
        },
    )
    return ToolOutcome(ToolStatus.OK, "[OK] 酒店", artifact=artifact, duration_ms=9)


def _write_lines(path: Path, records: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )


def _record(tool: str, args: dict, outcome: ToolOutcome) -> dict:
    artifact = outcome.artifact.to_event() if outcome.artifact is not None else None
    return {
        "tool": tool,
        "args": args,
        "status": outcome.status.value,
        "error_code": outcome.error_code,
        "content": outcome.content,
        "artifact": artifact,
        "duration_ms": outcome.duration_ms,
        "captured_at": "2026-12-21T08:00:00+00:00",
    }


@pytest.mark.asyncio
async def test_replay_is_canonical_and_missing_key_is_an_error(tmp_path):
    path = tmp_path / "capture.jsonl"
    args = {
        "ori_cityname": "成都",
        "des_cityname": "北京",
        "date": "2099-01-01",
        "orderField": "amount",
    }
    _write_lines(path, [
        _record(TIANYI_FLIGHT, args, _flight_outcome("成都", "北京", "2099-01-01", 680)),
    ])
    replay = ReplayHost(path)

    reordered = {
        "orderField": "amount",
        "date": "2099-01-01",
        "des_cityname": "北京",
        "ori_cityname": "成都",
    }
    outcome = await replay.call(TIANYI_FLIGHT, reordered, mount="transport")

    assert outcome.status is ToolStatus.OK
    assert outcome.duration_ms == 12
    assert outcome.artifact is not None
    assert outcome.artifact.data["code"] == 200
    with pytest.raises(ReplayMiss):
        await replay.call(
            TIANYI_FLIGHT,
            {**args, "date": "2099-01-02"},
            mount="transport",
        )
    assert len(replay.calls) == 2


@pytest.mark.asyncio
async def test_recorded_tianyi_artifacts_feed_all_three_row_extractors(tmp_path):
    path = tmp_path / "capture.jsonl"
    flight = _flight_outcome("成都", "北京", "2027-10-01", 680)
    hotel = _hotel_outcome("北京", "2027-10-01", "2027-10-04", 520)
    train_artifact = Artifact(
        id="train-成都-北京-2027-10-01",
        renderer="markdown",
        title="天翼出行 · 查火车票",
        provenance={"plugin": "tianyi-travel", "tool": "check_train", "demo": False},
        data={
            "code": 200,
            "data": {
                "trainList": [{
                    "trainCode": "G123",
                    "startStation": "成都东",
                    "endStation": "北京西",
                    "departTime": "2027-10-01 08:00",
                    "arrivalTime": "2027-10-01 16:00",
                    "duration": 480,
                    "minPrice": 553,
                    "detailUrl": "https://example.test/train/G123",
                }],
            },
        },
    )
    train = ToolOutcome(
        ToolStatus.OK,
        "[OK] 火车",
        artifact=train_artifact,
        duration_ms=14,
    )
    _write_lines(path, [
        _record(
            TIANYI_FLIGHT,
            {"ori_cityname": "成都", "des_cityname": "北京", "date": "2027-10-01"},
            flight,
        ),
        _record(
            TIANYI_HOTEL,
            {"cityname": "北京", "datein": "2027-10-01", "dateout": "2027-10-04"},
            hotel,
        ),
        _record(
            TIANYI_TRAIN,
            {"ori_cityname": "成都", "des_cityname": "北京", "date": "2027-10-01"},
            train,
        ),
    ])
    replay = ReplayHost(path)

    flight_replayed = await replay.call(
        TIANYI_FLIGHT,
        {"ori_cityname": "成都", "des_cityname": "北京", "date": "2027-10-01"},
    )
    hotel_replayed = await replay.call(
        TIANYI_HOTEL,
        {"cityname": "北京", "datein": "2027-10-01", "dateout": "2027-10-04"},
    )
    train_replayed = await replay.call(
        TIANYI_TRAIN,
        {"ori_cityname": "成都", "des_cityname": "北京", "date": "2027-10-01"},
    )

    flights = flight_rows(flight_replayed, TIANYI_FLIGHT)
    hotels = hotel_rows(hotel_replayed, TIANYI_HOTEL)
    trains = tianyi_train_rows(train_replayed.artifact)
    assert flights and flights[0]["price_cny"] == 680
    assert hotels and hotels[0]["price_cny_per_night"] == 520
    assert trains == [{
        "carrier": "G123",
        "dep_place": "成都东",
        "arr_place": "北京西",
        "dep_time": "08:00",
        "arr_time": "16:00",
        "price_cny": 553,
        "duration_min": 480,
        "url": "https://example.test/train/G123",
    }]


@pytest.mark.asyncio
async def test_route_planner_key_case_runs_entirely_from_recording(tmp_path):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        days_total=10,
        start_date=date(2027, 10, 1),
            preferences="经典景点",
        days_per_city=[3, 3, 4],
        party_confirmed=True,
    )
    plan = query_plan(build_candidates(draft))
    records: list[dict] = []
    for origin, dest, travel_date in plan.flights:
        args = flight_args(
            TIANYI_FLIGHT,
            {"origin": origin, "dest": dest, "date": travel_date},
        )
        price = 300 + 10 * (len(origin) + len(dest))
        records.append(_record(
            TIANYI_FLIGHT,
            args,
            _flight_outcome(origin, dest, travel_date, price),
        ))
    for city, checkin, checkout in plan.hotels:
        args = hotel_args(
            TIANYI_HOTEL,
            {"city": city, "checkin": checkin, "checkout": checkout},
        )
        price = {"北京": 500, "上海": 400, "广州": 300}[city]
        records.append(_record(
            TIANYI_HOTEL,
            args,
            _hotel_outcome(city, checkin, checkout, price),
        ))
    path = tmp_path / "capture.jsonl"
    _write_lines(path, records)
    replay = ReplayHost(path)
    runner = AgentRunner(ScriptedLLM([]), replay, AgentConfig())

    outcome, emitted = await runner._run_route_planner(
        DELEGATE_SPECS["route_planner"],
        {"request": "比较路线", "constraints": draft.model_dump(mode="json")},
        {
            "user_id": "offline-user",
            "conversation_id": "offline-conversation",
            "today": date(2027, 9, 30),
        },
        "route-parent",
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "route-compare"
    card = outcome.artifact.data
    assert len(card["routes"]) == 6
    assert all(route["complete"] is True for route in card["routes"])
    assert card["stats"]["flight_queries"] == 18
    assert card["stats"]["hotel_queries"] == 11
    assert len(replay.calls) == 29
    assert all(call[0] in {TIANYI_FLIGHT, TIANYI_HOTEL} for call in replay.calls)
    assert any(event == "artifact" for event, _ in emitted)
