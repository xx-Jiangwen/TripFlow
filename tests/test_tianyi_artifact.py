"""Backend Tianyi normalization, content keys, compact summaries and locks."""

from __future__ import annotations

import copy
import json

import pytest

from src.agent.provenance import constraints_fingerprint
from src.agent.store import MySQLConversationStore
from src.agent.builtin_tools import artifact_get
from src.agent.tianyi_artifact import (
    compact_tianyi_content,
    tianyi_content_key,
    tianyi_flight_rows,
    tianyi_hotel_rows,
)
from src.plugin_host.outcome import Artifact, ToolStatus


def _flight_artifact(*, artifact_id: str = "flight-a", price: int = 520,
                     page: int = 1, url: str = "https://example.test/flight",
                     itinerary_count: int = 1,
                     business_price: int | None = None,
                     business_ticket_price: int | None = None) -> Artifact:
    itineraries = []
    for index in range(itinerary_count):
        prices = [{
            "cabinName": "经济舱",
            "totalSalePrice": price + index * 10,
        }]
        if business_price is not None or business_ticket_price is not None:
            business: dict[str, object] = {"cabinName": "公务舱"}
            if business_price is not None:
                business["totalSalePrice"] = business_price + index * 10
            if business_ticket_price is not None:
                business["totalTicketPrice"] = business_ticket_price + index * 10
            prices.append(business)
        itineraries.append({
            "minPrice": price + index * 10,
            "detailUrl": f"{url}/{index}",
            "flightSegments": [{
                "duration": 130,
                "flightList": [{
                    "carrierCode": "HO",
                    "flightNo": str(1854 + index),
                    "takeoffTime": "2026-12-11 06:55",
                    "arriveTime": "2026-12-11 09:05:00",
                    "depAirportName": "白云",
                    "depTerminal": "T3",
                    "arrAirportName": "虹桥",
                    "arrTerminal": "T2",
                }],
            }],
            "priceList": prices,
        })
    return Artifact(
        id=artifact_id,
        renderer="markdown",
        title="天翼出行 · 查机票",
        provenance={"plugin": "tianyi-travel", "tool": "check_flight"},
        data={
            "code": 200,
            "page": page,
            "data": {
                "ai_flightDate": "2026-12-11",
                "carrierInfos": [{"carrierCode": "HO", "carrierShortName": "吉祥航空"}],
                "tripList": [{"flightItineraryList": itineraries}],
            },
        },
    )


def _hotel_artifact(*, artifact_id: str = "hotel-a", price: int = 520) -> Artifact:
    return Artifact(
        id=artifact_id,
        renderer="markdown",
        title="天翼出行 · 查酒店",
        provenance={"plugin": "tianyi-travel", "tool": "check_hotel"},
        data={
            "data": {
                "hotelList": [{
                    "hotelName": "测试酒店",
                    "busiZoneName": "虹桥枢纽",
                    "score": 4.8,
                    "star": 4,
                    "memberLowestRoomPrice": price,
                    "coverImage": "https://example.test/hotel.jpg",
                    "summary": "近会展中心",
                    "tagList": ["免费停车", "含早餐"],
                }],
            },
        },
    )


def test_tianyi_normalizer_matches_frontend_row_shape_and_order():
    artifact = _flight_artifact(itinerary_count=2)

    rows = tianyi_flight_rows(artifact)

    assert rows[0] == {
        "airline": "吉祥航空 HO1854",
        "depart": "06:55",
        "arrive": "09:05",
        "duration_min": 130,
        "price_cny": 520,
        "origin": "白云T3",
        "dest": "虹桥T2",
        "date": "2026-12-11",
        "link": "https://example.test/flight/0",
    }
    assert rows[1]["airline"] == "吉祥航空 HO1855"
    assert rows[1]["price_cny"] == 530

    hotel = _hotel_artifact()
    assert tianyi_hotel_rows(hotel) == [{
        "name": "测试酒店",
        "area": "虹桥枢纽",
        "summary": "近会展中心",
        "tags": ["免费停车", "含早餐"],
        "rating": 4.8,
        "price_cny_per_night": 520,
        "star": 4,
        "image": "https://example.test/hotel.jpg",
    }]


