"""Route-card action validation and deterministic host-side preparation."""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.errors import TripError

from ..route_itinerary import (
    itinerary_anchor_keywords,
    itinerary_hotel_stays,
    resolve_plan,
)
from .queries import route_rate_limit_message

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PartyEditAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    travelers: int = Field(ge=1, le=9)
    room_type: str = Field(min_length=1, max_length=20)

    @field_validator("room_type")
    @classmethod
    def _clean_room_type(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("房型不能为空")
        return cleaned

class RouteChoiceAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    route_index: int = Field(ge=0, le=20)

class AttractionConfirmAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)

class HotelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stay_key: str = Field(min_length=1, max_length=200)
    hotel_index: int = Field(ge=0, le=1000)

class HotelChoiceAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    selections: list[HotelSelection] = Field(default_factory=list, max_length=16)


class HotelSplitAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    stay_key: str = Field(min_length=1, max_length=200)
    split_date: str = Field(min_length=1, max_length=32)


class HotelSelectNightsAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    stay_key: str = Field(min_length=1, max_length=200)
    hotel_index: int = Field(ge=0, le=1000)
    nights: int = Field(ge=1, le=365)
    # Window bounds depend on the selected stay; the route validates them and
    # returns the domain error code instead of a generic schema error.
    start_night: int = 0


class HotelMergeAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    stay_key: str = Field(min_length=1, max_length=200)


class RouteRetryAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)

class ArtifactRendererMismatch(TripError):
    code = "artifact_renderer_mismatch"
    http_status = 409


class SaveItineraryInvalid(TripError):
    code = "save_itinerary_invalid"
    http_status = 422


class SaveItineraryPending(TripError):
    code = "confirm_pending"
    http_status = 409


class TripWorkspaceDisabled(TripError):
    code = "trip_workspace_disabled"
    http_status = 409


class SaveItineraryUnavailable(TripError):
    code = "save_itinerary_unavailable"
    http_status = 503


class PartyUpdateInvalid(TripError):
    code = "party_update_invalid"
    http_status = 422

class RouteChoiceInvalid(TripError):
    code = "route_choice_invalid"
    http_status = 422

class AttractionConfirmInvalid(TripError):
    code = "attraction_confirm_invalid"
    http_status = 422

class HotelChoiceInvalid(TripError):
    code = "hotel_choice_invalid"
    http_status = 422


class HotelSplitInvalid(TripError):
    code = "hotel_split_invalid"
    http_status = 422


class HotelSelectNightsInvalid(TripError):
    code = "hotel_select_nights_invalid"
    http_status = 422


class HotelMergeInvalid(TripError):
    code = "hotel_merge_invalid"
    http_status = 422


class RouteRetryInvalid(TripError):
    code = "route_retry_invalid"
    http_status = 422

def _agent_today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()

