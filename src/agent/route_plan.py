"""Pure data model and pricing helpers for multi-city route comparison."""

from __future__ import annotations

import copy
import itertools
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RouteLookupStatus = Literal[
    "ok", "empty", "error", "rate_limited", "timeout", "auth", "skipped",
    "unavailable", "pending",
]
ROOM_TYPE_MAX_LENGTH = 20
RoomType = str

def draft_end_date(start: date, days_total: int, return_to_origin: bool) -> date:
    """Single source of truth for a draft's inclusive end date."""
    return start + timedelta(days=max(0, days_total - (1 if return_to_origin else 0)))


PREFERENCE_OPTIONS = [
    "经典景点｜第一次去，标志性景点都想看",
    "美食优先｜吃和逛并重",
    "轻松慢游｜少赶路，多留白",
    "人文历史｜博物馆、古迹、老街",
    "自然风光｜山水、公园、徒步",
    "拍照出片｜机位、观景、夜景",
]


def _city_name(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city


class RouteDraft(BaseModel):
    """Mutable-by-copy route constraints shared by the host and planner."""

    model_config = ConfigDict(extra="ignore")

    origin: str | None = None
    destinations: list[str] | None = None
    days_total: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    preferences: str | None = None
    days_per_city: list[int] | None = None
    order: list[str] | None = None
    return_to_origin: bool = True
    travelers: int = Field(default=1, ge=1, le=9)
    rooms: int | None = Field(default=None, ge=1, le=9)
    room_type: str = Field(default="大床房", min_length=1, max_length=ROOM_TYPE_MAX_LENGTH)
    party_confirmed: bool = False
    leg_overrides: dict[str, dict[str, Any]] | None = None
    pending: str | None = None
    pending_leg: str | None = None
    pending_legs: list[str] = Field(default_factory=list)
    pending_hotel_keys: list[list[str]] = Field(default_factory=list)
    pending_attraction_artifact_id: str | None = None
    pending_hotel_constraints: dict[str, Any] | None = None
    asked_legs: list[str] = Field(default_factory=list)
    many_legs_asked: bool = False
    hotel_question_asked: bool = False
    suppress_missing_questions: bool = False
    date_error: str | None = None
    answer_error: str | None = None
    destination_error: str | None = None
    notes: list[str] = Field(default_factory=list)

    @field_validator("origin", mode="before")
    @classmethod
    def _normalize_origin(cls, value: Any) -> Any:
        return _city_name(value)

    @field_validator("room_type", mode="before")
    @classmethod
    def _normalize_room_type(cls, value: Any) -> Any:
        if value is None:
            return "大床房"
        if not isinstance(value, str):
            raise ValueError("房型必须是字符串")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("房型不能为空")
        if len(cleaned) > ROOM_TYPE_MAX_LENGTH:
            raise ValueError(f"房型不能超过 {ROOM_TYPE_MAX_LENGTH} 个字符")
        return cleaned

    @field_validator("destinations", "order", mode="before")
    @classmethod
    def _normalize_city_list(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("城市列表必须是数组")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("城市名必须是字符串")
            city = _city_name(item)
            if city and city not in out:
                out.append(city)
        return out

    @field_validator("days_per_city", mode="before")
    @classmethod
    def _validate_days_per_city(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("每城天数必须是整数数组")
        if any(type(item) is not int or item < 1 for item in value):
            raise ValueError("每城天数必须是不小于 1 的整数")
        return list(value)

    @model_validator(mode="after")
    def _normalize_and_validate_destinations(self) -> "RouteDraft":
        destinations = list(self.destinations or [])
        if self.origin:
            removed = [city for city in destinations if city == self.origin]
            destinations = [city for city in destinations if city != self.origin]
            if removed:
                note = f"已忽略与出发地相同的城市：{self.origin}"
                if note not in self.notes:
                    self.notes.append(note)
        self.destinations = destinations if self.destinations is not None else None
        if self.days_per_city is not None and len(self.days_per_city) != len(destinations):
            raise ValueError("每城天数的数量必须与目的地数量一致")
        if self.order is not None and (
            len(self.order) != len(destinations)
            or set(self.order) != set(destinations)
        ):
            invalid = "→".join(self.order) or "空"
            self.order = None
            note = f"已忽略无效的游玩顺序：{invalid}"
            if note not in self.notes:
                self.notes.append(note)
        if self.start_date is not None and self.days_total is not None:
            self.end_date = draft_end_date(
                self.start_date, self.days_total, self.return_to_origin,
            )
        return self


class Question(BaseModel):
    kind: str
    question: str
    options: list[str] = Field(default_factory=list)
    input_type: Literal["text", "date", "date_range", "party"] = "text"
    min: str | None = None
    max: str | None = None
    option_sources: list[list[dict[str, Any]]] | None = None


def with_route_feedback(question: Question, draft: RouteDraft) -> Question:
    """Attach feedback already recorded on a typed draft to its next question."""
    feedback = draft.answer_error or draft.date_error
    if (
        question.kind == "destinations"
        and draft.destination_error
        and not draft.answer_error
    ):
        feedback = draft.destination_error
    if not feedback:
        return question
    feedback = feedback.strip().rstrip("。")
    if question.kind == "too_few_days" and draft.date_error and not draft.answer_error:
        text = f"{feedback}。{question.question}"
    elif any(marker in feedback for marker in (
        "输入或用日历选择",
        "重新输入",
        "重新选择",
        "重试",
        "请直接输入",
        "还缺",
        "请换一个城市",
        "请直接告诉",
        "请点上面的选项",
        "或按「",
    )):
        text = f"{question.question}{feedback}。"
    else:
        text = f"{question.question}{feedback}，请重新选择。"
    return question.model_copy(update={"question": text})


def next_question(draft: RouteDraft, today: date) -> Question | None:
    """Adapt the semantic question planner to the legacy route planner DTO."""
    from .semantic.questions import plan_route_question

    structural = draft.model_copy(update={
        "answer_error": None,
        "date_error": None,
    })
    planned = plan_route_question(structural, today)
    if planned is None:
        return None
    question = Question(
        kind=planned.field.removeprefix("route_"),
        question=planned.question,
        options=list(planned.options),
        input_type=planned.input_type,
        min=planned.min,
        max=planned.max,
    )
    return with_route_feedback(question, draft)


@dataclass(frozen=True)
class DateAnswerCheck:
    answer: dict[str, Any] | None = None
    feedback: str | None = None
    partial: dict[str, Any] | None = None


class RouteLeg(BaseModel):
    key: str
    origin: str
    dest: str
    date: str
    mode: Literal["flight", "train", "user", "missing"] = "flight"
    status: RouteLookupStatus = "empty"
    price_cny: int | float | None = None
    carrier: str = ""
    dep_time: str = ""
    arr_time: str = ""
    dep_place: str = ""
    arr_place: str = ""
    duration_min: int | float | None = None
    url: str = ""
    source: str = ""
    demo: bool = False
    cached: bool = False
    message: str = ""


class RouteStay(BaseModel):
    city: str
    checkin: str
    checkout: str
    nights: int
    status: RouteLookupStatus = "empty"
    price_cny_per_night: int | float | None = None
    total_cny: int | float | None = None
    hotels: list[dict[str, Any]] = Field(default_factory=list)
    source: str = ""
    demo: bool = False
    cached: bool = False
    message: str = ""


class RouteCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int
    rank: int | None = None
    complete: bool = False
    order: list[str]
    flight_cny: int | float | None = None
    hotel_cny: int | float | None = None
    total_cny: int | float | None = None
    partial_cny: int | float = 0
    legs: list[RouteLeg] = Field(default_factory=list)
    stays: list[RouteStay] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    travelers: int = 1
    rooms: int = 1
    room_type: str = "大床房"
    return_to_origin: bool = True
    dropped: bool = False


class RouteQueryResult(BaseModel):
    """Normalized result for one flight or hotel query."""

    status: RouteLookupStatus = "ok"
    price_cny: int | float | None = None
    carrier: str = ""
    dep_time: str = ""
    arr_time: str = ""
    dep_place: str = ""
    arr_place: str = ""
    duration_min: int | float | None = None
    url: str = ""
    hotels: list[dict[str, Any]] = Field(default_factory=list)
    source: str = ""
    demo: bool = False
    cached: bool = False
    message: str = ""


@dataclass(frozen=True)
class QueryPlan:
    flights: list[tuple[str, str, str]]
    hotels: list[tuple[str, str, str]]

    @property
    def flight_keys(self) -> list[tuple[str, str, str]]:
        return self.flights

    @property
    def hotel_keys(self) -> list[tuple[str, str, str]]:
        return self.hotels

    @property
    def flight_queries(self) -> list[tuple[str, str, str]]:
        return self.flights

    @property
    def hotel_queries(self) -> list[tuple[str, str, str]]:
        return self.hotels


def propose_splits(destinations: list[str], days_total: int) -> list[list[int]]:
    """Return up to three concrete allocations, keeping only distinct plans."""
    count = len(destinations)
    if count < 1 or days_total < count or count > 3:
        return []
    base, remainder = divmod(days_total, count)
    if count == 1:
        return [[days_total]]

    plans: list[list[int]] = []

    last = [base] * count
    last[-1] += remainder
    plans.append(last)

    first = [base] * count
    first[0] += remainder
    plans.append(first)

    spread = [base + (1 if index < remainder else 0) for index in range(count)]
    plans.append(spread)

    unique: list[list[int]] = []
    for plan in plans:
        if plan not in unique:
            unique.append(plan)
    return unique[:3]


def _split_option(destinations: list[str], split: list[int]) -> str:
    return " · ".join(
        f"{city} {days} 天" for city, days in zip(destinations, split, strict=True)
    )


def apply_leg_overrides(
    candidates: list[RouteCandidate],
    overrides: Mapping[str, Mapping[str, Any]] | None,
) -> list[RouteCandidate]:
    """Apply user choices to copies before any pricing or ranking happens."""
    configured = overrides or {}
    out: list[RouteCandidate] = []
    for candidate in candidates:
        item = copy.deepcopy(candidate)
        for leg in item.legs:
            override = configured.get(leg.key)
            if not isinstance(override, Mapping):
                continue
            mode = override.get("mode")
            if mode == "skip":
                item.dropped = True
            elif mode == "train":
                leg.mode = "train"
                leg.status = "empty"
                leg.price_cny = None
                leg.message = ""
            elif mode == "user":
                price = _amount(override.get("price_cny"))
                if price is not None:
                    leg.mode = "user"
                    leg.status = "ok"
                    leg.price_cny = price
                    leg.source = "user"
                    leg.demo = False
                    leg.cached = False
                    leg.message = "用户提供，非实时"
        out.append(item)
    return out


def build_candidates(draft: RouteDraft) -> list[RouteCandidate]:
    """Expand confirmed constraints into all requested city orders."""
    if not (
        draft.origin
        and draft.destinations
        and draft.start_date
        and draft.days_total
        and draft.days_per_city
    ):
        return []
    day_map = dict(zip(draft.destinations, draft.days_per_city, strict=True))
    orders = (
        [list(draft.order)]
        if draft.order
        else [list(order) for order in itertools.permutations(draft.destinations)]
    )
    start = draft.start_date
    rooms = draft.rooms if draft.rooms is not None else math.ceil(draft.travelers / 2)
    candidates: list[RouteCandidate] = []
    for index, order in enumerate(orders):
        if any(city not in day_map for city in order):
            continue
        elapsed = 0
        current = draft.origin
        legs: list[RouteLeg] = []
        stays: list[RouteStay] = []
        for city in order:
            leg_date = start + timedelta(days=elapsed)
            legs.append(RouteLeg(
                key=f"{current}-{city}-{leg_date.isoformat()}",
                origin=current,
                dest=city,
                date=leg_date.isoformat(),
            ))
            nights_for_city = day_map[city]
            stays.append(RouteStay(
                city=city,
                checkin=leg_date.isoformat(),
                checkout=(leg_date + timedelta(days=nights_for_city)).isoformat(),
                nights=nights_for_city,
            ))
            elapsed += nights_for_city
            current = city
        if draft.return_to_origin:
            return_date = start + timedelta(days=draft.days_total - 1)
            legs.append(RouteLeg(
                key=f"{current}-{draft.origin}-{return_date.isoformat()}",
                origin=current,
                dest=draft.origin,
                date=return_date.isoformat(),
            ))
            last = stays[-1]
            last.checkout = return_date.isoformat()
            last.nights = max(0, (return_date - date.fromisoformat(last.checkin)).days)
        candidates.append(RouteCandidate(
            index=index,
            order=order,
            legs=legs,
            stays=stays,
            travelers=draft.travelers,
            rooms=rooms,
            room_type=draft.room_type,
            return_to_origin=draft.return_to_origin,
        ))
    return candidates


def query_plan(candidates: list[RouteCandidate]) -> QueryPlan:
    """Collect each flight and required hotel key once, preserving first-seen order."""
    flights: list[tuple[str, str, str]] = []
    hotels: list[tuple[str, str, str]] = []
    seen_flights: set[tuple[str, str, str]] = set()
    seen_hotels: set[tuple[str, str, str]] = set()
    for candidate in candidates:
        for leg in candidate.legs:
            key = (leg.origin, leg.dest, leg.date)
            if key not in seen_flights:
                seen_flights.add(key)
                flights.append(key)
        for stay in candidate.stays:
            if stay.nights <= 0:
                continue
            key = (stay.city, stay.checkin, stay.checkout)
            if key not in seen_hotels:
                seen_hotels.add(key)
                hotels.append(key)
    return QueryPlan(flights=flights, hotels=hotels)


def _value(source: Any, key: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def _lookup(
    results: Mapping[Any, Any],
    key: tuple[str, str, str],
    kind: str,
) -> Any:
    nested = results.get(kind)
    if isinstance(nested, Mapping):
        found = nested.get(key)
        if found is not None:
            return found
    singular = kind[:-1] if kind.endswith("s") else kind
    prefixed = (singular, *key)
    if prefixed in results:
        return results[prefixed]
    if key in results:
        return results[key]
    joined = "-".join(key)
    return results.get(joined)


def _amount(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return int(number) if number.is_integer() else number


def _money(value: float | int) -> int | float:
    return int(value) if float(value).is_integer() else value


def _status(result: Any) -> str:
    if result is None:
        return "empty"
    if isinstance(result, (int, float)) and not isinstance(result, bool):
        return "ok"
    status = _value(result, "status", "ok")
    status = str(getattr(status, "value", status) or "error").lower()
    if status in {
        "ok", "empty", "error", "rate_limited", "timeout", "auth",
        "skipped", "unavailable", "pending",
    }:
        return status
    return "error"


def _message(result: Any, status: str) -> str:
    message = str(_value(result, "message", "") or "")
    if message:
        return message
    return {
        "empty": "未查到结果",
        "error": "查询失败",
        "rate_limited": "请求过于频繁，已暂停查询，请稍后重试",
        "timeout": "查询超时",
        "auth": "需要先连接授权",
        "unavailable": "查询来源不可用",
        "skipped": "无需查询",
        "pending": "查询中",
    }.get(status, "")


def _apply_price_result(
    candidate: RouteCandidate,
    results: Mapping[Any, Any],
    pending: set[tuple[str, ...]] | None = None,
) -> None:
    pending = pending or set()
    missing: list[str] = []
    flight_total = 0.0
    flight_failed = False

    for leg in candidate.legs:
        if leg.mode == "user" and leg.status == "ok" and leg.price_cny is not None:
            flight_total += float(leg.price_cny)
            continue
        requested_mode = "train" if leg.mode == "train" else "flight"
        raw = _lookup(
            results,
            (leg.origin, leg.dest, leg.date),
            "trains" if requested_mode == "train" else "flights",
        )
        status = _status(raw)
        price = (
            _amount(raw)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool)
            else _amount(_value(raw, "price_cny")) if raw is not None else None
        )
        if status == "ok" and price is None:
            status = "empty"
        if raw is None and (
            (requested_mode == "train" and (
                "train", leg.origin, leg.dest, leg.date,
            ) in pending)
            or (requested_mode == "flight" and (
                "flight", leg.origin, leg.dest, leg.date,
            ) in pending)
        ):
            status = "pending"
        if status == "ok":
            leg.mode = requested_mode
            leg.status = "ok"
            leg.price_cny = price
            leg.carrier = str(_value(raw, "carrier", "") or "")
            leg.dep_time = str(_value(raw, "dep_time", _value(raw, "depart", "")) or "")
            leg.arr_time = str(_value(raw, "arr_time", _value(raw, "arrive", "")) or "")
            leg.dep_place = str(_value(raw, "dep_place", _value(raw, "origin", "")) or "")
            leg.arr_place = str(_value(raw, "arr_place", _value(raw, "dest", "")) or "")
            leg.duration_min = _value(raw, "duration_min")
            leg.url = str(_value(raw, "url", _value(raw, "link", "")) or "")
            leg.source = str(_value(raw, "source", "") or "")
            leg.demo = bool(_value(raw, "demo", False))
            leg.cached = bool(_value(raw, "cached", False))
            leg.message = ""
            flight_total += float(price)
        elif status == "pending":
            leg.mode = requested_mode
            leg.status = "pending"
            leg.price_cny = None
            leg.message = "查询中"
            leg.source = ""
            leg.demo = False
            leg.cached = False
            flight_failed = True
        else:
            leg.mode = requested_mode if requested_mode == "train" else "missing"
            leg.status = status
            leg.price_cny = None
            leg.message = _message(raw, status)
            if requested_mode == "train" and status == "empty" and not _value(raw, "message", ""):
                leg.message = "未查到火车"
            leg.source = str(_value(raw, "source", "") or "")
            leg.demo = bool(_value(raw, "demo", False))
            leg.cached = bool(_value(raw, "cached", False))
            missing.append(leg.key)
            flight_failed = True

    candidate.missing = missing
    candidate.complete = not missing and not flight_failed
    candidate.flight_cny = (
        _money(flight_total * candidate.travelers) if candidate.complete else None
    )
    candidate.hotel_cny = None
    candidate.partial_cny = _money(flight_total * candidate.travelers)
    candidate.total_cny = candidate.partial_cny if candidate.complete else None


def rank(
    candidates: list[RouteCandidate],
    results: Mapping[Any, Any],
    *,
    pending: set[tuple[str, ...]] | None = None,
) -> list[RouteCandidate]:
    """Price routes and put complete routes first, ordered by total reference price."""
    priced = [copy.deepcopy(candidate) for candidate in candidates if not candidate.dropped]
    for candidate in priced:
        _apply_price_result(candidate, results, pending)
    if pending:
        # While lookups are still in flight keep the placeholder order stable
        # and withhold ranking labels until every query has returned.
        priced.sort(key=lambda item: item.index)
        for candidate in priced:
            candidate.rank = None
        return priced
    priced.sort(key=lambda item: (
        not item.complete,
        float(item.total_cny) if item.complete and item.total_cny is not None else math.inf,
        item.index,
    ))
    for position, candidate in enumerate(priced, start=1):
        candidate.rank = position
    return priced


def reprice_route_artifact(
    data: Mapping[str, Any],
    travelers: int,
    room_type: RoomType,
    *,
    rooms: int | None = None,
) -> dict[str, Any]:
    """Recompute per-route reference prices for a new party/room type.

    Pure: returns a deep copy and never mutates the input artifact data.
    Room type is recorded on the request but does not change current prices.
    """
    if not isinstance(data, Mapping):
        raise ValueError("路线卡片数据格式不正确")
    out = copy.deepcopy(dict(data))
    request = out.get("request")
    if not isinstance(request, dict):
        request = {}
        out["request"] = request
    rooms = rooms if rooms is not None else math.ceil(travelers / 2)
    request["travelers"] = travelers
    request["rooms"] = rooms
    request["room_type"] = room_type
    request["party_confirmed"] = True

    routes = out.get("routes")
    if not isinstance(routes, list):
        return out

    repriced: list[dict[str, Any]] = []
    original_index: dict[int, int] = {}
    for position, route in enumerate(routes):
        if not isinstance(route, dict):
            continue
        original_index[id(route)] = position
        legs = route.get("legs")
        legs = legs if isinstance(legs, list) else []
        if not legs:
            repriced.append(route)
            continue
        flight_total = 0.0
        complete = True
        for leg in legs:
            if not isinstance(leg, dict):
                complete = False
                continue
            status = str(leg.get("status") or "").lower()
            price = _amount(leg.get("price_cny"))
            if status == "ok" and price is not None:
                flight_total += float(price)
            else:
                complete = False
        partial = _money(flight_total * travelers)
        route["partial_cny"] = partial
        route["complete"] = complete
        if complete:
            route["flight_cny"] = _money(flight_total * travelers)
            route["hotel_cny"] = None
            route["total_cny"] = partial
        else:
            route["flight_cny"] = None
            route["hotel_cny"] = None
            route["total_cny"] = None
        repriced.append(route)

    def _sort_key(route: dict[str, Any]) -> tuple[Any, Any, Any]:
        complete = bool(route.get("complete"))
        total = route.get("total_cny")
        numeric_total = (
            float(total)
            if complete and isinstance(total, (int, float)) and not isinstance(total, bool)
            else math.inf
        )
        index = route.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            index = original_index.get(id(route), 0)
        return (not complete, numeric_total, index)

    repriced.sort(key=_sort_key)
    for position, route in enumerate(repriced, start=1):
        route["rank"] = position
    out["routes"] = repriced
    return out


def _display_money(value: Any) -> str:
    if value is None:
        return "未提供"
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.2f}".rstrip("0").rstrip(".")


def _clip(line: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(line) <= limit:
        return line
    if limit == 1:
        return "…"
    return line[:limit - 1] + "…"


def route_digest(
    draft: RouteDraft,
    routes: list[RouteCandidate],
) -> str:
    """Render a compact model-facing summary within the 1800-character budget."""
    footer = "卡片已展示明细，不要逐条复述；价格以卡片为准。"
    route_lines: list[str] = []
    for position, route in enumerate(routes, start=1):
        order = "→".join(route.order)
        if route.complete:
            price = f"交通参考价 ¥{_display_money(route.total_cny)}"
        else:
            price = f"不完整，已知 ¥{_display_money(route.partial_cny)}"
        parts = []
        for leg in route.legs:
            if leg.status == "ok" and leg.price_cny is not None:
                parts.append(f"{leg.origin}→{leg.dest} ¥{_display_money(leg.price_cny)}")
            else:
                reason = leg.message or "缺失"
                parts.append(f"{leg.origin}→{leg.dest} 缺失（{reason}）")
        missing = "、".join(
            leg.key for leg in route.legs if leg.status != "ok"
        )
        detail = "；".join(parts)
        if missing:
            detail += f"；缺失段：{missing}"
        route_lines.append(
            f"{route.rank or position}. {order} | {price} | {detail}",
        )

    lines = route_lines or ["没有可用路线"]
    available = 1800 - len(footer) - len(lines)
    if available < len(lines):
        available = len(lines)
    budget_each = max(1, available // max(1, len(lines)))
    rendered = [_clip(line, budget_each) for line in lines]
    body = "\n".join(rendered)
    if len(body) > 1800 - len(footer) - 1:
        body = body[:max(0, 1800 - len(footer) - 1)]
    return f"{body}\n{footer}"