def test_tianyi_flight_rows_read_business_price_from_sale_then_ticket_price():
    sale = tianyi_flight_rows(_flight_artifact(
        business_price=2400, business_ticket_price=2600,
    ))
    assert sale[0]["price_cny"] == 520
    assert sale[0]["business_price_cny"] == 2400

    ticket = tianyi_flight_rows(_flight_artifact(business_ticket_price=2600))
    assert ticket[0]["price_cny"] == 520
    assert ticket[0]["business_price_cny"] == 2600

    economy_only = tianyi_flight_rows(_flight_artifact())
    assert "business_price_cny" not in economy_only[0]


def test_content_key_ignores_provider_labels_but_changes_with_content():
    first = _flight_artifact(page=1, url="https://example.test/one")
    same_rows = _flight_artifact(
        artifact_id="flight-b", page=7, url="https://mirror.example.test/two",
    )
    changed_price = _flight_artifact(artifact_id="flight-c", price=620)

    assert tianyi_content_key(first) == tianyi_content_key(same_rows)
    assert tianyi_content_key(first) != tianyi_content_key(changed_price)
    assert tianyi_content_key(_hotel_artifact()) == tianyi_content_key(
        _hotel_artifact(artifact_id="hotel-b"),
    )
    assert tianyi_content_key(_hotel_artifact()) != tianyi_content_key(
        _hotel_artifact(price=720),
    )
    assert tianyi_content_key(first) == tianyi_content_key(
        _flight_artifact(business_price=2400),
    )
    assert tianyi_content_key(first) == tianyi_content_key(
        _flight_artifact(business_price=3000),
    )


def test_compact_tianyi_content_lists_rows_and_keeps_raw_artifact():
    artifact = _flight_artifact(itinerary_count=2)
    raw_before = copy.deepcopy(artifact.data)

    content = compact_tianyi_content(artifact)

    assert content is not None
    assert "原始数据已保存在结果卡片中" in content
    assert "共 2 条" in content
    assert "HO1854" in content and "吉祥航空" in content
    assert "06:55" in content and "09:05" in content
    assert "白云T3" in content and "虹桥T2" in content
    assert "2小时10分" in content
    assert "经济舱 ¥520" in content and "经济舱 ¥530" in content
    assert content.count("本次结果未提供公务舱价格") == 1
    assert "公务舱 ¥" not in content
    assert "tripList" not in content
    assert artifact.data == raw_before

    hotel_content = compact_tianyi_content(_hotel_artifact())
    assert hotel_content is not None
    assert "测试酒店" in hotel_content
    assert "虹桥枢纽" in hotel_content
    assert "评分 4.8" in hotel_content
    assert "¥520/晚" in hotel_content
    assert "原始数据已保存在结果卡片中" in hotel_content


def test_compact_tianyi_content_prints_business_price_when_present():
    artifact = _flight_artifact(
        itinerary_count=2, business_price=2400,
    )

    content = compact_tianyi_content(artifact)

    assert content is not None
    assert "经济舱 ¥520 | 公务舱 ¥2400" in content
    assert "经济舱 ¥530 | 公务舱 ¥2410" in content
    assert "本次结果未提供公务舱价格" not in content


def _artifact_getter(artifact: Artifact, *, stale: bool = False):
    async def get(_user_id: str, _conversation_id: str, artifact_id: str):
        if artifact_id != artifact.id:
            raise KeyError(artifact_id)
        return {
            "id": artifact.id,
            "renderer": artifact.renderer,
            "title": artifact.title,
            "data": artifact.data,
            "provenance": artifact.provenance,
            "stale": stale,
        }

    return get


