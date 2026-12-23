"""``POST /api/agent/chat`` — authenticated, persisted, streaming agent turn (design §11.1).

Order of checks: CSRF header -> login (``get_principal``) -> body shape ->
session store reachable (503) -> conversation ownership (404).  Only then does
the SSE stream start, so every refusal is a plain HTTP status with the shared
``{"error": {code, message, details}}`` envelope.

Inside the stream: artifacts are written to MySQL *before* their SSE event is
sent, and the turn's assistant / tool rows are written before ``done``; a
storage failure in the middle of a turn becomes an ``error`` event instead of
a ``done`` the client would trust.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import uuid
from contextlib import aclosing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from src.plugin_host.auth import AuthStore
from src.plugin_host.outcome import Artifact, ToolStatus, failure
from src.plugin_host.manifest import tool_name
from src.plugin_host.runtime import PluginHost
from src.memory.extraction import schedule_memory_extraction
from src.memory.context import render_memory_context
from src.memory.rules import forget_requests, human_value, parse_trigger_clauses
from src.memory.search import ElasticSearchIndex
from src.memory.semantic import semantic_config
from src.memory.semantic_llm import parse_memories_with_llm
from src.memory.store import (
    ExplicitWriteOutcome,
    ForgetOutcome,
    MemoryChoiceResult,
    MemoryStore,
)
from src.trips.errors import TripError
from src.trips.router import get_principal

from . import events as ev
from .actions import save_itinerary_artifact
from .loop import AgentConfig, AgentRunner, build_system_prompt
from .route_itinerary import (
    itinerary_anchor_keywords,
    itinerary_hotel_stays,
    resolve_plan,
)
from .route_plan import RouteDraft, reprice_route_artifact
from .intent import TurnIntent
from .provenance import constraints_fingerprint
from .resolver import ResolverConfig, TurnResolution, TurnResolver
from .store import (
    MySQLConversationStore,
    SessionStoreUnavailable,
    TurnFenced,
    TurnHandle,
    task_payload,
    turn_index_context,
)
from .topics import schedule_topic_summary
from .trace import (
    TurnTrace,
    TurnTraceStore,
    aggregate_traces,
    use_model_purpose,
    use_trace,
)
from .transcript import TurnRecorder, assemble_context, assemble_topic_context
from .turns import (
    ActiveTurn,
    TURN_REGISTRY,
    TaskAlreadySuspended,
    TurnInProgress,
)

logger = logging.getLogger("tripflow")

router = APIRouter(prefix="/api/agent", tags=["agent"])

_background: set[asyncio.Task] = set()
_INTERRUPT_WAIT_S = 5.0
_PERSIST_WAIT_S = 5.0
_PUMP_QUEUE_SIZE = 64


def _cancel_done_reason(reason: str | None) -> str | None:
    if reason == "stopped":
        return "stopped"
    if reason == "paused":
        return "paused"
    if reason == "superseded":
        return "interrupted"
    return None


def _cancel_trace_outcome(reason: str | None) -> str:
    if reason == "stopped":
        return "stopped"
    if reason == "paused":
        return "paused"
    if reason == "superseded":
        return "interrupted"
    return "aborted"


class _NoopMemoryStore:
    """Keeps lightweight fake conversation stores compatible with the API."""

    async def apply_explicit(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def apply_explicit_detailed(self, *_args: Any,
                                      **_kwargs: Any) -> ExplicitWriteOutcome:
        return ExplicitWriteOutcome()

    async def resolve_memory_choice(self, *_args: Any,
                                    **_kwargs: Any) -> MemoryChoiceResult:
        return MemoryChoiceResult(answered=False)

    async def find_similar(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def apply_forget_requests(self, *_args: Any, **_kwargs: Any) -> ForgetOutcome:
        return ForgetOutcome()

    async def suppressed_categories(self, *_args: Any, **_kwargs: Any) -> set[str]:
        return set()

    async def claim_open_merge_question(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def active_for_context(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def redact_plugin_arguments(self, _user_id: str, args: Any) -> Any:
        return args

    async def propose(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class LLMUnavailable(TripError):
    code = "llm_unavailable"
    http_status = 503


class ConfirmAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_id: str = Field(min_length=1, max_length=128)
    approve: bool


class LockAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    item_index: int = Field(ge=0, le=1000)


class ResumeAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    discard: bool = False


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


class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, min_length=1, max_length=64)
    message: str | None = Field(default=None, max_length=4000)
    answer_to: str | None = Field(default=None, min_length=1, max_length=128)
    confirm: ConfirmAction | None = None
    lock: LockAction | None = None
    resume: ResumeAction | None = None
    party: PartyEditAction | None = None
    route_choice: RouteChoiceAction | None = None
    attraction_confirm: AttractionConfirmAction | None = None
    hotel_choice: HotelChoiceAction | None = None
    refresh: bool = False
    interrupt: bool = False
    pause: bool = False

    @model_validator(mode="after")
    def _exactly_one(self) -> "AgentChatRequest":
        if self.answer_to is not None and (
            self.message is None or self.resume is not None
        ):
            raise ValueError("answer_to 只能与 message 一起使用")
        if self.resume is not None:
            if any(value is not None for value in (
                self.confirm, self.lock, self.party, self.route_choice,
                self.attraction_confirm, self.hotel_choice,
            )):
                raise ValueError(
                    "resume 不能与 confirm / lock / party / route_choice / "
                    "attraction_confirm / hotel_choice 同时使用",
                )
            if not self.session_id:
                raise ValueError("resume 操作必须提供 session_id")
            if self.refresh or self.interrupt or self.pause:
                raise ValueError("resume 不能与 refresh / interrupt / pause 同时使用")
            if self.message is not None and not self.message.strip():
                raise ValueError("message 不能为空")
            return self
        given = [
            k for k in (
                "message", "confirm", "lock", "party", "route_choice",
                "attraction_confirm", "hotel_choice",
            )
            if getattr(self, k) is not None
        ]
        if len(given) != 1:
            raise ValueError(
                "message / confirm / lock / resume / party / route_choice / "
                "attraction_confirm / hotel_choice 必须恰有其一",
            )
        if self.message is not None and not self.message.strip():
            raise ValueError("message 不能为空")
        if self.lock is not None and not self.session_id:
            raise ValueError("lock 操作必须提供 session_id")
        if self.party is not None and not self.session_id:
            raise ValueError("party 操作必须提供 session_id")
        if self.route_choice is not None and not self.session_id:
            raise ValueError("route_choice 操作必须提供 session_id")
        if self.attraction_confirm is not None and not self.session_id:
            raise ValueError("attraction_confirm 操作必须提供 session_id")
        if self.hotel_choice is not None and not self.session_id:
            raise ValueError("hotel_choice 操作必须提供 session_id")
        if self.refresh and self.message is None:
            raise ValueError("refresh 只能与 message 一起使用")
        if self.interrupt and self.message is None:
            raise ValueError("interrupt 只能与 message 一起使用")
        if self.pause and self.message is None:
            raise ValueError("pause 只能与 message 一起使用")
        if self.pause and not self.session_id:
            raise ValueError("pause 操作必须提供 session_id")
        if self.pause and self.interrupt:
            raise ValueError("pause 与 interrupt 不能同时使用")
        return self


class CancelTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=64)


class RenameConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _title_not_blank(self) -> "RenameConversationRequest":
        self.title = self.title.strip()
        if not self.title:
            raise ValueError("标题不能为空")
        return self


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_index: int = Field(ge=1, le=1_000_000)


def require_csrf(request: Request) -> None:
    from src.auth.router import _csrf

    _csrf(request.headers.get("X-Requested-With"))


def get_conversation_store(request: Request) -> MySQLConversationStore:
    return MySQLConversationStore(getattr(request.app.state, "trip_pool", None))


def get_memory_store(request: Request) -> MemoryStore | _NoopMemoryStore:
    pool = getattr(request.app.state, "trip_pool", None)
    if pool is None:
        return _NoopMemoryStore()
    searcher = getattr(request.app.state, "search_index", None)
    if searcher is None:
        try:
            searcher = get_history_searcher(request)
        except Exception:  # noqa: BLE001 - memory still works without vectors
            searcher = None
    return MemoryStore(
        pool,
        search=searcher,
        embedding_provider=getattr(searcher, "embedding_provider", None),
    )


def get_history_searcher(request: Request) -> Any:
    searcher = getattr(request.app.state, "search_index", None)
    if searcher is None:
        from src.memory.embedding import get_embedding_provider

        searcher = ElasticSearchIndex(
            embedding_provider=get_embedding_provider(),
        )
        request.app.state.search_index = searcher
    return searcher


def get_trace_store(request: Request) -> TurnTraceStore:
    return TurnTraceStore(getattr(request.app.state, "trip_pool", None))


async def _persist_turn_trace(trace: TurnTrace, store: TurnTraceStore) -> None:
    try:
        await store.save(trace.summarize())
    except Exception as exc:  # noqa: BLE001 - observability must never fail chat
        logger.warning("[agent] turn trace persist failed: %s", type(exc).__name__)


def _detach_turn_trace(trace: TurnTrace, store: TurnTraceStore) -> None:
    task = asyncio.create_task(_persist_turn_trace(trace, store))
    _background.add(task)
    task.add_done_callback(_background.discard)


def _pumped_stream(
    source: Any,
    turn: ActiveTurn,
    trace: TurnTrace,
    trace_store: TurnTraceStore | None = None,
) -> Any:
    """Own source production in a task and expose only a bounded queue to SSE."""
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=_PUMP_QUEUE_SIZE)
    pump_done = asyncio.Event()
    pump_entered = False
    deferred_terminal: Any | None = None

    def terminal_reason() -> str | None:
        return _cancel_done_reason(turn.reason)

    async def finalize_prestart() -> None:
        nonlocal deferred_terminal
        reason = terminal_reason()
        if reason is not None and trace.outcome is None:
            trace.set_outcome(_cancel_trace_outcome(turn.reason))
            deferred_terminal = ev.sse(ev.DONE, {"reason": reason})
        elif trace.outcome is None:
            trace.set_outcome("aborted")
        if trace_store is not None:
            await _persist_turn_trace(trace, trace_store)
        TURN_REGISTRY.close(turn)
        pump_done.set()

    async def pump() -> None:
        nonlocal pump_entered, deferred_terminal
        pump_entered = True
        current: Any | None = None
        try:
            with use_trace(trace):
                async for item in source:
                    current = item
                    if isinstance(item, str) and item.startswith(f"event: {ev.DONE}\n"):
                        deferred_terminal = item
                    await queue.put(item)
                    if deferred_terminal is item:
                        deferred_terminal = None
        except asyncio.CancelledError:
            if (
                isinstance(current, str)
                and current.startswith(f"event: {ev.DONE}\n")
                and deferred_terminal is not current
            ):
                deferred_terminal = current
        finally:
            aclose = getattr(source, "aclose", None)
            cleanup_cancelled = False
            if aclose is not None:
                try:
                    await aclose()
                except asyncio.CancelledError:
                    cleanup_cancelled = True
                except BaseException:  # noqa: BLE001 - cleanup cannot replace the terminal event
                    logger.debug("[agent] stream cleanup failed", exc_info=True)
            reason = terminal_reason()
            if reason is not None and deferred_terminal is None:
                deferred_terminal = ev.sse(ev.DONE, {"reason": reason})
            TURN_REGISTRY.close(turn)
            pump_done.set()
            if cleanup_cancelled:
                raise asyncio.CancelledError

    task = asyncio.create_task(pump())

    def schedule_prestart_finalize(finished: asyncio.Task) -> None:
        if pump_entered or pump_done.is_set() or not finished.cancelled():
            return
        finalizer = asyncio.create_task(finalize_prestart())
        _background.add(finalizer)
        finalizer.add_done_callback(_background.discard)

    task.add_done_callback(schedule_prestart_finalize)
    TURN_REGISTRY.attach(turn, task)

    async def response():
        terminal_seen = False
        getter: asyncio.Task | None = None
        completed: asyncio.Task | None = None
        try:
            while True:
                if queue.empty():
                    if pump_done.is_set():
                        break
                    getter = asyncio.create_task(queue.get())
                    completed = asyncio.create_task(pump_done.wait())
                    done, _ = await asyncio.wait(
                        {getter, completed},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if getter not in done:
                        getter.cancel()
                        await asyncio.gather(getter, return_exceptions=True)
                        continue
                    completed.cancel()
                    await asyncio.gather(completed, return_exceptions=True)
                    item = getter.result()
                else:
                    item = queue.get_nowait()
                if isinstance(item, str) and item.startswith(f"event: {ev.DONE}\n"):
                    terminal_seen = True
                yield item
            if deferred_terminal is not None and not terminal_seen:
                yield deferred_terminal
        finally:
            # Cancellation of the SSE response must not await: Starlette's cancel
            # scope would immediately cancel cleanup. These calls are synchronous.
            if not pump_done.is_set() and turn.reason is None:
                TURN_REGISTRY.cancel(turn, "disconnected")
            if getter is not None and not getter.done():
                getter.cancel()
            if completed is not None and not completed.done():
                completed.cancel()

    return response()


def _terminal_stream(session_id: str | None, reason: str,
                      turn_index: int | None = None) -> Any:
    async def source():
        if session_id:
            payload: dict[str, Any] = {"session_id": session_id}
            if turn_index is not None:
                payload["turn_index"] = turn_index
            yield ev.sse(ev.SESSION, payload)
        yield ev.sse(ev.DONE, {"reason": reason})

    return source()


def _traced_stream(
    source: Any, trace: TurnTrace,
) -> Any:
    """Activate the trace context for the lifetime of a streaming iterator."""
    async def wrapped():
        with use_trace(trace):
            try:
                async for item in source:
                    yield item
            finally:
                aclose = getattr(source, "aclose", None)
                if aclose is not None:
                    await aclose()
    return wrapped()


def _parent_call_id(call_id: str | None) -> str | None:
    """Nested sub-agent ids are persisted as ``parent:child``."""
    if not call_id or ":" not in call_id:
        return None
    return call_id.split(":", 1)[0]


def _display_tool(name: str) -> str:
    return (name.rsplit("__", 1)[-1] if name else "工具").replace("_", " ")


def _step(call_id: str, name: str, args: Any, *, status_value: str,
          summary: str = "", duration_ms: int | None = None,
          parent_call_id: str | None = None,
          display_name: str | None = None,
          args_preview: str | None = None,
          error_code: str | None = None,
          artifact: dict[str, Any] | None = None) -> dict[str, Any]:
    preview = args_preview or (json.dumps(args, ensure_ascii=False) if args is not None else "")
    return {
        "call_id": call_id,
        "parent_call_id": parent_call_id or _parent_call_id(call_id),
        "tool": name,
        "display_name": display_name or _display_tool(name),
        "args": args,
        "args_preview": preview[:200],
        "status": status_value,
        "summary": summary,
        "duration_ms": duration_ms,
        "error_code": error_code,
        "artifact": artifact,
    }


def _artifact_step_display(artifact: dict[str, Any], *, fallback: str) -> str:
    renderer = str(artifact.get("renderer") or "")
    provenance = artifact.get("provenance")
    plugin = (
        str(provenance.get("plugin") or "")
        if isinstance(provenance, dict) else ""
    )
    return {
        "flight-list": "演示机酒 · 航班" if plugin == "flight-hotel-mock" else "航班",
        "hotel-list": "演示机酒 · 酒店" if plugin == "flight-hotel-mock" else "酒店",
        "poi-list": "景点搜索",
        "itinerary": "行程规划",
    }.get(renderer, fallback)


def _conversation_payload(data: dict[str, Any]) -> dict[str, Any]:
    artifacts = list(data.get("artifacts") or [])
    source_messages = list(data.get("messages") or [])
    result_call_ids: set[str] = set()
    for row in source_messages:
        if row.get("role") != "tool":
            continue
        meta = row.get("tool_calls")
        if isinstance(meta, dict) and meta.get("call_id"):
            result_call_ids.add(str(meta["call_id"]))
    by_call = {row.get("tool_call_id"): row for row in artifacts if row.get("tool_call_id")}
    attached: set[str] = set()
    messages: list[dict[str, Any]] = []
    for row in source_messages:
        meta = row.get("tool_calls")
        steps: list[dict[str, Any]] = []
        if row.get("role") == "tool" and isinstance(meta, dict):
            call_id = str(meta.get("call_id") or f"row-{row.get('id')}")
            artifact = by_call.get(call_id)
            if artifact and str(artifact.get("id")) not in attached:
                attached.add(str(artifact.get("id")))
            else:
                artifact = None
            steps.append(_step(
                call_id, str(meta.get("name") or ""), meta.get("args"),
                status_value=str(meta.get("status") or "OK"),
                summary=str(row.get("summary") or ""),
                duration_ms=int(meta["duration_ms"]) if meta.get("duration_ms") is not None else None,
                parent_call_id=meta.get("parent_call_id"),
                display_name=str(meta.get("display_name") or ""),
                args_preview=str(meta.get("args_preview") or ""),
                error_code=str(meta["error_code"]) if meta.get("error_code") else None,
                artifact=artifact,
            ))
            # Legacy turns predate persisted child rows. Their only recoverable
            # nested evidence is the artifact's parent-prefixed call id.
            for nested in artifacts:
                nested_call = str(nested.get("tool_call_id") or "")
                if (
                    not nested_call.startswith(f"{call_id}:")
                    or nested_call in result_call_ids
                    or str(nested.get("id")) in attached
                ):
                    continue
                artifact_with_call = {**nested, "call_id": nested_call}
                attached.add(str(nested.get("id")))
                nested_name = _artifact_step_display(nested, fallback="结果卡片")
                steps.append(_step(
                    nested_call,
                    nested_name,
                    None,
                    status_value="OK",
                    summary=str(nested.get("title") or ""),
                    parent_call_id=call_id,
                    artifact=artifact_with_call,
                ))
        elif row.get("role") == "assistant" and isinstance(meta, list):
            for call in meta:
                if not isinstance(call, dict) or not call.get("id"):
                    continue
                if str(call["id"]) in result_call_ids:
                    continue
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = call.get("arguments")
                steps.append(_step(
                    str(call["id"]), str(call.get("name") or ""), args,
                    status_value=str(call.get("status") or "RUNNING"),
                ))
        messages.append({
            "id": row.get("id"),
            "role": row.get("role"),
            "text": row.get("content") or "",
            "summary": row.get("summary"),
            "tool_steps": steps,
            "artifacts": [step["artifact"] for step in steps if step.get("artifact")],
            "intent": row.get("intent") if row.get("role") == "user" else None,
            "topic_id": row.get("topic_id"),
            "trip_id": row.get("trip_id"),
            "turn_index": row.get("turn_index"),
            "seq": row.get("seq"),
            "created_at": row.get("created_at"),
        })

    # Preserve an artifact even if its tool row was lost mid-turn.
    for artifact in artifacts:
        if str(artifact.get("id")) in attached:
            continue
        artifact = dict(artifact)
        call_id = str(artifact.get("tool_call_id") or f"artifact-{artifact.get('id')}")
        artifact["call_id"] = call_id
        provenance = artifact.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        plugin = str(provenance.get("plugin") or "")
        tool = str(provenance.get("tool") or "")
        producer = f"{plugin}__{tool}" if plugin and tool else (tool or plugin)
        if not producer:
            producer = str(artifact.get("renderer") or "unknown")
            if producer == "artifact":
                producer = "unknown"
        display_name = _artifact_step_display(
            artifact,
            fallback=str(artifact.get("title") or artifact.get("renderer") or "结果卡片"),
        )
        messages.append({
            "id": f"artifact-{artifact.get('id')}",
            "role": "artifact",
            "text": "",
            "summary": None,
            "tool_steps": [_step(
                call_id,
                producer,
                None,
                status_value="OK",
                display_name=display_name,
                artifact=artifact,
            )],
            "artifacts": [artifact],
            "intent": None,
            "topic_id": None,
            "trip_id": None,
            "turn_index": artifact.get("turn_index"),
            "seq": 999999,
            "created_at": artifact.get("created_at"),
        })
    messages.sort(key=lambda item: (
        int(item.get("turn_index") or 0), int(item.get("seq") or 0)
    ))
    pending_need_input = data.get("pending_need_input")
    if isinstance(pending_need_input, dict):
        pending_need_input = ev.normalize_need_input(pending_need_input)
    return {
        **{key: data.get(key) for key in (
            "id", "title", "created_at", "updated_at",
            "pending_confirm", "locks", "paused_task",
        )},
        "pending_need_input": pending_need_input,
        "messages": messages,
        "topics": [
            {
                "id": topic.get("topic_id"),
                "title": topic.get("title") or "未命名",
                "trip_id": topic.get("trip_id"),
                "status": topic.get("status"),
            }
            for topic in (data.get("topics") or [])
        ],
    }


async def get_agent_runner(
    request: Request,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    memory_store: Annotated[MemoryStore | _NoopMemoryStore, Depends(get_memory_store)],
    history_searcher: Annotated[Any, Depends(get_history_searcher)],
) -> AgentRunner:
    from src.llm import LLM
    from src.plugin_host.registry import get_registry_for_user

    config = AgentConfig.load("main")
    try:
        llm = LLM(model_name=config.model)
        resolver_llm = LLM(model_name=config.resolver_model or config.model)
        memory_llm = LLM(model_name=config.resolver_model or config.model)
    except (ValueError, KeyError, OSError) as exc:
        logger.error("[agent] LLM unavailable: %s", exc)
        raise LLMUnavailable("模型服务未配置，暂时无法对话") from exc
    pool = getattr(request.app.state, "trip_pool", None)
    host = build_plugin_host(
        await get_registry_for_user(principal),
        pool,
        workspace_saver=partial(save_itinerary_artifact, pool=pool),
        argument_filter=memory_store.redact_plugin_arguments,
    )
    return AgentRunner(
        llm, host, config,
        llm_factory=lambda model: LLM(model_name=model),
        resolver_llm=resolver_llm,
        memory_llm=memory_llm,
        artifact_getter=store.get_artifact_for_conversation,
        artifact_lister=store.artifact_cards,
        history_searcher=history_searcher,
        memory_service=memory_store,
    )


def build_plugin_host(
    registry: Any,
    pool: Any,
    *,
    workspace_saver: Any = None,
    argument_filter: Any = None,
) -> PluginHost:
    """Build a real plugin host with the same credential store as chat turns."""
    return PluginHost(
        registry,
        auth_store=AuthStore(pool),
        workspace_saver=workspace_saver,
        argument_filter=argument_filter,
    )


@router.get("/conversations", dependencies=[Depends(require_csrf)])
async def list_conversations(
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    q: str = Query(default="", max_length=200),
):
    return {"conversations": await store.list_conversations(principal, q)}


@router.get("/conversations/{conversation_id}", dependencies=[Depends(require_csrf)])
async def get_conversation(
    conversation_id: str,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    return _conversation_payload(await store.get_conversation(principal, conversation_id))


@router.delete(
    "/conversations/{conversation_id}/pending-need-input",
    dependencies=[Depends(require_csrf)],
)
async def dismiss_pending_need_input(
    conversation_id: str,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    cleared = await store.dismiss_pending_need_input(principal, conversation_id)
    had_draft = False
    getter = getattr(store, "get_route_draft", None)
    clearer = getattr(store, "clear_route_draft", None)
    if callable(getter) and callable(clearer):
        had_draft = await getter(principal, conversation_id) is not None
        await clearer(principal, conversation_id)
    return {"cleared": cleared or had_draft}


@router.post(
    "/conversations/{conversation_id}/rollback",
    dependencies=[Depends(require_csrf)],
)
async def rollback_conversation(
    conversation_id: str,
    payload: RollbackRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    """Delete one user turn and everything after it, then return the detail."""
    active = TURN_REGISTRY.get(conversation_id)
    if active is not None:
        raise TurnInProgress("该对话已有一轮正在执行")
    await store.rollback_turn(principal, conversation_id, payload.turn_index)
    return _conversation_payload(await store.get_conversation(principal, conversation_id))


@router.patch("/conversations/{conversation_id}", dependencies=[Depends(require_csrf)])
async def rename_conversation(
    conversation_id: str,
    payload: RenameConversationRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    return await store.rename_conversation(principal, conversation_id, payload.title)


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_conversation(
    conversation_id: str,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    await store.delete_conversation(principal, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _llm_error(exc: BaseException) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    msg = "模型服务调用失败，请稍后重试"
    if isinstance(status, int):
        msg = f"模型服务调用失败（HTTP {status}），请稍后重试"
    return {"code": "llm_error", "message": msg}


def _memory_context(items: list[Any]) -> str:
    if not items:
        return ""
    body, _ = render_memory_context(items)
    lines = [
        "用户长期记忆（仅含已生效项；这些是已确认的用户事实）：",
        "若本轮回复确实使用了其中一条，请在回复中自然说明依据。",
    ]
    lines.append(body)
    return "\n".join(lines)


def _memory_ack(items: list[Any]) -> str:
    if not items:
        return ""
    values = "、".join(
        human_value(item.category, item.value) for item in items[:3]
    )
    return f"已记住：{values}。你可以在“我的偏好”中修改或删除。"


def _append_assistant_note(recorder: TurnRecorder, note: str) -> bool:
    if not note or note in recorder.full_text:
        return False
    for row in reversed(recorder.rows):
        if row.get("role") == "assistant":
            row["content"] = f"{row.get('content') or ''}\n\n{note}".strip()
            return True
    recorder.assistant(note)
    return True


def _skip_unfinished_tool_calls(rows: list[dict[str, Any]]) -> None:
    """Mark unfinished tool calls when the turn was paused mid-call."""
    result_ids: set[str] = set()
    for row in rows:
        if row.get("role") != "tool":
            continue
        meta = row.get("tool_calls")
        if isinstance(meta, dict) and meta.get("call_id"):
            result_ids.add(str(meta["call_id"]))
    for row in rows:
        if row.get("role") == "assistant" and isinstance(row.get("tool_calls"), list):
            for call in row["tool_calls"]:
                if not isinstance(call, dict) or not call.get("id"):
                    continue
                if str(call["id"]) not in result_ids:
                    call["status"] = "SKIPPED"
        elif row.get("role") == "tool":
            meta = row.get("tool_calls")
            if (
                isinstance(meta, dict)
                and meta.get("parent_call_id")
                and meta.get("status") == "RUNNING"
            ):
                meta["status"] = "SKIPPED"


@router.post("/chat", dependencies=[Depends(require_csrf)])
async def agent_chat(
    req: AgentChatRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    memory_store: Annotated[MemoryStore | _NoopMemoryStore, Depends(get_memory_store)],
    runner: Annotated[AgentRunner, Depends(get_agent_runner)],
    trace_store: Annotated[TurnTraceStore, Depends(get_trace_store)],
):
    request_kind = (
        "resume" if req.resume is not None
        else "lock" if req.lock is not None
        else "party" if req.party is not None
        else "route_choice" if req.route_choice is not None
        else "attraction_confirm" if req.attraction_confirm is not None
        else "hotel_choice" if req.hotel_choice is not None
        else "confirm" if req.confirm is not None
        else "refresh" if req.refresh
        else "message"
    )
    trace = TurnTrace(principal, request_kind)
    superseded = False
    paused_task: dict[str, Any] | None = None
    resume_task: dict[str, Any] | None = None

    async def reserve(session_id: str | None) -> tuple[ActiveTurn, ActiveTurn | None]:
        nonlocal superseded
        active = TURN_REGISTRY.get(session_id) if session_id else None
        canceled: ActiveTurn | None = None
        if active is not None:
            if not req.interrupt and not req.pause:
                raise TurnInProgress("该对话已有一轮正在执行")
            canceled = active
            if req.interrupt:
                superseded = True
                TURN_REGISTRY.cancel(active, "superseded")
            else:
                TURN_REGISTRY.cancel(active, "paused")
            try:
                await asyncio.wait_for(active.closed.wait(), _INTERRUPT_WAIT_S)
                active = None
            except TimeoutError:
                logger.warning(
                    "[agent] interrupted turn %s did not close within %.1fs",
                    active.turn_index, _INTERRUPT_WAIT_S,
                )
        return TURN_REGISTRY.open(
            session_id, replace=(active is not None),
        ), canceled

    def finish(user_id: str, conversation_id: str, turn_index: int, rows: list[dict[str, Any]],
               topic_id: str | None, trip_id: str | None):
        if isinstance(store, MySQLConversationStore):
            return store.finish_turn(
                user_id, conversation_id, turn_index, rows,
                topic_id=topic_id, trip_id=trip_id,
            )
        return store.finish_turn(user_id, conversation_id, turn_index, rows)

    paused_old: ActiveTurn | None = None
    active: ActiveTurn | None = None
    task_finalized = False

    async def finalize_resume_task(status: str) -> None:
        nonlocal task_finalized
        if resume_task is None or task_finalized:
            return
        finish_task = getattr(store, "finish_task", None)
        if callable(finish_task):
            try:
                await finish_task(str(resume_task["task_id"]), status)
                task_finalized = True
            except Exception as exc:  # noqa: BLE001 - task state must not break the turn
                logger.warning(
                    "[agent] task transition failed: %s", type(exc).__name__,
                )
        else:
            task_finalized = True

    async def rollback_claimed_task() -> None:
        if resume_task is None or task_finalized:
            return
        cleanup = asyncio.create_task(finalize_resume_task("SUSPENDED"))
        _background.add(cleanup)
        cleanup.add_done_callback(_background.discard)
        try:
            await asyncio.shield(cleanup)
        except BaseException:
            pass

    def _canceled_task_status(
        reason: str | None, turn: ActiveTurn | None = None,
    ) -> str:
        target = turn or active
        if reason in ("paused", "disconnected"):
            if target is not None and target.resume_task_count >= target.resume_task_max:
                return "FAILED"
            return "SUSPENDED"
        if reason in ("stopped", "superseded"):
            return "CANCELED"
        return "FAILED"

    if req.resume is not None:
        if TURN_REGISTRY.get(req.session_id) is not None:
            raise TurnInProgress("该对话已有一轮正在执行")
        try:
            if req.resume.discard:
                task = await store.discard_task(
                    principal,
                    req.session_id,
                    req.resume.task_id,
                    req.resume.version,
                )
                return task_payload(task)
            resume_task = await store.claim_resume(
                principal,
                req.session_id,
                req.resume.task_id,
                req.resume.version,
            )
            active = TURN_REGISTRY.open(req.session_id)
            active.resume_task_id = str(resume_task["task_id"])
            active.resume_task_count = int(resume_task["resume_count"])
            active.resume_task_max = int(resume_task["max_resume_count"])
            active.origin_text = str(resume_task["origin_text"])
        except BaseException:
            await rollback_claimed_task()
            if active is not None:
                TURN_REGISTRY.close(active)
            raise
    else:
        if req.pause:
            existing_task = await store.get_suspended_task(
                principal, req.session_id,
            )
            if existing_task is not None:
                raise TaskAlreadySuspended(
                    "该对话已有暂停中的任务",
                    {"task": task_payload(existing_task)},
                )
        active, paused_old = await reserve(req.session_id)
        if req.pause and paused_old is not None:
            snapshot = copy.deepcopy(paused_old.planner_checkpoint) or None
            if paused_old.resume_task_id:
                task = await store.get_task(
                    principal, req.session_id, paused_old.resume_task_id,
                )
                if task["status"] == "RESUMING":
                    parked = _canceled_task_status("paused", paused_old)
                    task = await store.finish_task(task["task_id"], parked) or task
                updated = await store.update_task_planner(task["task_id"], snapshot)
                if updated is not None:
                    task = updated
                paused_task = task
            else:
                paused_task = await store.create_task(
                    principal,
                    req.session_id,
                    origin_turn_index=int(paused_old.turn_index or 1),
                    origin_text=paused_old.origin_text or "已暂停的任务",
                    planner=snapshot,
                    max_resume_count=3,
                )

    def completed_task_status() -> str:
        return "COMPLETED"

    try:
        party_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        route_choice_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        attraction_confirm_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        hotel_choice_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        if req.party is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.party.artifact_id,
            )
            if artifact.get("renderer") != "route-compare":
                raise ArtifactRendererMismatch("该结果卡片不是路线比价卡片，无法修改人数和房型")
            try:
                new_data = reprice_route_artifact(
                    artifact.get("data"), req.party.travelers, req.party.room_type,
                )
            except (TypeError, ValueError):
                raise PartyUpdateInvalid("路线卡片数据不完整，无法修改人数和房型") from None
            party_action = (artifact, new_data)
        if req.route_choice is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.route_choice.artifact_id,
            )
            if artifact.get("renderer") != "route-compare":
                raise ArtifactRendererMismatch("该结果卡片不是路线比价卡片，无法生成行程")
            prepared = _prepare_route_choice(
                artifact.get("data"), req.route_choice.route_index, _agent_today(),
            )
            route_choice_action = (artifact, prepared)
        if req.attraction_confirm is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.attraction_confirm.artifact_id,
            )
            if artifact.get("renderer") != "itinerary":
                raise ArtifactRendererMismatch("该结果卡片不是景点分配卡片，无法推荐酒店")
            prepared = _prepare_attraction_confirm(artifact)
            attraction_confirm_action = (artifact, prepared)
        if req.hotel_choice is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.hotel_choice.artifact_id,
            )
            if artifact.get("renderer") != "hotel-list":
                raise ArtifactRendererMismatch("该结果卡片不是酒店选择卡片，无法生成最终行程")
            provenance = artifact.get("provenance")
            provenance = provenance if isinstance(provenance, dict) else {}
            if provenance.get("stage") != "hotel_options":
                raise HotelChoiceInvalid("该结果卡片不是待选酒店阶段，无法生成最终行程")
            selected_hotels = _resolve_hotel_choice(
                artifact.get("data"), req.hotel_choice.selections,
            )
            draft_id = provenance.get("itinerary_artifact_id")
            if not isinstance(draft_id, str) or not draft_id:
                raise HotelChoiceInvalid("酒店卡片缺少对应的景点分配，请重新确认景点")
            draft = await store.get_artifact_for_conversation(
                principal, req.session_id, draft_id,
            )
            if draft.get("renderer") != "itinerary":
                raise HotelChoiceInvalid("对应的景点分配卡片格式不正确")
            draft_data = draft.get("data")
            if not isinstance(draft_data, dict):
                raise HotelChoiceInvalid("对应的景点分配卡片数据不完整")
            route_id = provenance.get("route_artifact_id")
            if not isinstance(route_id, str) or not route_id:
                raise HotelChoiceInvalid("酒店卡片缺少对应的机票路线，请重新选择路线")
            route_artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, route_id,
            )
            if route_artifact.get("renderer") != "route-compare":
                raise HotelChoiceInvalid("对应的路线卡片格式不正确")
            draft_provenance = draft.get("provenance")
            draft_provenance = draft_provenance if isinstance(draft_provenance, dict) else {}
            route_index = draft_provenance.get("route_index")
            legs = _route_legs_for_order(
                route_artifact.get("data"),
                _itinerary_city_order(draft_data),
                route_index if isinstance(route_index, int) else None,
            )
            final_plan = {
                "itinerary": draft_data,
                "itinerary_artifact_id": draft_id,
                "itinerary_title": draft.get("title") or "",
                "selected_hotels": selected_hotels,
                "flights": legs,
                "hotel_artifact_id": artifact["id"],
                "route_artifact_id": route_id,
            }
            final_constraints = {
                "itinerary_artifact_id": draft_id,
                "hotel_artifact_id": artifact["id"],
                "stay_count": len(selected_hotels),
                "flight_count": len(legs),
            }
            final_call = {
                "id": f"host_hotel_choice_{uuid.uuid4().hex[:12]}",
                "name": "delegate_final_itinerary",
                "arguments": json.dumps(
                    {
                        "request": "基于已确认的机票、景点和所选酒店生成最终行程",
                        "constraints": final_constraints,
                    },
                    ensure_ascii=False,
                ),
            }
            hotel_choice_action = (
                artifact,
                {
                    "message": "已选定酒店，生成最终行程",
                    "call": final_call,
                    "final_plan": final_plan,
                },
            )

        if req.party is not None:
            artifact, new_data = party_action
            travelers = req.party.travelers
            room_type = req.party.room_type
            rooms = (travelers + 1) // 2
            user_message = f"改为 {travelers} 人 · {rooms} 间{room_type}"
            reply_message = (
                f"已更新为 {travelers} 人 · {rooms} 间{room_type}，参考价已重新计算。"
            )
            turn = await store.begin_turn(principal, req.session_id, user_message)
            active.turn_index = turn.turn_index
            TURN_REGISTRY.rekey(active, turn.conversation_id)
            cid, tix = turn.conversation_id, turn.turn_index
            trace.bind_turn(cid, tix)
            await store.update_artifact_data(
                principal, cid, artifact["id"], new_data, turn_index=tix,
            )
            route_getter = getattr(store, "get_route_draft", None)
            if callable(route_getter):
                try:
                    existing_draft = await route_getter(principal, cid)
                except Exception as exc:  # noqa: BLE001 - card update still succeeds
                    logger.warning(
                        "[agent] party route draft read failed: %s",
                        type(exc).__name__,
                    )
                    existing_draft = None
                if isinstance(existing_draft, dict):
                    try:
                        draft = RouteDraft.model_validate(existing_draft)
                        updated = RouteDraft.model_validate(
                            draft.model_copy(update={
                                "travelers": travelers,
                                "room_type": room_type,
                            }).model_dump(mode="json"),
                        )
                        setter = getattr(store, "set_route_draft", None)
                        if callable(setter):
                            kwargs = (
                                {"turn_index": tix}
                                if isinstance(store, MySQLConversationStore)
                                else {}
                            )
                            await setter(
                                principal, cid,
                                updated.model_dump(mode="json"),
                                **kwargs,
                            )
                    except (ValidationError, Exception) as exc:  # noqa: BLE001
                        logger.warning(
                            "[agent] party route draft update failed: %s",
                            type(exc).__name__,
                        )
            current = await store.current_context(principal, cid)
            updated_artifact_event = {
                "id": artifact["id"],
                "renderer": artifact.get("renderer") or "route-compare",
                "title": artifact.get("title") or "多城市路线参考价",
                "data": new_data,
                "provenance": artifact.get("provenance") or {},
            }

            async def _persist_party_cancelled() -> bool:
                task = asyncio.create_task(
                    finish(
                        principal, cid, tix, recorder.rows,
                        current.get("current_topic_id"), current.get("current_trip_id"),
                    )
                )
                _background.add(task)
                task.add_done_callback(_background.discard)
                try:
                    await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
                    return True
                except (TimeoutError, asyncio.CancelledError):
                    logger.warning("[agent] interrupted turn persistence did not finish in time")
                    return False

            async def party_stream():
                trace_saved = False
                persisted = False
                persist_attempted = False
                recorder = TurnRecorder()
                recorder.assistant(reply_message)
                try:
                    yield ev.sse(ev.SESSION, {"session_id": cid, "turn_index": tix})
                    yield ev.sse(ev.ARTIFACT, updated_artifact_event)
                    trace.mark_first_token()
                    yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": reply_message})
                    await finish(
                        principal, cid, tix, recorder.rows,
                        current.get("current_topic_id"), current.get("current_trip_id"),
                    )
                    persisted = True
                    trace.set_outcome("completed")
                    await _persist_turn_trace(trace, trace_store)
                    trace_saved = True
                    yield ev.sse(ev.DONE, {"reason": "completed"})
                except asyncio.CancelledError:
                    reason = active.reason or "disconnected"
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_party_cancelled()
                    trace.set_outcome(_cancel_trace_outcome(reason))
                    if not trace_saved:
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                    raise
                finally:
                    if not persisted and not persist_attempted and recorder.rows:
                        persist_attempted = True
                        persisted = await _persist_party_cancelled()
                    if not trace_saved:
                        if trace.outcome is None:
                            trace.set_outcome(_cancel_trace_outcome(active.reason))
                        await _persist_turn_trace(trace, trace_store)

            return StreamingResponse(
                _pumped_stream(party_stream(), active, trace, trace_store),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        if req.lock is not None:
            locked = await store.lock_artifact(
                principal, req.session_id, req.lock.artifact_id, req.lock.item_index,
            )
            turn = await store.begin_turn(
                principal, req.session_id,
                f"锁定结果卡片 {req.lock.artifact_id} 的第 {req.lock.item_index + 1} 项",
            )
            active.turn_index = turn.turn_index
            TURN_REGISTRY.rekey(active, turn.conversation_id)
            cid, tix = turn.conversation_id, turn.turn_index
            trace.bind_turn(cid, tix)
            current = await store.current_context(principal, cid)

            async def _persist_cancelled() -> bool:
                task = asyncio.create_task(
                    finish(
                        principal, cid, tix, recorder.rows,
                        current.get("current_topic_id"), current.get("current_trip_id"),
                    )
                )
                _background.add(task)
                task.add_done_callback(_background.discard)
                try:
                    await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
                    return True
                except (TimeoutError, asyncio.CancelledError):
                    logger.warning("[agent] interrupted turn persistence did not finish in time")
                    return False

            async def lock_stream():
                trace_saved = False
                persisted = False
                persist_attempted = False
                recorder = TurnRecorder()
                message = f"已锁定「{locked['name']}」。"
                recorder.assistant(message)
                try:
                    yield ev.sse(ev.SESSION, {"session_id": cid, "turn_index": tix})
                    trace.mark_first_token()
                    yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": message})
                    await finish(
                        principal, cid, tix, recorder.rows,
                        current.get("current_topic_id"), current.get("current_trip_id"),
                    )
                    persisted = True
                    trace.set_outcome("completed")
                    await _persist_turn_trace(trace, trace_store)
                    trace_saved = True
                    yield ev.sse(ev.DONE, {"reason": "completed"})
                except asyncio.CancelledError:
                    reason = active.reason or "disconnected"
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_cancelled()
                    trace.set_outcome(_cancel_trace_outcome(reason))
                    if not trace_saved:
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                    raise
                finally:
                    if not persisted and not persist_attempted and recorder.rows:
                        persist_attempted = True
                        persisted = await _persist_cancelled()
                    if not trace_saved:
                        if trace.outcome is None:
                            trace.set_outcome(_cancel_trace_outcome(active.reason))
                        await _persist_turn_trace(trace, trace_store)

            return StreamingResponse(
                _pumped_stream(lock_stream(), active, trace, trace_store),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        confirm_resume: tuple[str, dict[str, Any]] | None = None
        resolution: TurnResolution | None = None
        parsed_statements: list[Any] = []
        had_pending_memory_question = False
        forget_outcome = ForgetOutcome()
        forget_preview: list[Any] = []

        if req.confirm is not None:
            cid, pending = await store.take_pending_confirm(
                principal, req.confirm.call_id, req.session_id,
            )
            existing = TURN_REGISTRY.get(cid)
            if existing is not None:
                raise TurnInProgress("该对话已有一轮正在执行")
            TURN_REGISTRY.rekey(active, cid)
            message = "用户已确认执行该操作" if req.confirm.approve else "用户已取消该操作"
            turn = await store.begin_turn(principal, cid, message)
            confirm_resume = (cid, pending)
        else:
            if resume_task is not None:
                note = req.message.strip() if req.message else None
                message = note or f"继续已暂停的任务：{resume_task['origin_text']}"
            elif route_choice_action is not None:
                message = route_choice_action[1]["message"]
            elif attraction_confirm_action is not None:
                message = attraction_confirm_action[1]["message"]
            elif hotel_choice_action is not None:
                message = hotel_choice_action[1]["message"]
            else:
                message = req.message.strip()
            turn = await store.begin_turn(principal, req.session_id, message)

        cid, tix = turn.conversation_id, turn.turn_index
        active.turn_index = tix
        if resume_task is None:
            active.origin_text = message
        if paused_task is not None:
            paused_task = await store.set_task_inserted_turn(
                str(paused_task["task_id"]), tix,
            )
        # Keep this synchronous: begin_turn to registry visibility must be atomic.
        TURN_REGISTRY.rekey(active, cid)
        trace.bind_turn(cid, tix)

        skip_resolver = (
            confirm_resume is not None
            or route_choice_action is not None
            or attraction_confirm_action is not None
            or hotel_choice_action is not None
            or (resume_task is not None and not req.message)
        )
        resolver_error: BaseException | None = None
        parse_task: asyncio.Task | None = None
        if not skip_resolver:
            memory_pending = None
            choice = None
            if hasattr(store, "take_pending_memory_question"):
                try:
                    memory_pending = await store.take_pending_memory_question(
                        principal, cid,
                    )
                except Exception as exc:  # noqa: BLE001 - never block the turn
                    logger.warning(
                        "[memory] pending question load failed: %s",
                        type(exc).__name__,
                    )
                    memory_pending = None
            if memory_pending is not None:
                had_pending_memory_question = True
                choice = await memory_store.resolve_memory_choice(
                    principal, memory_pending, message,
                )
                if choice.answered:
                    trace.record_memory(
                        "question", f"answer_{choice.choice}", "OK",
                    )
                    current = await store.current_context(principal, cid)
                    answer_topic_id = current.get("current_topic_id")
                    answer_trip_id = current.get("current_trip_id")
                    confirmation = choice.confirmation

                    async def memory_answer_stream():
                        trace_saved = False
                        persisted = False
                        persist_attempted = False
                        recorder = TurnRecorder()
                        recorder.assistant(confirmation)

                        async def persist_answer() -> None:
                            nonlocal persisted, persist_attempted
                            persist_attempted = True
                            task = asyncio.create_task(finish(
                                principal, cid, tix, recorder.rows,
                                answer_topic_id, answer_trip_id,
                            ))
                            _background.add(task)
                            task.add_done_callback(_background.discard)
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(task), _PERSIST_WAIT_S,
                                )
                                persisted = True
                            except (TimeoutError, asyncio.CancelledError):
                                logger.warning(
                                    "[agent] turn persistence did not finish in time",
                                )

                        try:
                            yield ev.sse(ev.SESSION, {"session_id": cid, "turn_index": tix})
                            trace.mark_first_token()
                            yield ev.sse(
                                ev.TEXT_DELTA,
                                {"agent": "host", "delta": confirmation},
                            )
                            await persist_answer()
                            trace.set_outcome("completed")
                            await _persist_turn_trace(trace, trace_store)
                            trace_saved = True
                            await finalize_resume_task(completed_task_status())
                            done_data = {"reason": "completed"}
                            if paused_task is not None:
                                done_data["paused_task"] = task_payload(paused_task)
                            yield ev.sse(ev.DONE, done_data)
                        except asyncio.CancelledError:
                            reason = active.reason or "disconnected"
                            await finalize_resume_task(
                                _canceled_task_status(reason),
                            )
                            if not persisted and not persist_attempted:
                                await persist_answer()
                            trace.set_outcome(_cancel_trace_outcome(reason))
                            if not trace_saved:
                                await _persist_turn_trace(trace, trace_store)
                                trace_saved = True
                            raise
                        except SessionStoreUnavailable as exc:
                            trace.set_outcome("error", exc.code)
                            if not trace_saved:
                                await _persist_turn_trace(trace, trace_store)
                                trace_saved = True
                            yield ev.sse(
                                ev.ERROR, {"code": exc.code, "message": exc.message},
                            )
                        finally:
                            if not task_finalized and active.reason is not None:
                                await finalize_resume_task(
                                    _canceled_task_status(active.reason),
                                )
                            if not persisted and not persist_attempted:
                                await persist_answer()
                            if not trace_saved:
                                if trace.outcome is None:
                                    trace.set_outcome(
                                        _cancel_trace_outcome(active.reason),
                                    )
                                await _persist_turn_trace(trace, trace_store)

                    return StreamingResponse(
                        _pumped_stream(
                            memory_answer_stream(), active, trace, trace_store,
                        ),
                        media_type="text/event-stream",
                        headers={
                            "Cache-Control": "no-cache",
                            "X-Accel-Buffering": "no",
                        },
                    )
                # Not an answer: ask once, keep both, and continue this turn.
                trace.record_memory("question", "closed_unanswered", "SKIPPED")

            forget_preview = forget_requests(message)
            try:
                suppressed_now = await memory_store.suppressed_categories(principal)
            except Exception:  # noqa: BLE001
                suppressed_now = set()
            preview_categories = {
                category
                for request in forget_preview
                for category in request.categories
            }
            excluded_parse_categories = set(suppressed_now) | preview_categories
            parse_clauses: list[Any] = []
            parse_llm = None
            parse_task: asyncio.Task | None = None

            async def _parse_fallback() -> list[Any]:
                with use_trace(trace):
                    return await parse_memories_with_llm(
                        parse_llm, message, clauses=parse_clauses,
                        excluded_categories=excluded_parse_categories,
                    )

            try:
                semantic_cfg = semantic_config(
                    getattr(memory_store, "semantic", None),
                )
                parse_llm = getattr(runner, "memory_llm", None)
                if semantic_cfg.get("llm_parse") and parse_llm is not None:
                    parse_clauses = parse_trigger_clauses(message)
            except Exception as exc:  # noqa: BLE001 - parse setup never blocks a turn
                logger.warning(
                    "[memory] parse task setup failed: %s", type(exc).__name__,
                )
            try:
                if hasattr(store, "resolver_context"):
                    resolver = TurnResolver(
                        store,
                        getattr(runner, "resolver_llm", None),
                        ResolverConfig(
                            confidence_threshold=runner.config.resolver_confidence_threshold,
                            timeout_s=runner.config.resolver_timeout_s,
                        ),
                        history_index=getattr(runner, "history_searcher", None),
                    )

                    async def resolve() -> TurnResolution:
                        with (
                            turn_index_context(tix),
                            use_trace(trace),
                            use_model_purpose("resolver"),
                        ):
                            return await resolver.resolve(
                                principal, cid, message=message, turn_index=tix,
                                history=turn.history, answer_to=req.answer_to,
                            )

                    resolver_task = asyncio.create_task(resolve())
                    TURN_REGISTRY.attach(active, resolver_task)
                    try:
                        # Give a resolver that can answer without I/O one turn
                        # before starting the optional memory parse model call.
                        await asyncio.sleep(0)
                        if not resolver_task.done() and parse_clauses:
                            parse_task = asyncio.create_task(_parse_fallback())
                        resolution = await resolver_task
                    except asyncio.CancelledError as exc:
                        resolver_error = exc
                        if parse_task is not None:
                            if not parse_task.done():
                                parse_task.cancel()
                            await asyncio.gather(parse_task, return_exceptions=True)
                        reason = active.reason
                        await finalize_resume_task(_canceled_task_status(reason))
                        TURN_REGISTRY.close(active)
                        if reason is not None:
                            terminal = _cancel_done_reason(reason) or "interrupted"
                            trace.set_outcome(_cancel_trace_outcome(reason))
                            await _persist_turn_trace(trace, trace_store)
                            return StreamingResponse(
                                _traced_stream(
                                    _terminal_stream(cid, terminal, tix), trace,
                                ),
                                media_type="text/event-stream",
                                headers={
                                    "Cache-Control": "no-cache",
                                    "X-Accel-Buffering": "no",
                                },
                            )
                        raise
                else:
                    resolution = TurnResolution(
                        intent=TurnIntent(
                            kind="continue", rewritten=message,
                            source="fallback", confidence=0.0,
                            trace={"model_used": False},
                        ),
                        topic=None,
                        topics=[],
                    )
            except BaseException as exc:
                resolver_error = exc
                raise
            finally:
                if (
                    parse_task is None
                    and resolver_error is None
                    and parse_clauses
                    and resolution is not None
                    and not resolution.paused
                ):
                    parse_task = asyncio.create_task(_parse_fallback())
                if parse_task is not None:
                    if (
                        resolver_error is not None
                        or (resolution is not None and resolution.paused)
                    ):
                        if not parse_task.done():
                            parse_task.cancel()
                        await asyncio.gather(parse_task, return_exceptions=True)
                    else:
                        try:
                            parsed_statements = await parse_task
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "[memory] parse fallback failed: %s",
                                type(exc).__name__,
                            )
                            parsed_statements = []

        if active.reason is not None:
            await finalize_resume_task(_canceled_task_status(active.reason))
            TURN_REGISTRY.close(active)
            terminal = _cancel_done_reason(active.reason) or "interrupted"
            trace.set_outcome(_cancel_trace_outcome(active.reason))
            await _persist_turn_trace(trace, trace_store)
            return StreamingResponse(
                _traced_stream(_terminal_stream(cid, terminal, tix), trace),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        current = await store.current_context(principal, cid)
        topic_id = current.get("current_topic_id")
        trip_id = current.get("current_trip_id")
        if resolution and resolution.topic:
            topic_id = resolution.topic.get("topic_id")
            trip_id = resolution.topic.get("trip_id")
        canonical_trip_id = current.get("current_trip_id")
        state_version = int(current.get("state_version") or 0)
        resolver_paused = bool(resolution is not None and resolution.paused)
        route_draft = None
        route_getter = getattr(store, "get_route_draft", None)
        if not resolver_paused and callable(route_getter):
            route_draft = await route_getter(principal, cid)

        async def save_route_draft(draft: dict[str, Any] | None) -> None:
            setter = getattr(store, "set_route_draft", None)
            clearer = getattr(store, "clear_route_draft", None)
            if not callable(setter) or not callable(clearer):
                return
            kwargs = {"turn_index": tix} if isinstance(store, MySQLConversationStore) else {}
            if draft is None:
                await clearer(principal, cid, **kwargs)
            else:
                await setter(principal, cid, draft, **kwargs)
        if route_choice_action is not None and route_draft is not None:
            artifact, prepared = route_choice_action
            try:
                draft = RouteDraft.model_validate(route_draft)
            except ValidationError:
                await save_route_draft(None)
                route_draft = None
            else:
                constraints = prepared["constraints"]
                destinations = list(prepared["destinations"])
                days_by_city = prepared["days_by_city"]
                synced = draft.model_dump(mode="json")
                synced.update({
                    "origin": constraints.get("origin"),
                    "destinations": destinations,
                    "days_total": constraints["days_total"],
                    "start_date": constraints["start_date"],
                    "end_date": constraints["end_date"],
                    "preferences": constraints.get("preferences"),
                    "days_per_city": [
                        days_by_city[city] for city in destinations
                    ],
                    "order": list(prepared["order"]),
                    "return_to_origin": constraints["return_to_origin"],
                    "travelers": constraints["travelers"],
                    "room_type": prepared.get("room_type") or draft.room_type,
                    "pending": None,
                    "pending_leg": None,
                    "pending_legs": [],
                    "pending_hotel_keys": [],
                    "date_error": None,
                })
                try:
                    updated_draft = RouteDraft.model_validate(synced)
                except ValidationError:
                    await save_route_draft(None)
                    route_draft = None
                else:
                    payload = updated_draft.model_dump(mode="json")
                    await save_route_draft(payload)
                    route_draft = payload
        if (
            route_draft is not None
            and resolution is not None
            and (
                resolution.switched
                or resolution.intent.kind in {"switch_topic", "new_topic"}
            )
        ):
            await save_route_draft(None)
            route_draft = None

        memory_outcome = ExplicitWriteOutcome()
        if resolver_paused:
            # The paused stream only shows the resolver question. Do not write
            # explicit memories silently on a turn whose reply never runs.
            trace.record_memory("explicit", "skipped_resolver_paused", "SKIPPED")
            if forget_preview:
                trace.record_memory("forget", "skipped_resolver_paused", "SKIPPED")
        elif (
            confirm_resume is None
            and route_choice_action is None
            and attraction_confirm_action is None
            and hotel_choice_action is None
        ):
            try:
                forget_outcome = await memory_store.apply_forget_requests(
                    principal, message,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[memory] forget request failed: %s", type(exc).__name__)
                forget_outcome = ForgetOutcome()
            try:
                with use_trace(trace):
                    memory_outcome = await memory_store.apply_explicit_detailed(
                        principal, message,
                        conversation_id=cid, turn_index=tix, trip_id=trip_id,
                        allow_questions=True,
                        blocked_categories=set(forget_outcome.categories),
                        parsed_statements=parsed_statements,
                        llm=getattr(runner, "memory_llm", None),
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[memory] explicit write failed: %s", type(exc).__name__)
        for note in memory_outcome.trace:
            trace.record_memory(
                str(note.get("relation") or ""),
                str(note.get("action") or ""),
                str(note.get("status") or "OK"),
            )
        memory_question = None
        if memory_outcome.questions:
            memory_question = memory_outcome.questions[0]
            for _extra in memory_outcome.questions[1:]:
                trace.record_memory(
                    _extra.kind, "skipped_multiple_questions", "SKIPPED",
                )
        explicit_memories: list[Any] = list(memory_outcome.applied)
        memory_ack = _memory_ack(explicit_memories)
        suppressed_labels: list[str] = []
        category_labels = {
            "diet": "饮食", "mobility": "行动能力", "home": "常住地",
            "companion": "同行", "pace": "节奏", "interest": "兴趣",
        }
        skipped_suppressed = list(dict.fromkeys([
            *memory_outcome.suppressed_categories,
            *memory_outcome.blocked_categories,
        ]))
        if skipped_suppressed:
            suppressed_labels = [
                category_labels.get(cat, cat) for cat in skipped_suppressed
            ]
            memory_ack = (
                memory_ack + (" " if memory_ack else "")
                + f"按你的要求未记录：{'、'.join(suppressed_labels)}。"
            )
        host_note = memory_ack + "".join(forget_outcome.notes)

        if not resolver_paused:
            try:
                active_memories = await memory_store.active_for_context(
                    principal, trip_id=trip_id,
                    query=(resolution.intent.rewritten if resolution else message) or message,
                    search=getattr(runner, "history_searcher", None),
                    budget_tokens=runner.config.memory_context_tokens,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[memory] context load failed: %s", type(exc).__name__)
                active_memories = []
            memory_context = _memory_context(active_memories)

            retrieved_snippets = ""
            if (
                confirm_resume is None
                and resolution is not None
                and resolution.intent.needs_history
            ):
                query = resolution.intent.rewritten or message
                try:
                    retrieved_snippets = await runner.history_searcher.history_text(
                        principal, query, topic_id=topic_id,
                    )
                    resolution.intent.trace["history_pre_retrieval"] = "ok"
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[search] history pre-retrieval failed: %s", type(exc).__name__)
                    retrieved_snippets = (
                        "ERROR：历史检索暂不可用，不能据此断言没有相关旧对话。"
                    )
                    resolution.intent.trace["history_pre_retrieval"] = "error"

            delegated = []
            for spec in await runner.available_delegates(principal):
                desc = AgentConfig.load(spec.target).description or spec.description
                if hasattr(runner.host, "registry"):
                    skill_descriptions = [
                        skill.description
                        for skill in runner.host.registry.skills_for(spec.target)
                    ]
                    if skill_descriptions:
                        desc += "；可用能力：" + "；".join(skill_descriptions)
                delegated.append((spec.name, desc))
            system_prompt = build_system_prompt([], delegated)
            if superseded:
                system_prompt += (
                    "\n\n上一轮在执行中被用户的新消息打断；其结果基于旧约束，"
                    "除非仍然适用，不要直接沿用。"
                )
            if resume_task is not None:
                system_prompt += (
                    f"\n\n继续已暂停的任务“{resume_task['origin_text']}”；"
                    "先前的工具调用与结果已在上文；请考虑插入的对话；"
                    "不要重复已完成的搜索。"
                )

            assembly = None
            if confirm_resume is None and resolution is not None:
                topics = list(resolution.topics)
                if resolution.topic:
                    existing = next(
                        (
                            i for i, topic in enumerate(topics)
                            if topic.get("topic_id") == resolution.topic.get("topic_id")
                        ),
                        None,
                    )
                    enriched_topic = {
                        **resolution.topic,
                        "travel_state": current.get("travel_state"),
                        "start_date": current.get("trip_start_date"),
                        "end_date": current.get("trip_end_date"),
                    }
                    if existing is None:
                        topics.insert(0, enriched_topic)
                    else:
                        topics[existing] = enriched_topic
                else:
                    enriched_topic = None
                artifact_cards = (
                    await store.artifact_cards(principal, cid)
                    if hasattr(store, "artifact_cards") else []
                )
                with turn_index_context(tix):
                    assembly = assemble_topic_context(
                        turn.history,
                        system_prompt=system_prompt,
                        user_message=message,
                        intent=resolution.intent,
                        current_topic=enriched_topic,
                        topics=topics,
                        travel_state=current.get("travel_state"),
                        artifact_cards=artifact_cards,
                        memory_context=memory_context,
                        retrieved_snippets=retrieved_snippets,
                        budget_tokens=runner.config.context_budget_tokens,
                    )
                    if enriched_topic and assembly.evicted_current_rows:
                        with use_trace(trace), use_model_purpose("memory_topic"):
                            schedule_topic_summary(
                                store,
                                getattr(runner, "resolver_llm", None),
                                user_id=principal,
                                conversation_id=cid,
                                topic=enriched_topic,
                                evicted_rows=assembly.evicted_current_rows,
                                travel_state=current.get("travel_state"),
                                char_cap=runner.config.topic_summary_char_cap,
                            )
                messages = assembly.messages
            else:
                messages = assemble_context(
                    turn.history,
                    system_prompt=system_prompt,
                    user_message=message,
                    memory_context=memory_context,
                    retrieved_snippets=retrieved_snippets,
                    budget_tokens=runner.config.context_budget_tokens,
                )
            run_context = {
                "user_id": principal,
                "conversation_id": cid,
                "turn_index": tix,
                "travel_state": current.get("travel_state"),
                "state_version": state_version,
                "previous_itinerary": current.get("previous_itinerary"),
                "current_trip_id": canonical_trip_id,
                "topic_id": topic_id,
                "trip_id": trip_id,
                "user_text": message,
                "answer_to": req.answer_to,
                "intent": resolution.intent.model_dump(mode="json") if resolution else None,
                "rewritten": resolution.intent.rewritten if resolution else message,
                "refresh": req.refresh,
                "history_message_count": (
                    assembly.history_message_count if assembly is not None else None
                ),
                "resume_task": (
                    {
                        "task_id": resume_task["task_id"],
                        "origin_text": resume_task["origin_text"],
                        "note": req.message.strip() if req.message else None,
                        "planner": resume_task.get("planner"),
                    }
                    if resume_task is not None else None
                ),
                "planner_checkpoint": active.planner_checkpoint,
                "route_draft": route_draft,
                "save_route_draft": save_route_draft,
            }
            if route_choice_action is not None:
                run_context["route_choice_call"] = route_choice_action[1]["call"]
                run_context["route_choice_artifact_id"] = route_choice_action[0].get("id")
                run_context["route_choice_route_index"] = req.route_choice.route_index
            if attraction_confirm_action is not None:
                run_context["hotel_recommend_call"] = attraction_confirm_action[1]["call"]
            if hotel_choice_action is not None:
                run_context["final_itinerary_call"] = hotel_choice_action[1]["call"]
                run_context["final_plan"] = hotel_choice_action[1]["final_plan"]

        async def _persist_shielded(recorder_rows: list[dict[str, Any]]) -> bool:
            task = asyncio.create_task(
                finish(principal, cid, tix, recorder_rows, topic_id, trip_id)
            )
            _background.add(task)
            task.add_done_callback(_background.discard)
            try:
                await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
                return True
            except (TimeoutError, asyncio.CancelledError):
                logger.warning("[agent] turn persistence did not finish in time")
                return False

        if resolution is not None and resolution.paused:
            intent = resolution.intent
            ambiguity = intent.ambiguity

            async def paused_stream():
                trace_saved = False
                persisted = False
                persist_attempted = False
                try:
                    yield ev.sse(ev.SESSION, {"session_id": cid, "turn_index": tix})
                    yield ev.sse(ev.INTENT, resolution.event())
                    yield ev.sse(ev.NEED_INPUT, ev.normalize_need_input({
                        "question": ambiguity.question if ambiguity else "请选择",
                        "options": ambiguity.options if ambiguity else [],
                        "field": "topic_mode",
                    }))
                    await finish(principal, cid, tix, [], topic_id, trip_id)
                    persisted = True
                    trace.set_outcome("need_input")
                    await _persist_turn_trace(trace, trace_store)
                    trace_saved = True
                    await finalize_resume_task(completed_task_status())
                    done_data = {"reason": "need_input"}
                    if paused_task is not None:
                        done_data["paused_task"] = task_payload(paused_task)
                    yield ev.sse(ev.DONE, done_data)
                except asyncio.CancelledError:
                    reason = active.reason or "disconnected"
                    await finalize_resume_task(_canceled_task_status(reason))
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_shielded(recorder_rows=[])
                    trace.set_outcome(_cancel_trace_outcome(reason))
                    if not trace_saved:
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                    raise
                finally:
                    if not task_finalized and active.reason is not None:
                        await finalize_resume_task(_canceled_task_status(active.reason))
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_shielded(recorder_rows=[])
                    if not trace_saved:
                        if trace.outcome is None:
                            trace.set_outcome(_cancel_trace_outcome(active.reason))
                        await _persist_turn_trace(trace, trace_store)

            return StreamingResponse(
                _pumped_stream(paused_stream(), active, trace, trace_store),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        async def stream():
            recorder = TurnRecorder()
            persisted = False
            persist_attempted = False
            extraction_scheduled = False
            trace_saved = False

            async def persist() -> None:
                nonlocal persisted, persist_attempted
                persist_attempted = True
                _skip_unfinished_tool_calls(recorder.rows)
                persisted = await _persist_shielded(recorder.rows)

            async def persist_trace() -> None:
                nonlocal trace_saved
                await _persist_turn_trace(trace, trace_store)
                trace_saved = True

            try:
                yield ev.sse(ev.SESSION, {"session_id": cid, "turn_index": tix})
                if resolution is not None:
                    yield ev.sse(ev.INTENT, resolution.event())
                if confirm_resume is not None:
                    _, pending = confirm_resume
                    confirm_started = time.monotonic()
                    if req.confirm.approve:
                        confirmed_tool = tool_name(pending["plugin"], pending["tool"])
                        outcome = await runner.host.call(
                            confirmed_tool,
                            pending.get("args") or {},
                            mount="main",
                            user_id=principal,
                            conversation_id=cid,
                            confirmed=True,
                        )
                    else:
                        confirmed_tool = tool_name(pending["plugin"], pending["tool"])
                        outcome = failure(ToolStatus.DENIED, "用户取消了该写操作")
                    trace.record_tool(
                        confirmed_tool,
                        str(outcome.status),
                        int((time.monotonic() - confirm_started) * 1000),
                        "main",
                    )
                    for index in range(len(messages) - 1, -1, -1):
                        if messages[index].get("role") == "tool" and \
                                messages[index].get("tool_call_id") == req.confirm.call_id:
                            messages[index] = {
                                "role": "tool",
                                "tool_call_id": req.confirm.call_id,
                                "content": outcome.content,
                            }
                            break
                    await store.replace_tool_result(
                        principal, cid, req.confirm.call_id,
                        content=outcome.content, summary=outcome.summary,
                        status=str(outcome.status), duration_ms=outcome.duration_ms,
                    )
                    yield ev.sse(ev.TOOL_RESULT, {
                        "call_id": req.confirm.call_id, "status": str(outcome.status),
                        "summary": outcome.summary, "duration_ms": outcome.duration_ms,
                        "error_code": outcome.error_code,
                    })
                async with aclosing(
                    runner.run(messages, recorder, context=run_context),
                ) as runner_events:
                    async for event, data in runner_events:
                        if event == ev.NEED_INPUT:
                            data = ev.normalize_need_input(data)
                        if event == ev.TEXT_DELTA:
                            trace.mark_first_token()
                        if event == ev.NEED_INPUT:
                            pending = {
                                "topic_id": topic_id,
                                "slot": data.get("field"),
                                "question": data.get("question"),
                                "options": data.get("options") or [],
                                "input_type": data["input_type"],
                            }
                            for key in (
                                "min", "max", "travelers", "room_type",
                                "max_travelers", "room_types",
                                "option_sources",
                            ):
                                if key in data:
                                    pending[key] = data[key]
                            if isinstance(store, MySQLConversationStore):
                                await store.set_pending_need_input(
                                    principal, cid, pending, turn_index=tix,
                                )
                            else:
                                await store.set_pending_need_input(
                                    principal, cid, pending,
                                )
                        elif event == ev.CONFIRM_REQUIRED:
                            if isinstance(store, MySQLConversationStore):
                                await store.set_pending_confirm(
                                    principal, cid, {
                                        "call_id": data["call_id"],
                                        "plugin": data["plugin"],
                                        "tool": data["tool"],
                                        "args": data.get("args") or {},
                                    }, turn_index=tix,
                                )
                            else:
                                await store.set_pending_confirm(principal, cid, {
                                    "call_id": data["call_id"],
                                    "plugin": data["plugin"],
                                    "tool": data["tool"],
                                    "args": data.get("args") or {},
                                })
                        if event == ev.ARTIFACT:
                            fields = {
                                k: data[k]
                                for k in ("id", "renderer", "title", "data", "provenance")
                            }
                            provenance = {
                                **(fields.get("provenance") or {}),
                                "trip_id": canonical_trip_id,
                                "state_version": state_version,
                                "constraints": constraints_fingerprint(
                                    str(fields.get("renderer") or ""),
                                    current.get("travel_state"),
                                ),
                            }
                            fields["provenance"] = provenance
                            await store.save_artifact(
                                principal, cid, tix, data.get("call_id") or "",
                                Artifact(**fields),
                            )
                            yield ev.sse(ev.ARTIFACT, {**data, "provenance": provenance})
                            continue
                        if event == ev.DONE:
                            ack_appended = _append_assistant_note(recorder, host_note)
                            if ack_appended:
                                trace.mark_first_token()
                                yield ev.sse(
                                    ev.TEXT_DELTA,
                                    {"agent": "host", "delta": "\n\n" + host_note},
                                )
                            if explicit_memories:
                                yield ev.sse(ev.MEMORY_APPLIED, [
                                    {
                                        "id": item.id,
                                        "category": item.category,
                                        "value": item.value,
                                        "text": human_value(item.category, item.value),
                                    }
                                    for item in explicit_memories
                                ])
                            pending_busy = False
                            getter = getattr(store, "get_pending_need_input", None)
                            setter = getattr(
                                store, "set_pending_memory_question", None,
                            )
                            if callable(getter):
                                try:
                                    pending_busy = (
                                        await getter(principal, cid)
                                    ) is not None
                                except Exception:  # noqa: BLE001
                                    pending_busy = False
                            merge_question_emitted = False
                            if (
                                not had_pending_memory_question
                                and not resolver_paused
                                and not pending_busy
                                and callable(setter)
                                and hasattr(memory_store, "claim_open_merge_question")
                            ):
                                merge_payload = None
                                try:
                                    merge_payload = (
                                        await memory_store.claim_open_merge_question(
                                            principal,
                                        )
                                    )
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning(
                                        "[memory] merge question claim failed: %s",
                                        type(exc).__name__,
                                    )
                                if merge_payload is not None:
                                    try:
                                        stored = bool(await setter(
                                            principal, cid, merge_payload,
                                        ))
                                    except Exception as exc:  # noqa: BLE001
                                        logger.warning(
                                            "[memory] merge question store failed: %s",
                                            type(exc).__name__,
                                        )
                                        stored = False
                                    if stored:
                                        yield ev.sse(ev.NEED_INPUT, ev.normalize_need_input({
                                            "question": merge_payload.get("question") or "",
                                            "options": merge_payload.get("options") or [],
                                            "field": "memory",
                                        }))
                                        trace.record_memory(
                                            str(
                                                merge_payload.get("relation")
                                                or "merge"
                                            ),
                                            "asked",
                                            "OK",
                                        )
                                        merge_question_emitted = True
                                    else:
                                        release = getattr(
                                            memory_store,
                                            "release_merge_question",
                                            None,
                                        )
                                        if (
                                            callable(release)
                                            and merge_payload.get("question_id")
                                        ):
                                            try:
                                                await release(
                                                    principal,
                                                    merge_payload["question_id"],
                                                )
                                            except Exception:  # noqa: BLE001
                                                pass
                            if memory_question is not None and not merge_question_emitted:
                                if pending_busy or not callable(setter):
                                    trace.record_memory(
                                        memory_question.kind,
                                        "skipped_resolver_pending"
                                        if pending_busy else "skipped_unavailable",
                                        "SKIPPED",
                                    )
                                else:
                                    stored = False
                                    try:
                                        question_category = next(
                                            (
                                                item.category
                                                for item in explicit_memories
                                                if item.id == memory_question.new_id
                                            ),
                                            "",
                                        )
                                        stored = bool(await setter(
                                            principal, cid,
                                            memory_question.pending_payload(
                                                conversation_id=cid,
                                                turn_index=tix,
                                                category=question_category,
                                            ),
                                        ))
                                    except Exception as exc:  # noqa: BLE001
                                        logger.warning(
                                            "[memory] pending question store failed: %s",
                                            type(exc).__name__,
                                        )
                                    if stored:
                                        yield ev.sse(
                                            ev.NEED_INPUT,
                                            ev.normalize_need_input(
                                                memory_question.event_payload(),
                                            ),
                                        )
                                        trace.record_memory(
                                            memory_question.kind, "asked", "OK",
                                        )
                                    else:
                                        trace.record_memory(
                                            memory_question.kind,
                                            "skipped_resolver_pending",
                                            "SKIPPED",
                                        )
                            await persist()
                            trace.set_outcome_from_reason(
                                str(data.get("reason") or "completed")
                            )
                            await persist_trace()
                            await finalize_resume_task(completed_task_status())
                            done_data = dict(data)
                            if paused_task is not None:
                                done_data["paused_task"] = task_payload(paused_task)
                            yield ev.sse(event, done_data)
                            if (
                                not extraction_scheduled
                                and not explicit_memories
                                and not forget_outcome.categories
                                and not memory_outcome.suppressed_categories
                            ):
                                extraction_scheduled = True
                                with use_model_purpose("memory_extract"):
                                    schedule_memory_extraction(
                                        memory_store,
                                        getattr(runner, "memory_llm", None),
                                        user_id=principal, user_text=message,
                                        assistant_text=recorder.full_text,
                                        conversation_id=cid, turn_index=tix,
                                        trip_id=trip_id,
                                    )
                            return
                        yield ev.sse(event, data)
            except TurnFenced:
                reason = "interrupted"
                await finalize_resume_task("CANCELED")
                if not persisted:
                    await persist()
                trace.set_outcome(reason)
                await persist_trace()
                yield ev.sse(ev.DONE, {"reason": reason})
                return
            except asyncio.CancelledError:
                cancel_reason = active.reason or "disconnected"
                await finalize_resume_task(_canceled_task_status(cancel_reason))
                if not persisted:
                    await persist()
                trace.set_outcome(_cancel_trace_outcome(cancel_reason))
                if not trace_saved:
                    await persist_trace()
                raise
            except SessionStoreUnavailable as exc:
                trace.set_outcome("error", exc.code)
                if not trace_saved:
                    await persist_trace()
                yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
            except Exception as exc:  # noqa: BLE001 - LLM / unexpected failure ends the turn visibly
                logger.warning("[agent] turn failed: %s", type(exc).__name__, exc_info=True)
                await finalize_resume_task("FAILED")
                if not persisted and recorder.rows:
                    await persist()
                trace.set_outcome("error", "llm_error")
                if not trace_saved:
                    await persist_trace()
                yield ev.sse(ev.ERROR, _llm_error(exc))
            finally:
                if not task_finalized and active.reason is not None:
                    await finalize_resume_task(_canceled_task_status(active.reason))
                if not persisted and not persist_attempted and recorder.rows:
                    await persist()
                if not trace_saved:
                    if trace.outcome is None:
                        trace.set_outcome(_cancel_trace_outcome(active.reason))
                    await _persist_turn_trace(trace, trace_store)

        return StreamingResponse(
            _pumped_stream(stream(), active, trace, trace_store),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    except BaseException:
        await rollback_claimed_task()
        if not active.finished:
            if active.task is not None and not active.task.done():
                active.task.cancel()
            TURN_REGISTRY.close(active)
        raise


@router.post("/chat/cancel", dependencies=[Depends(require_csrf)])
async def cancel_agent_turn(
    payload: CancelTurnRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    """Cancel the current server-owned turn without disconnecting its SSE client."""
    await store.current_context(principal, payload.session_id)
    active = TURN_REGISTRY.get(payload.session_id)
    if active is None:
        return {"cancelled": False, "turn_index": None}
    turn_index = active.turn_index
    TURN_REGISTRY.cancel(active, "stopped")
    return {"cancelled": True, "turn_index": turn_index}


@router.get("/metrics", dependencies=[Depends(require_csrf)])
async def agent_metrics(
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[TurnTraceStore, Depends(get_trace_store)],
    days: int = Query(default=7, ge=1, le=365),
):
    """Return the caller's own turn aggregates for the trailing day window."""
    rows = await store.rows(user_id=principal, days=days)
    return {"days": days, **aggregate_traces(rows)}
