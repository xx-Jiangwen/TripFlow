"""Route-card action validation and deterministic host-side preparation."""

from __future__ import annotations

import copy
import json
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

class ArtifactRendererMismatch(TripError):
    code = "artifact_renderer_mismatch"
    http_status = 409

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
    }

def _clean_city(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city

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
    return {
        "message": "确认景点分配，推荐酒店",
        "call": call,
        "constraints": constraints,
    }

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
            raise HotelChoiceInvalid("所选酒店对应的城市分组不存在")
        if key in chosen:
            raise HotelChoiceInvalid("同一个城市住宿只能选择一家酒店")
        if type(index) is not int or index < 0:
            raise HotelChoiceInvalid("所选酒店序号不合法")
        hotels = grouped[key]["hotels"]
        if not hotels:
            raise HotelChoiceInvalid("该城市住宿没有可选酒店，不能指定选择")
        if index >= len(hotels):
            raise HotelChoiceInvalid("所选酒店不在候选列表中")
        chosen[key] = index

    selected: list[dict[str, Any]] = []
    for key, stay in grouped.items():
        hotels = stay["hotels"]
        if not hotels:
            continue
        if key not in chosen:
            raise HotelChoiceInvalid(f"请为{stay['city']}住宿选择一家酒店")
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