@pytest.mark.asyncio
async def test_artifact_get_returns_complete_normalized_tianyi_rows():
    artifact = _flight_artifact(
        itinerary_count=6, business_price=2400,
    )

    outcome = await artifact_get(
        artifact.id,
        user_id="u",
        conversation_id="c",
        getter=_artifact_getter(artifact, stale=True),
        max_chars=100,
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.content.startswith("警告：该结果卡片基于旧需求")
    assert f"artifact_id={artifact.id} renderer=markdown" in outcome.content
    assert "完整航班列表（共 6 条，列表完整未截断）" in outcome.content
    assert "tripList" not in outcome.content
    assert "摘录已截断" not in outcome.content
    rows = json.loads(outcome.content.splitlines()[-1])
    assert len(rows) == 6
    assert [row["airline"] for row in rows] == [
        f"吉祥航空 HO{1854 + index}" for index in range(6)
    ]
    assert rows[0]["business_price_cny"] == 2400

    hotel = _hotel_artifact()
    hotel_outcome = await artifact_get(
        hotel.id,
        user_id="u",
        conversation_id="c",
        getter=_artifact_getter(hotel),
        max_chars=20,
    )
    assert "完整酒店列表（共 1 条，列表完整未截断）" in hotel_outcome.content
    assert json.loads(hotel_outcome.content.splitlines()[-1])[0]["name"] == "测试酒店"


@pytest.mark.asyncio
async def test_artifact_get_non_tianyi_still_returns_truncated_excerpt():
    artifact = Artifact(
        id="poi-card",
        renderer="poi-list",
        title="东京地点",
        data={"pois": [{"name": "浅草寺", "payload": "x" * 2000}]},
        provenance={"plugin": "poi-search", "tool": "search_pois"},
    )

    outcome = await artifact_get(
        artifact.id,
        user_id="u",
        conversation_id="c",
        getter=_artifact_getter(artifact),
        max_chars=200,
    )

    assert "数据摘录（上限 200 字符）" in outcome.content
    assert "摘录已截断" in outcome.content
    assert "完整航班列表" not in outcome.content


@pytest.mark.asyncio
async def test_lock_tianyi_flight_uses_frontend_row_index(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "tianyi-lock-owner"
    turn = await store.begin_turn(user, None, "查成都到北京的航班")
    current = await store.current_context(user, turn.conversation_id)
    artifact = _flight_artifact(itinerary_count=2)
    artifact.provenance = {
        **artifact.provenance,
        "constraints": constraints_fingerprint("markdown", current["travel_state"]),
    }
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "flight-call", artifact,
    )

    locked = await store.lock_artifact(user, turn.conversation_id, artifact.id, 1)

    assert locked["kind"] == "flight"
    assert locked["name"] == "吉祥航空 HO1855"
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT travel_state FROM trips WHERE trip_id=%s AND user_id=%s",
                (locked["trip_id"], user),
            )
            row = await cur.fetchone()
        await conn.commit()
    state = (
        json.loads(row["travel_state"])
        if isinstance(row["travel_state"], str) else row["travel_state"]
    )
    entry = state["locked_items"][0]
    assert entry["kind"] == "flight"
    assert entry["name"] == "吉祥航空 HO1855"
    assert entry["detail"]["artifact_id"] == artifact.id
    assert entry["detail"]["item_index"] == 1
    assert entry["detail"]["dataClass"] == "real"
    assert entry["detail"]["depart"] == "06:55"
    assert entry["detail"]["arrive"] == "09:05"
    assert entry["detail"]["price_cny"] == 530


@pytest.mark.asyncio
async def test_lock_tianyi_hotel_uses_normalized_row_index(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "tianyi-lock-hotel"
    turn = await store.begin_turn(user, None, "查酒店")
    current = await store.current_context(user, turn.conversation_id)
    artifact = _hotel_artifact()
    artifact.provenance = {
        **artifact.provenance,
        "constraints": constraints_fingerprint("markdown", current["travel_state"]),
    }
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "hotel-call", artifact,
    )

    locked = await store.lock_artifact(user, turn.conversation_id, artifact.id, 0)

    assert locked["kind"] == "hotel"
    assert locked["name"] == "测试酒店"
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT travel_state FROM trips WHERE trip_id=%s AND user_id=%s",
                (locked["trip_id"], user),
            )
            row = await cur.fetchone()
        await conn.commit()
    state = (
        json.loads(row["travel_state"])
        if isinstance(row["travel_state"], str) else row["travel_state"]
    )
    detail = state["locked_items"][0]["detail"]
    assert detail["artifact_id"] == artifact.id
    assert detail["item_index"] == 0
    assert detail["area"] == "虹桥枢纽"
    assert detail["price_cny_per_night"] == 520