def _action_city(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city

def _prepare_route_choice(
    data: Any,
    route_index: int,
    today: date,
) -> dict[str, Any]:
    """Build deterministic multi-city planner constraints from a route card."""
    if not isinstance(data, dict):
        raise RouteChoiceInvalid("路线卡片数据不完整")
    request = data.get("request")
    routes = data.get("routes")
    if not isinstance(request, dict):
        raise RouteChoiceInvalid("路线卡片缺少行程参数")
    if not isinstance(routes, list) or not (0 <= route_index < len(routes)):
        raise RouteChoiceInvalid("所选路线方案不存在")
    route = routes[route_index]
    if not isinstance(route, dict):
        raise RouteChoiceInvalid("所选路线方案格式不正确")

    raw_destinations = request.get("destinations")
    if not isinstance(raw_destinations, list) or not raw_destinations:
        raise RouteChoiceInvalid("路线卡片缺少目的地列表")
    destinations: list[str] = []
    for raw_city in raw_destinations:
        city = _action_city(raw_city)
        if not city:
            raise RouteChoiceInvalid("路线卡片的目的地列表不合法")
        if city in destinations:
            raise RouteChoiceInvalid("路线卡片的目的地列表有重复城市")
        destinations.append(city)

    raw_order = route.get("order")
    if not isinstance(raw_order, list) or not raw_order:
        raise RouteChoiceInvalid("所选路线方案缺少游玩顺序")
    order: list[str] = []
    for raw_city in raw_order:
        city = _action_city(raw_city)
        if not city:
            raise RouteChoiceInvalid("所选路线方案的游玩顺序不合法")
        if city in order:
            raise RouteChoiceInvalid("所选路线方案的游玩顺序有重复城市")
        order.append(city)
    if set(order) != set(destinations) or len(order) != len(destinations):
        raise RouteChoiceInvalid("所选路线方案的游玩顺序与目的地不一致")

    raw_days = request.get("days_per_city")
    days_by_city: dict[str, int] = {}
    if isinstance(raw_days, dict):
        for raw_city, raw_value in raw_days.items():
            city = _action_city(raw_city)
            if not city:
                raise RouteChoiceInvalid("路线卡片的每城天数不合法")
            if type(raw_value) is not int or raw_value < 1:
                raise RouteChoiceInvalid(f"每城天数必须是正整数（{city}）")
            if city in days_by_city:
                raise RouteChoiceInvalid(f"每城天数有重复城市：{city}")
            days_by_city[city] = raw_value
    elif isinstance(raw_days, list):
        if len(raw_days) != len(destinations):
            raise RouteChoiceInvalid("路线卡片的每城天数与目的地数量不一致")
        for city, raw_value in zip(destinations, raw_days, strict=True):
            if type(raw_value) is not int or raw_value < 1:
                raise RouteChoiceInvalid(f"每城天数必须是正整数（{city}）")
            days_by_city[city] = raw_value
    else:
        raise RouteChoiceInvalid("路线卡片缺少每城天数")
    if set(days_by_city) != set(destinations) or set(days_by_city) != set(order):
        raise RouteChoiceInvalid("路线卡片的每城天数与路线不匹配")

    raw_start = request.get("start_date")
    if not isinstance(raw_start, str) or not raw_start.strip():
        raise RouteChoiceInvalid("路线卡片缺少出发日期")
    try:
        start = date.fromisoformat(raw_start.strip())
    except ValueError:
        raise RouteChoiceInvalid("路线卡片的出发日期格式不正确") from None
    raw_total = request.get("days_total")
    if type(raw_total) is not int or raw_total < 1:
        raise RouteChoiceInvalid("路线卡片的总天数不合法")
    end = (start + timedelta(days=raw_total - 1)).isoformat()

    raw_travelers = request.get("travelers")
    travelers = 1 if raw_travelers is None else raw_travelers
    raw_return = request.get("return_to_origin", True)
    if raw_return is None:
        raw_return = True
    preferences = request.get("preferences")
    if preferences is not None and not isinstance(preferences, str):
        raise RouteChoiceInvalid("路线卡片的偏好格式不正确")
    origin = request.get("origin")
    if origin is not None and not isinstance(origin, str):
        raise RouteChoiceInvalid("路线卡片的出发地格式不正确")
    room_type = request.get("room_type")
    if not isinstance(room_type, str) or not room_type.strip():
        room_type = "大床房"
    room_type = room_type.strip()[:20]

    constraints: dict[str, Any] = {
        "origin": _action_city(origin) or None,
        "destinations": list(destinations),
        "order": list(order),
        "start_date": start.isoformat(),
        "end_date": end,
        "days_total": raw_total,
        "days_per_city": {city: days_by_city[city] for city in order},
        "preferences": preferences.strip() if isinstance(preferences, str) and preferences.strip() else None,
        "travelers": travelers,
        "party_confirmed": request.get("party_confirmed") is True,
        "return_to_origin": raw_return,
    }
    plan, errors = resolve_plan(constraints, None, today)
    if plan is None or errors:
        raise RouteChoiceInvalid(
            "所选路线方案无法生成行程：" + "；".join(errors or ["约束不完整"]),
        )
    message = f"选择方案：{'→'.join(order)}，生成景点分配"
    city_days = "、".join(f"{city} {days_by_city[city]} 天" for city in order)
    request_text = (
        f"按已确认路线生成景点分配：{'→'.join(order)}，"
        f"{start.isoformat()} 至 {end}，共 {raw_total} 天"
        f"（每城天数 {city_days}），{travelers} 人。"
    )
    call = {
        "id": f"host_route_choice_{uuid.uuid4().hex[:12]}",
        "name": "delegate_attraction_planner",
        "arguments": json.dumps(
            {"request": request_text, "constraints": constraints},
            ensure_ascii=False,
        ),
    }
    return {
        "constraints": constraints,
        "order": order,
        "destinations": destinations,
        "days_by_city": days_by_city,
        "message": message,
        "call": call,
        "room_type": room_type,
        "party_confirmed": request.get("party_confirmed") is True,
    }

def _clean_city(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _validated_hotel_stays(
    data: Any,
    error_type: type[TripError],
) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise error_type("酒店选择卡片数据不完整")
    raw_stays = data.get("stays")
    if not isinstance(raw_stays, list) or not raw_stays:
        raise error_type("酒店选择卡片缺少住宿分组")

    records: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for raw in raw_stays:
        if not isinstance(raw, dict):
            raise error_type("酒店选择卡片的住宿分组格式不正确")
        raw_city = str(raw.get("city") or "").strip()
        city = _clean_city(raw_city)
        checkin = raw.get("checkin")
        checkout = raw.get("checkout")
        checkin_date = _parse_iso_date(checkin)
        checkout_date = _parse_iso_date(checkout)
        if not city or checkin_date is None or checkout_date is None:
            raise error_type("酒店选择卡片的住宿城市或日期不合法")
        if checkout_date <= checkin_date:
            raise error_type("酒店选择卡片的退房日期必须晚于入住日期")
        actual_nights = (checkout_date - checkin_date).days
        raw_nights = raw.get("nights")
        if raw_nights is None:
            nights = actual_nights
        elif type(raw_nights) is not int or raw_nights != actual_nights:
            raise error_type("酒店选择卡片的住宿晚数与日期不一致")
        else:
            nights = raw_nights
        key_value = raw.get("stayKey")
        if not isinstance(key_value, str) or not key_value.strip():
            raise error_type("酒店选择卡片的住宿段标识不完整")
        key = key_value.strip()
        parts = key.split("|")
        if (
            len(parts) != 3
            or parts[0] not in {raw_city, city}
            or parts[1] != checkin
            or parts[2] != checkout
        ):
            raise error_type("酒店选择卡片的住宿段标识与日期不一致")
        if key in seen_keys:
            raise error_type("酒店选择卡片存在重复的住宿段标识")
        seen_keys.add(key)
        records.append({
            "raw": copy.deepcopy(raw),
            "city": city,
            "checkin": checkin,
            "checkout": checkout,
            "checkin_date": checkin_date,
            "checkout_date": checkout_date,
            "nights": nights,
            "key": key,
        })

    by_city: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_city.setdefault(record["city"], []).append(record)
    for city_records in by_city.values():
        if len(city_records) > 4:
            raise error_type("每个城市最多拆分 4 段住宿")
        ordered = sorted(
            city_records,
            key=lambda item: (item["checkin_date"], item["checkout_date"]),
        )
        for previous, current in zip(ordered, ordered[1:]):
            if previous["checkout_date"] != current["checkin_date"]:
                raise error_type("同城住宿段日期必须连续且不能重叠")
    return records


def _stay_fallback_anchors(
    records: list[dict[str, Any]],
    *,
    city: str,
    primary_keys: list[str],
) -> list[str]:
    ordered = [
        *(record for key in primary_keys for record in records if record["key"] == key),
        *(
            record for record in records
            if record["city"] == city and record["key"] not in primary_keys
        ),
    ]
    anchors: list[str] = []
    for record in ordered:
        anchor = record["raw"].get("anchor")
        if isinstance(anchor, str):
            cleaned = anchor.strip()[:40]
            if cleaned and cleaned not in anchors:
                anchors.append(cleaned)
    return anchors


def _hotel_stay_base(
    city: str,
    checkin: date,
    checkout: date,
) -> dict[str, Any]:
    checkin_text = checkin.isoformat()
    checkout_text = checkout.isoformat()
    return {
        "city": city,
        "checkin": checkin_text,
        "checkout": checkout_text,
        "nights": (checkout - checkin).days,
        "stayKey": f"{city}|{checkin_text}|{checkout_text}",
    }


def _prepare_hotel_split(
    data: Any,
    stay_key: str,
    split_date: str,
) -> dict[str, Any]:
    """Validate and deterministically split one hotel stay."""
    records = _validated_hotel_stays(data, HotelSplitInvalid)
    target_index = next(
        (index for index, record in enumerate(records) if record["key"] == stay_key),
        None,
    )
    if target_index is None:
        raise HotelSplitInvalid("所选住宿段不存在")
    target = records[target_index]
    same_city = [record for record in records if record["city"] == target["city"]]
    if len(same_city) >= 4:
        raise HotelSplitInvalid("每个城市最多拆分 4 段住宿")
    boundary = _parse_iso_date(split_date)
    if boundary is None:
        raise HotelSplitInvalid("拆分日期格式不正确")
    if not (target["checkin_date"] < boundary < target["checkout_date"]):
        raise HotelSplitInvalid(
            "拆分日期必须在入住和退房日期之间，且前后各至少住 1 晚",
        )
    left = _hotel_stay_base(target["city"], target["checkin_date"], boundary)
    right = _hotel_stay_base(target["city"], boundary, target["checkout_date"])
    existing_keys = {record["key"] for record in records if record["key"] != stay_key}
    if left["stayKey"] in existing_keys or right["stayKey"] in existing_keys:
        raise HotelSplitInvalid("拆分后的住宿段标识与现有住宿段重复")

    stays = [copy.deepcopy(record["raw"]) for record in records[:target_index]]
    stays.extend([copy.deepcopy(left), copy.deepcopy(right)])
    stays.extend(copy.deepcopy(record["raw"]) for record in records[target_index + 1:])
    return {
        "kind": "split",
        "city": target["city"],
        "stays": stays,
        "affected_stays": [left, right],
        "affected_keys": [left["stayKey"], right["stayKey"]],
        "source_keys": [target["key"]],
        "fallback_anchors": _stay_fallback_anchors(
            records,
            city=target["city"],
            primary_keys=[target["key"]],
        ),
    }


def _hotel_price_for_nights(
    value: Any,
    *,
    nights: int,
) -> int | float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value < 0
    ):
        return None
    total = float(value) * nights
    return int(total) if total.is_integer() else total


def _selected_hotel_stay(
    target: dict[str, Any],
    *,
    checkin: date,
    checkout: date,
    hotel_index: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a retained prefix whose hotel keeps a coherent price."""
    raw = target["raw"]
    hotels = raw.get("hotels")
    if not isinstance(hotels, list) or not 0 <= hotel_index < len(hotels):
        raise HotelSelectNightsInvalid("所选酒店不存在")
    chosen_raw = hotels[hotel_index]
    if not isinstance(chosen_raw, dict) or not str(chosen_raw.get("name") or "").strip():
        raise HotelSelectNightsInvalid("所选酒店信息不完整")
    nights = (checkout - checkin).days
    chosen = copy.deepcopy(chosen_raw)
    price_per_night = chosen.get("price_cny_per_night")
    if (
        isinstance(price_per_night, bool)
        or not isinstance(price_per_night, (int, float))
        or price_per_night <= 0
    ):
        original_total = chosen.get("total_cny")
        if (
            not isinstance(original_total, bool)
            and isinstance(original_total, (int, float))
            and original_total >= 0
            and target["nights"] > 0
        ):
            price_per_night = original_total / target["nights"]
            chosen["price_cny_per_night"] = (
                int(price_per_night)
                if float(price_per_night).is_integer()
                else price_per_night
            )
    total = _hotel_price_for_nights(price_per_night, nights=nights)
    if total is not None:
        chosen["total_cny"] = total
    else:
        chosen.pop("total_cny", None)
    left = _hotel_stay_base(target["city"], checkin, checkout)
    left.update({
        "status": "ok",
        "anchor": str(raw.get("anchor") or ""),
        "anchor_matched": bool(raw.get("anchor_matched")),
        "anchor_fallback": bool(raw.get("anchor_fallback")),
        "message": "",
        "hotels": [chosen],
        "selectedHotelIndex": 0,
    })
    if total is not None:
        left["price_cny_per_night"] = price_per_night
        left["total_cny"] = total
    return left, chosen


def _prepare_hotel_select_nights(
    data: Any,
    stay_key: str,
    hotel_index: int,
    nights: int,
    start_night: int = 0,
) -> dict[str, Any]:
    """Retain one chosen window and requery only the affected side(s)."""
    records = _validated_hotel_stays(data, HotelSelectNightsInvalid)
    target_index = next(
        (index for index, record in enumerate(records) if record["key"] == stay_key),
        None,
    )
    if target_index is None:
        raise HotelSelectNightsInvalid("所选住宿段不存在")
    target = records[target_index]
    if (
        type(nights) is not int
        or type(start_night) is not int
        or nights < 1
        or start_night < 0
        or start_night + nights > target["nights"]
    ):
        raise HotelSelectNightsInvalid(
            f"所选时间段必须在 {target['nights']} 晚的原住宿范围内，且至少住 1 晚",
        )
    if (
        type(hotel_index) is not int
        or hotel_index < 0
        or hotel_index >= len(target["raw"].get("hotels") or [])
    ):
        raise HotelSelectNightsInvalid("所选酒店不存在")
    if start_night == 0 and nights == target["nights"]:
        # Compatibility for old clients that still send a full-window action:
        # keep the complete candidate set and only record which one is selected.
        selected_full = copy.deepcopy(target["raw"])
        selected_full["selectedHotelIndex"] = hotel_index
        stays = [
            copy.deepcopy(record["raw"]) for record in records
        ]
        stays[target_index] = selected_full
        return {
            "kind": "select_nights",
            "city": target["city"],
            "stays": stays,
            "affected_stays": [],
            "affected_keys": [],
            "preserved_keys": [target["key"]],
            "selected_key": target["key"],
            "needs_query": False,
            "source_keys": [target["key"]],
            "fallback_anchors": _stay_fallback_anchors(
                records,
                city=target["city"],
                primary_keys=[target["key"]],
            ),
        }
    window_start = target["checkin_date"] + timedelta(days=start_night)
    window_end = window_start + timedelta(days=nights)
    has_left = window_start > target["checkin_date"]
    has_right = window_end < target["checkout_date"]
    pieces = 1 + int(has_left) + int(has_right)
    same_city = [record for record in records if record["city"] == target["city"]]
    if len(same_city) - 1 + pieces > 4:
        raise HotelSelectNightsInvalid("每个城市最多拆分 4 段住宿")

    selected, _ = _selected_hotel_stay(
        target,
        checkin=window_start,
        checkout=window_end,
        hotel_index=hotel_index,
    )
    left = (
        _hotel_stay_base(target["city"], target["checkin_date"], window_start)
        if has_left else None
    )
    right = (
        _hotel_stay_base(target["city"], window_end, target["checkout_date"])
        if has_right else None
    )
    affected = [stay for stay in (left, right) if stay is not None]
    new_stays = [
        stay for stay in (left, selected, right) if stay is not None
    ]
    existing_keys = {record["key"] for record in records if record["key"] != stay_key}
    if any(stay["stayKey"] in existing_keys for stay in new_stays):
        raise HotelSelectNightsInvalid("拆分后的住宿段标识与现有住宿段重复")

    stays = [copy.deepcopy(record["raw"]) for record in records[:target_index]]
    stays.extend(copy.deepcopy(new_stays))
    stays.extend(copy.deepcopy(record["raw"]) for record in records[target_index + 1:])
    return {
        "kind": "select_nights",
        "city": target["city"],
        "stays": stays,
        "affected_stays": affected,
        "affected_keys": [stay["stayKey"] for stay in affected],
        "preserved_keys": [selected["stayKey"]],
        "selected_key": selected["stayKey"],
        "needs_query": bool(affected),
        "source_keys": [target["key"]],
        "fallback_anchors": _stay_fallback_anchors(
            records,
            city=target["city"],
            primary_keys=[target["key"]],
        ),
    }


def _prepare_hotel_merge(data: Any, stay_key: str) -> dict[str, Any]:
    """Validate and merge a stay with its previous or next same-city stay."""
    records = _validated_hotel_stays(data, HotelMergeInvalid)
    target_index = next(
        (index for index, record in enumerate(records) if record["key"] == stay_key),
        None,
    )
    if target_index is None:
        raise HotelMergeInvalid("所选住宿段不存在")
    target = records[target_index]
    previous: tuple[int, dict[str, Any]] | None = None
    for index in range(target_index - 1, -1, -1):
        candidate = records[index]
        if (
            candidate["city"] == target["city"]
            and candidate["checkout_date"] == target["checkin_date"]
        ):
            previous = (index, candidate)
            break
    following: tuple[int, dict[str, Any]] | None = None
    if previous is None:
        for index in range(target_index + 1, len(records)):
            candidate = records[index]
            if (
                candidate["city"] == target["city"]
                and candidate["checkin_date"] == target["checkout_date"]
            ):
                following = (index, candidate)
                break
    if previous is not None:
        earlier_index, earlier = previous
        partner_index, later = target_index, target
    elif following is not None:
        earlier_index, earlier = target_index, target
        partner_index, later = following
    else:
        raise HotelMergeInvalid("该住宿段没有可合并的同城相邻住宿")

    merged = _hotel_stay_base(
        earlier["city"],
        earlier["checkin_date"],
        later["checkout_date"],
    )
    merged["nights"] = earlier["nights"] + later["nights"]
    if (
        merged["nights"] != (later["checkout_date"] - earlier["checkin_date"]).days
        or any(
            record["key"] == merged["stayKey"]
            and record["key"] not in {earlier["key"], later["key"]}
            for record in records
        )
    ):
        raise HotelMergeInvalid("合并后的住宿段标识重复或日期不连续")
    stays: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        if index == earlier_index:
            stays.append(copy.deepcopy(merged))
        elif index == partner_index:
            continue
        else:
            stays.append(copy.deepcopy(record["raw"]))
    return {
        "kind": "merge",
        "city": earlier["city"],
        "stays": stays,
        "affected_stays": [merged],
        "affected_keys": [merged["stayKey"]],
        "source_keys": [earlier["key"], later["key"]],
        "fallback_anchors": _stay_fallback_anchors(
            records,
            city=earlier["city"],
            primary_keys=[earlier["key"], later["key"]],
        ),
    }


def _merge_hotel_stay_results(
    data: Any,
    prepared: dict[str, Any],
    query_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Replace only affected stay records and refresh the flattened hotel list."""
    if not isinstance(data, dict) or not isinstance(prepared, dict):
        raise HotelSplitInvalid("酒店选择卡片数据不完整")
    kind = prepared.get("kind")
    error_type = {
        "merge": HotelMergeInvalid,
        "select_nights": HotelSelectNightsInvalid,
    }.get(kind, HotelSplitInvalid)
    affected_keys = [
        str(key) for key in (prepared.get("affected_keys") or []) if str(key)
    ]
    by_key = {
        str(record.get("stayKey") or ""): copy.deepcopy(record)
        for record in query_records
        if isinstance(record, dict) and record.get("stayKey")
    }
    if any(key not in by_key for key in affected_keys):
        raise error_type("酒店查询结果不完整，住宿方案未更新")

    stays: list[dict[str, Any]] = []
    for raw in prepared.get("stays") or []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("stayKey") or "")
        stays.append(
            by_key[key] if key in affected_keys else copy.deepcopy(raw),
        )
    out = copy.deepcopy(data)
    out["stays"] = stays
    out["hotels"] = [
        copy.deepcopy(hotel)
        for stay in stays
        for hotel in (stay.get("hotels") or [])
        if isinstance(hotel, dict)
    ]
    notes = out.get("notes")
    if not isinstance(notes, list):
        notes = []
        out["notes"] = notes
    if kind == "select_nights":
        if affected_keys:
            note = "已按所选时间段保留酒店，并重新推荐其余晚数的酒店，价格为参考价。"
        else:
            note = "已选择该酒店并保留整段住宿。"
    else:
        action = "拆分" if kind == "split" else "合并"
        note = f"已按{action}后的住宿段重新推荐酒店，价格为参考价。"
    if note not in notes:
        notes.append(note)
    out["generated_at"] = datetime.now(
        ZoneInfo("Asia/Shanghai"),
    ).isoformat(timespec="seconds")
    return out


def _valid_stay(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    city = _clean_city(raw.get("city"))
    checkin = raw.get("checkin")
    checkout = raw.get("checkout")
    nights = raw.get("nights")
    if not city or not isinstance(checkin, str) or not isinstance(checkout, str):
        return None
    if type(nights) is not int:
        try:
            nights = (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days
        except ValueError:
            return None
    if nights <= 0:
        return None
    return {
        "city": city,
        "checkin": checkin,
        "checkout": checkout,
        "nights": nights,
    }

def _prepare_attraction_confirm(artifact: dict[str, Any]) -> dict[str, Any]:
    provenance = artifact.get("provenance")
    if not isinstance(provenance, dict):
        provenance = {}
    if provenance.get("stage") != "attraction":
        raise AttractionConfirmInvalid("该行程卡片不是待确认的景点分配")
    data = artifact.get("data")
    if not isinstance(data, dict):
        raise AttractionConfirmInvalid("景点分配卡片数据不完整")
    stays: list[dict[str, Any]] = []
    raw_stays = provenance.get("stays")
    if isinstance(raw_stays, list):
        for raw in raw_stays:
            cleaned = _valid_stay(raw)
            if cleaned is not None:
                stays.append(cleaned)
    if not stays:
        fallback_return = provenance.get("return_to_origin", True)
        derived = itinerary_hotel_stays(
            data,
            return_to_origin=fallback_return if isinstance(fallback_return, bool) else True,
        )
        stays = [{
            "city": stay.city,
            "checkin": stay.checkin,
            "checkout": stay.checkout,
            "nights": stay.nights,
        } for stay in derived]
    if not stays:
        raise AttractionConfirmInvalid("景点分配中没有可推荐酒店的住宿日期")
    raw_anchors = provenance.get("anchors")
    anchors: dict[str, str] = {}
    if isinstance(raw_anchors, dict):
        for city, keyword in raw_anchors.items():
            city_clean = _clean_city(city)
            if city_clean and isinstance(keyword, str) and keyword.strip():
                anchors[city_clean] = keyword.strip()[:40]
    if not anchors:
        anchors = itinerary_anchor_keywords(data)
    constraints: dict[str, Any] = {
        "itinerary_artifact_id": artifact.get("id"),
        "stays": stays,
        "anchors": anchors,
    }
    route_artifact_id = provenance.get("route_artifact_id")
    if isinstance(route_artifact_id, str) and route_artifact_id.strip():
        constraints["route_artifact_id"] = route_artifact_id.strip()
    route_index = provenance.get("route_index")
    if isinstance(route_index, int) and not isinstance(route_index, bool):
        constraints["route_index"] = route_index
    call = _hotel_planner_call(constraints)
    return {
        "message": "确认景点分配，推荐酒店",
        "call": call,
        "constraints": constraints,
    }

def _hotel_planner_call(constraints: dict[str, Any]) -> dict[str, str]:
    stays = list(constraints.get("stays") or [])
    city_days = "、".join(f"{stay['city']} {stay['nights']} 晚" for stay in stays)
    call = {
        "id": f"host_attraction_confirm_{uuid.uuid4().hex[:12]}",
        "name": "delegate_hotel_planner",
        "arguments": json.dumps(
            {
                "request": f"按已确认景点分配推荐酒店：{city_days}",
                "constraints": constraints,
            },
            ensure_ascii=False,
        ),
    }
    return call

def _selection_field(value: Any, name: str) -> Any:
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)

def _resolve_hotel_choice(
    data: Any,
    selections: list[Any],
) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise HotelChoiceInvalid("酒店选择卡片数据不完整")
    raw_stays = data.get("stays")
    if not isinstance(raw_stays, list) or not raw_stays:
        raise HotelChoiceInvalid("酒店选择卡片缺少住宿分组")
    grouped: dict[str, dict[str, Any]] = {}
    for raw in raw_stays:
        if not isinstance(raw, dict):
            continue
        city = _clean_city(raw.get("city"))
        checkin = str(raw.get("checkin") or "").strip()
        checkout = str(raw.get("checkout") or "").strip()
        if not city or not checkin or not checkout:
            raise HotelChoiceInvalid("酒店选择卡片的住宿日期不完整")
        key = str(
            raw.get("stayKey") or raw.get("stay_key") or f"{city}|{checkin}|{checkout}"
        ).strip()
        if key in grouped:
            raise HotelChoiceInvalid("酒店选择卡片存在重复的住宿分组")
        hotels = [
            hotel for hotel in (raw.get("hotels") or [])
            if isinstance(hotel, dict)
        ]
        nights = raw.get("nights")
        if type(nights) is not int:
            try:
                nights = (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days
            except ValueError:
                raise HotelChoiceInvalid("酒店选择卡片的住宿日期格式不正确") from None
        if nights <= 0:
            raise HotelChoiceInvalid("酒店选择卡片的住宿晚数不正确")
        grouped[key] = {
            "city": city,
            "checkin": checkin,
            "checkout": checkout,
            "nights": nights,
            "stayKey": key,
            "anchor": str(raw.get("anchor") or "").strip(),
            "hotels": hotels,
        }

    chosen: dict[str, int] = {}
    for selection in selections:
        key = str(_selection_field(selection, "stay_key") or "").strip()
        index = _selection_field(selection, "hotel_index")
        if not key or key not in grouped:
            raise HotelChoiceInvalid("所选酒店对应的住宿段不存在")
        if key in chosen:
            raise HotelChoiceInvalid("同一个住宿段只能选择一家酒店")
        if type(index) is not int or index < 0:
            raise HotelChoiceInvalid("所选酒店序号不合法")
        hotels = grouped[key]["hotels"]
        if not hotels:
            raise HotelChoiceInvalid("该住宿段没有可选酒店，不能指定选择")
        if index >= len(hotels):
            raise HotelChoiceInvalid("所选酒店不在候选列表中")
        chosen[key] = index

    selected: list[dict[str, Any]] = []
    for key, stay in grouped.items():
        hotels = stay["hotels"]
        if not hotels:
            continue
        if key not in chosen:
            raise HotelChoiceInvalid(
                f"请为{stay['city']} {stay['checkin']} 至 {stay['checkout']} "
                "的住宿选择一家酒店",
            )
        hotel = copy.deepcopy(hotels[chosen[key]])
        name = str(hotel.get("name") or "").strip()
        if not name:
            raise HotelChoiceInvalid("所选酒店缺少名称")
        anchor = stay["anchor"] or str(hotel.get("anchor") or "").strip()
        selected.append({
            "city": stay["city"],
            "checkin": stay["checkin"],
            "checkout": stay["checkout"],
            "nights": stay["nights"],
            "stayKey": key,
            "anchor": anchor,
            "hotel": hotel,
        })
    if not selected:
        raise HotelChoiceInvalid("没有可确认的酒店选择")
    return selected

def _itinerary_city_order(data: Any) -> list[str]:
    if not isinstance(data, dict):
        return []
    order: list[str] = []
    for raw in data.get("days") or []:
        if not isinstance(raw, dict):
            continue
        city = _clean_city(raw.get("city"))
        if city and (not order or order[-1] != city):
            order.append(city)
    return order

def _route_legs_for_order(
    route_data: Any,
    order: list[str],
    route_index: int | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(route_data, dict):
        return []
    routes = [
        route for route in (route_data.get("routes") or [])
        if isinstance(route, dict)
    ]
    chosen: dict[str, Any] | None = None
    if (
        type(route_index) is int
        and 0 <= route_index < len(routes)
        and list(routes[route_index].get("order") or []) == order
    ):
        chosen = routes[route_index]
    if chosen is None and order:
        chosen = next(
            (
                route for route in routes
                if list(route.get("order") or []) == order
            ),
            None,
        )
    if chosen is None and type(route_index) is int and 0 <= route_index < len(routes):
        chosen = routes[route_index]
    if chosen is None:
        return []
    return [
        copy.deepcopy(leg)
        for leg in (chosen.get("legs") or [])
        if isinstance(leg, dict)
    ]


def _retryable_route_legs(
    route_data: Any,
    route_index: int | None = None,
    order: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Return unique non-ok legs, scoped to one chosen route when provided."""
    if not isinstance(route_data, dict):
        return []
    routes = [
        route for route in (route_data.get("routes") or [])
        if isinstance(route, dict)
    ]
    if route_index is None:
        scoped = routes
    else:
        chosen = None
        if 0 <= route_index < len(routes):
            candidate = routes[route_index]
            if not order or list(candidate.get("order") or []) == order:
                chosen = candidate
        if chosen is None and order:
            chosen = next(
                (route for route in routes if list(route.get("order") or []) == order),
                None,
            )
        scoped = [chosen] if chosen is not None else []

    legs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for route in scoped:
        raw_missing = {
            str(key) for key in (route.get("missing") or []) if str(key)
        }
        for raw in route.get("legs") or []:
            if not isinstance(raw, dict):
                continue
            origin = _clean_city(raw.get("origin"))
            dest = _clean_city(raw.get("dest"))
            travel_date = str(raw.get("date") or "").strip()
            key = str(
                raw.get("key")
                or f"{origin}-{dest}-{travel_date}"
            )
            if not origin or not dest or not travel_date or key in seen:
                continue
            if str(raw.get("status") or "").lower() == "ok" and key not in raw_missing:
                continue
            seen.add(key)
            legs.append({
                "key": key,
                "origin": origin,
                "dest": dest,
                "date": travel_date,
                "mode": "train" if raw.get("mode") == "train" else "flight",
                "status": str(raw.get("status") or "missing").lower(),
                "message": str(raw.get("message") or ""),
            })
        for key in sorted(raw_missing - seen):
            travel_date = key[-10:]
            route_key = key[:-11]
            try:
                origin, dest = route_key.rsplit("-", 1)
                date.fromisoformat(travel_date)
            except ValueError:
                continue
            if not origin or not dest:
                continue
            seen.add(key)
            legs.append({
                "key": key,
                "origin": origin,
                "dest": dest,
                "date": travel_date,
                "mode": "flight",
                "status": "missing",
                "message": "缺失航段",
            })
    return legs


def _merge_route_retry_results(
    data: Any,
    results: dict[str, Any],
) -> dict[str, Any]:
    """Apply refreshed query results to a route card and rebuild its ranking."""
    if not isinstance(data, dict):
        raise RouteRetryInvalid("路线卡片数据不完整")
    out = copy.deepcopy(data)
    request = out.get("request")
    request = request if isinstance(request, dict) else {}
    raw_travelers = request.get("travelers")
    travelers = (
        raw_travelers
        if type(raw_travelers) is int and raw_travelers > 0
        else 1
    )
    routes = out.get("routes")
    if not isinstance(routes, list):
        raise RouteRetryInvalid("路线卡片缺少可重试的航段")
    normalized_results: dict[str, dict[str, Any]] = {}
    for key, raw in results.items():
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump(mode="json")
        if isinstance(raw, dict):
            normalized_results[str(key)] = raw
    touched = False
    for route in routes:
        if not isinstance(route, dict):
            continue
        legs = [leg for leg in (route.get("legs") or []) if isinstance(leg, dict)]
        existing_keys = {
            str(
                leg.get("key")
                or f"{leg.get('origin', '')}-{leg.get('dest', '')}-{leg.get('date', '')}"
            )
            for leg in legs
        }
        for key in (str(item) for item in (route.get("missing") or [])):
            if key in existing_keys or key not in normalized_results:
                continue
            travel_date = key[-10:]
            route_key = key[:-11]
            try:
                origin, dest = route_key.rsplit("-", 1)
                date.fromisoformat(travel_date)
            except ValueError:
                continue
            legs.append({
                "key": key,
                "origin": origin,
                "dest": dest,
                "date": travel_date,
                "mode": "flight",
                "status": "missing",
                "price_cny": None,
            })
            existing_keys.add(key)
        if legs:
            route["legs"] = legs
        route_touched = False
        for leg in legs:
            key = str(
                leg.get("key")
                or f"{leg.get('origin', '')}-{leg.get('dest', '')}-{leg.get('date', '')}"
            )
            result = normalized_results.get(key)
            if result is None:
                continue
            route_touched = True
            touched = True
            status = str(result.get("status") or "error").lower()
            if status == "ok" and result.get("price_cny") is not None:
                leg.update({
                    "status": "ok",
                    "mode": "train" if leg.get("mode") == "train" else "flight",
                    "price_cny": result.get("price_cny"),
                    "carrier": str(result.get("carrier") or ""),
                    "dep_time": str(result.get("dep_time") or ""),
                    "arr_time": str(result.get("arr_time") or ""),
                    "dep_place": str(result.get("dep_place") or ""),
                    "arr_place": str(result.get("arr_place") or ""),
                    "duration_min": result.get("duration_min"),
                    "url": str(result.get("url") or ""),
                    "source": str(result.get("source") or leg.get("source") or ""),
                    "demo": bool(result.get("demo")),
                    "cached": bool(result.get("cached")),
                    "message": "",
                })
            else:
                leg.update({
                    "status": status if status != "ok" else "empty",
                    "mode": "train" if leg.get("mode") == "train" else "missing",
                    "price_cny": None,
                    "source": str(result.get("source") or leg.get("source") or ""),
                    "demo": bool(result.get("demo")),
                    "cached": bool(result.get("cached")),
                    "message": str(result.get("message") or "仍无可用结果"),
                })
        if not route_touched and not any(
            str(leg.get("status") or "").lower() != "ok" for leg in legs
        ):
            continue
        missing: list[str] = []
        total = 0.0
        for leg in legs:
            key = str(
                leg.get("key")
                or f"{leg.get('origin', '')}-{leg.get('dest', '')}-{leg.get('date', '')}"
            )
            price = leg.get("price_cny")
            if (
                str(leg.get("status") or "").lower() == "ok"
                and isinstance(price, (int, float))
                and not isinstance(price, bool)
                and price > 0
            ):
                total += float(price)
            else:
                missing.append(key)
        partial = total * travelers
        route["missing"] = missing
        route["partial_cny"] = int(partial) if partial.is_integer() else partial
        route["complete"] = bool(legs) and not missing
        if route["complete"]:
            route["flight_cny"] = route["partial_cny"]
            route["hotel_cny"] = None
            route["total_cny"] = route["partial_cny"]
        else:
            route["flight_cny"] = None
            route["hotel_cny"] = None
            route["total_cny"] = None
    if not touched:
        return out
    notes = out.get("notes")
    notes = [str(note) for note in notes] if isinstance(notes, list) else []
    rate_limited = [
        result
        for result in normalized_results.values()
        if str(result.get("status") or "").lower() == "rate_limited"
    ]
    if rate_limited:
        sources = sorted({
            str(result.get("source") or "") for result in rate_limited
        })
        notice = "；".join(dict.fromkeys(
            route_rate_limit_message(source) for source in sources
        )) + "。"
        if notice not in notes:
            notes.append(notice)
    else:
        notes = [note for note in notes if "请求过于频繁，已暂停查询" not in note]
    out["notes"] = notes
    indexed = [
        (position, route) for position, route in enumerate(routes)
        if isinstance(route, dict)
    ]
    indexed.sort(key=lambda item: (
        not bool(item[1].get("complete")),
        float(item[1]["total_cny"])
        if isinstance(item[1].get("total_cny"), (int, float)) else float("inf"),
        item[1].get("index") if type(item[1].get("index")) is int else item[0],
    ))
    for rank, (_, route) in enumerate(indexed, start=1):
        route["rank"] = rank
    stats = out.get("stats")
    if isinstance(stats, dict):
        stats["failed"] = sum(
            1 for route in routes
            if isinstance(route, dict)
            for leg in (route.get("legs") or [])
            if isinstance(leg, dict)
            and str(leg.get("status") or "").lower() != "ok"
        )
        stats["retried_legs"] = len(normalized_results)
    out["generated_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(
        timespec="seconds",
    )
    return out
