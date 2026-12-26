"""Pure helpers for host-generated multi-city itineraries."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time as clock_time, timedelta
from typing import Any

from pydantic import ValidationError

from src.models import Itinerary, PlanItem

from .route_plan import RouteDraft

MAX_ROUTE_CITIES = 3
MAX_TOTAL_DAYS = 30
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class CitySegment:
    city: str
    days: int
    start_date: date
    end_date: date
    start_index: int
    end_index: int


@dataclass(frozen=True)
class HotelStay:
    city: str
    checkin: str
    checkout: str
    nights: int


@dataclass(frozen=True)
class RouteItineraryPlan:
    origin: str | None
    order: list[str]
    days_per_city: dict[str, int]
    start_date: date
    end_date: date
    total_days: int
    preferences: str | None
    travelers: int
    return_to_origin: bool

    def segments(self) -> list[CitySegment]:
        segments: list[CitySegment] = []
        cursor = 0
        for city in self.order:
            days = self.days_per_city[city]
            start = self.start_date + timedelta(days=cursor)
            end = start + timedelta(days=days - 1)
            segments.append(CitySegment(
                city=city,
                days=days,
                start_date=start,
                end_date=end,
                start_index=cursor,
                end_index=cursor + days - 1,
            ))
            cursor += days
        return segments


def hotel_stays(plan: RouteItineraryPlan) -> list[HotelStay]:
    """Derive hotel check-in/out nights for a confirmed route plan.

    Matches the route candidate stay dates: non-final cities check out on the
    next city's arrival day; a returning trip checks out of the final city on
    the return day (which can leave zero nights for a one-day final city).
    """
    stays: list[HotelStay] = []
    segments = plan.segments()
    for index, segment in enumerate(segments):
        checkin = segment.start_date
        if index == len(segments) - 1 and plan.return_to_origin:
            checkout = plan.end_date
        else:
            checkout = segment.end_date + timedelta(days=1)
        nights = (checkout - checkin).days
        if nights <= 0:
            continue
        stays.append(HotelStay(
            city=segment.city,
            checkin=checkin.isoformat(),
            checkout=checkout.isoformat(),
            nights=nights,
        ))
    return stays


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _anchor_keyword_for_day(day: Any) -> str:
    items = _field(day, "items") or []
    for item in items:
        if str(_field(item, "type", "") or "").strip().lower() != "poi":
            continue
        name = str(_field(item, "name", "") or "").strip()
        if name:
            return name[:40]
    for item in items:
        item_type = str(_field(item, "type", "") or "").strip().lower()
        if item_type in {"transport", "meal", "stay"}:
            continue
        name = str(_field(item, "name", "") or "").strip()
        if name:
            return name[:40]
    return ""


def _itinerary_days(itinerary: Any) -> list[Any]:
    if isinstance(itinerary, Mapping) and isinstance(itinerary.get("days"), list):
        return list(itinerary.get("days") or [])
    return list(getattr(itinerary, "days", None) or [])


def itinerary_anchor_keywords(itinerary: Any) -> dict[str, str]:
    """Pick one deterministic landmark keyword per city from the itinerary.

    Prefers the first poi item's name on the city's first day; falls back to
    the first non-transport/meal/stay item when no poi exists.
    """
    anchors: dict[str, str] = {}
    for day in _itinerary_days(itinerary):
        city = _normalize_city(_field(day, "city"))
        if not city or city in anchors:
            continue
        keyword = _anchor_keyword_for_day(day)
        if keyword:
            anchors[city] = keyword
    return anchors


def itinerary_anchor_keyword_for_stay(
    itinerary: Any,
    city: str,
    checkin: str,
    checkout: str,
) -> str:
    """Pick the first usable landmark within one stay's half-open dates."""
    normalized_city = _normalize_city(city)
    start = _parse_date(checkin)
    end = _parse_date(checkout)
    if not normalized_city or start is None or end is None or start >= end:
        return ""
    for day in _itinerary_days(itinerary):
        if _normalize_city(_field(day, "city")) != normalized_city:
            continue
        day_date = _parse_date(_field(day, "date"))
        if day_date is None or not (start <= day_date < end):
            continue
        keyword = _anchor_keyword_for_day(day)
        if keyword:
            return keyword
    return ""


def itinerary_hotel_stays(
    itinerary: Any,
    *,
    return_to_origin: bool = True,
) -> list[HotelStay]:
    """Derive hotel nights from an itinerary artifact's daily city/date rows."""
    raw_days = (
        itinerary.get("days") if isinstance(itinerary, Mapping)
        else getattr(itinerary, "days", None)
    ) or []
    blocks: list[list[tuple[str, date]]] = []
    for day in raw_days:
        city = _normalize_city(_field(day, "city"))
        parsed = _parse_date(_field(day, "date"))
        if not city or parsed is None:
            continue
        if blocks and blocks[-1][0][0] == city:
            blocks[-1].append((city, parsed))
        else:
            blocks.append([(city, parsed)])
    stays: list[HotelStay] = []
    for index, block in enumerate(blocks):
        city = block[0][0]
        checkin = block[0][1]
        if index < len(blocks) - 1:
            checkout = blocks[index + 1][0][1]
        elif return_to_origin:
            checkout = block[-1][1]
        else:
            checkout = block[-1][1] + timedelta(days=1)
        nights = (checkout - checkin).days
        if nights <= 0:
            continue
        stays.append(HotelStay(
            city=city,
            checkin=checkin.isoformat(),
            checkout=checkout.isoformat(),
            nights=nights,
        ))
    return stays


def _hotel_link_value(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text.lower().startswith(("http://", "https://")):
        return ""
    return text


def _clock_minutes(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = clock_time.fromisoformat(text)
    except ValueError:
        return None
    return parsed.hour * 60 + parsed.minute


def _clock_text(minutes: int | None) -> str:
    if minutes is None:
        return ""
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"


def _transport_clocks(raw: Mapping[str, Any]) -> tuple[str, str, int | None]:
    """Return display/departure clock, arrival clock and absolute arrival minute.

    Route data uses local wall-clock strings. Same-day arrivals are kept as-is;
    an arrival clock earlier than departure is treated conservatively as a
    next-day arrival for activity filtering. Once the mod-24 text is handed to
    the workspace, existing clock semantics are retained.
    """
    departure = _clock_minutes(raw.get("dep_time"))
    explicit_arrival = _clock_minutes(raw.get("arr_time"))
    duration_value = raw.get("duration_min")
    duration: int | None = None
    if (
        isinstance(duration_value, (int, float))
        and not isinstance(duration_value, bool)
        and duration_value > 0
    ):
        duration = int(round(duration_value))

    arrival = explicit_arrival
    if arrival is None and departure is not None and duration is not None:
        arrival = departure + duration
    arrival_absolute: int | None = None
    if arrival is not None:
        arrival_absolute = arrival
        if departure is not None and arrival <= departure:
            arrival_absolute += 1_440
    if departure is None and arrival is None:
        return "", "", None
    depart_text = _clock_text(departure)
    arrive_text = _clock_text(arrival)
    return depart_text, arrive_text, arrival_absolute


def _flight_schedule_text(
    dep_time: str,
    dep_place: str,
    arr_time: str,
    arr_place: str,
) -> str:
    if dep_time:
        departure = f"{dep_time} {dep_place}".strip()
    elif dep_place:
        departure = f"出发待定（{dep_place}）"
    else:
        departure = "出发待定"
    if arr_time:
        arrival = f"{arr_time} {arr_place}".strip()
    elif arr_place:
        arrival = f"到达待定（{arr_place}）"
    else:
        arrival = "到达待定"
    return f"{departure} → {arrival}"


def _item_interval_minutes(item: PlanItem) -> tuple[int, int] | None:
    start = _clock_minutes(item.time)
    if start is None:
        return None
    duration = item.duration_min if isinstance(item.duration_min, int) else None
    if duration is None:
        end = _clock_minutes(item.end_time)
        if end is not None:
            duration = (end - start) % 1_440
    return start, max(0, duration or 0)


def _items_overlap(left: PlanItem, right: PlanItem) -> bool:
    a = _item_interval_minutes(left)
    b = _item_interval_minutes(right)
    if a is None or b is None:
        return False
    a_start, a_duration = a
    b_start, b_duration = b
    if a_duration == 0 and b_duration == 0:
        return a_start == b_start
    return a_start < b_start + b_duration and b_start < a_start + a_duration


def _day_has_capacity(day: Any, candidate: PlanItem) -> bool:
    return not any(_items_overlap(candidate, existing) for existing in day.items)


def _remaining_day_labels(day: Any) -> list[str]:
    preferred = [
        item.name.strip() for item in day.items
        if item.type == "poi" and isinstance(item.name, str) and item.name.strip()
    ]
    labels = preferred or [
        item.name.strip() for item in day.items
        if item.type not in {"transport", "stay"}
        and isinstance(item.name, str) and item.name.strip()
    ]
    return list(dict.fromkeys(labels))


def _relocate_or_drop_early_activities(
    days: list[Any],
    day_index: int,
    displaced: list[PlanItem],
) -> None:
    """Remove activities that cannot follow arrival; move them only to a
    later same-city day whose timed schedule has no overlap.
    """
    if not displaced:
        return
    source = days[day_index]
    added: dict[int, list[str]] = {}
    for item in displaced:
        target_index = None
        for index in range(day_index + 1, len(days)):
            candidate = days[index]
            if _normalize_city(candidate.city) != _normalize_city(source.city):
                continue
            if _day_has_capacity(candidate, item):
                target_index = index
                break
        if target_index is None:
            continue
        days[target_index].items.append(item)
        added.setdefault(target_index, []).append(item.name)

    # An arrival-day title/summary must describe what remains, never a removed
    # attraction. Keep relocated destinations explicit as supplementary items.
    labels = _remaining_day_labels(source)
    source.theme = (
        f"抵达日：{'—'.join(labels[:6])}" if labels else "抵达日"
    )
    for index, names in added.items():
        day = days[index]
        unique = list(dict.fromkeys(name.strip() for name in names if name.strip()))
        if not unique:
            continue
        suffix = f"补排：{'、'.join(unique[:6])}"
        day.theme = f"{day.theme.rstrip()} · {suffix}" if day.theme else suffix


def _itinerary_item_key(item: PlanItem) -> tuple[int, int]:
    minutes = _clock_minutes(item.time)
    return (1, 0) if minutes is None else (0, minutes)


def compose_final_itinerary(
    draft: Any,
    *,
    selected_hotels: list[Mapping[str, Any]],
    flights: list[Mapping[str, Any]],
) -> tuple[Itinerary, list[dict[str, Any]], list[dict[str, Any]]]:
    """Build the final itinerary from draft attractions + chosen hotels + flights."""
    payload = draft.model_dump() if hasattr(draft, "model_dump") else draft
    final = Itinerary.model_validate(payload)
    final = Itinerary.model_validate(final.model_dump())
    days = final.days

    def day_on(date_value: str, city_value: str | None = None) -> Any | None:
        lowered = _normalize_city(city_value or "")
        for day in days:
            if date_value and str(day.date or "") != date_value:
                continue
            if lowered and _normalize_city(day.city) != lowered:
                continue
            return day
        return None

    def day_for_flight(
        date_value: str,
        origin: str,
        dest: str,
        arrival_minutes: int | None,
    ) -> tuple[Any | None, bool]:
        """Return (day, is_actual_arrival_day).

        City-only fallback is legal only for an itinerary without flight
        dates. For dated flights it would attach a return leg to an earlier
        visit to the origin city and corrupt that day.
        """
        parsed_date = _parse_date(date_value)
        crosses_midnight = (
            arrival_minutes is not None and arrival_minutes >= 1_440
        )
        arrival_date = (
            (parsed_date + timedelta(days=1)).isoformat()
            if parsed_date is not None and crosses_midnight
            else date_value
        )
        if not date_value:
            return day_on("", dest), True
        if crosses_midnight:
            # The transport item lives on the calendar arrival day, while its
            # start/end clocks keep the real departure/arrival semantics.
            arrival_day = day_on(arrival_date, dest)
            if arrival_day is not None:
                return arrival_day, True
            departure_day = day_on(date_value, origin)
            if departure_day is not None:
                return departure_day, False
            fallback = day_on(arrival_date) or day_on(date_value)
            return (fallback or (days[0] if days else None)), False
        arrival_day = day_on(date_value, dest)
        if arrival_day is not None:
            return arrival_day, True
        departure_day = day_on(date_value, origin)
        if departure_day is not None:
            return departure_day, False
        return (day_on(date_value) or (days[0] if days else None)), False

    def day_for_undated(dest: str, origin: str) -> tuple[Any | None, bool]:
        destination_day = day_on("", dest)
        if destination_day is not None:
            return destination_day, True
        origin_day = day_on("", origin)
        if origin_day is not None:
            return origin_day, False
        return (days[0] if days else None), False

    final_flights: list[dict[str, Any]] = []
    flight_cost = 0.0
    for raw in flights or []:
        if not isinstance(raw, Mapping):
            continue
        status = str(raw.get("status") or "").strip().lower()
        if status and status != "ok":
            continue
        origin = str(raw.get("origin") or "").strip()
        dest = str(raw.get("dest") or "").strip()
        if not origin or not dest:
            continue
        date_value = str(raw.get("date") or "")
        mode = str(raw.get("mode") or "flight")
        carrier = str(raw.get("carrier") or ("火车" if mode == "train" else "航班"))
        dep_time, arr_time, arrival_minutes = _transport_clocks(raw)
        dep_place = str(raw.get("dep_place") or "")
        arr_place = str(raw.get("arr_place") or "")
        duration_min = raw.get("duration_min")
        price = raw.get("price_cny")
        link = _hotel_link_value(raw.get("url") or raw.get("link"))
        row = {
            "airline": carrier,
            "depart": dep_time,
            "arrive": arr_time,
            "duration_min": duration_min,
            "price_cny": price,
            "origin": origin,
            "dest": dest,
            "date": date_value,
            "link": link,
            "fromCity": origin,
            "toCity": dest,
        }
        final_flights.append(row)
        if date_value:
            day, is_arrival_day = day_for_flight(
                date_value, origin, dest, arrival_minutes,
            )
        else:
            day, is_arrival_day = day_for_undated(dest, origin)
        if day is not None:
            schedule = _flight_schedule_text(
                dep_time, dep_place, arr_time, arr_place,
            )
            description = f"{date_value} {schedule}".strip()
            if isinstance(price, (int, float)) and not isinstance(price, bool):
                description = f"{description}，¥{price:g}".strip("，")
            try:
                cost = float(price) if isinstance(price, (int, float)) and not isinstance(price, bool) else 0.0
                duration = int(duration_min) if isinstance(duration_min, (int, float)) and not isinstance(duration_min, bool) else None
            except (TypeError, ValueError):
                cost, duration = 0.0, None
            flight_cost += cost
            item = PlanItem(
                type="transport",
                name=(
                    f"{carrier} {origin} {dep_time or '出发待定'}"
                    f" → {dest} {arr_time or '到达待定'}"
                ),
                time=dep_time or arr_time or None,
                end_time=(
                    arr_time
                    if dep_time and arr_time and arr_time != dep_time
                    else None
                ),
                duration_min=duration,
                cost=cost,
                source="confirmed:flight",
                description=description or None,
            )
            day.items.append(item)
            if is_arrival_day:
                # Do not leave same-day local activities earlier than a flight's
                # arrival. An unknown arrival is treated conservatively: timed
                # local activities are moved/dropped, while flexible untimed
                # items remain after the transport.
                cutover = (
                    arrival_minutes - 1_440
                    if arrival_minutes is not None and arrival_minutes >= 1_440
                    else arrival_minutes
                )
                displaced: list[PlanItem] = []
                retained: list[PlanItem] = []
                for existing in day.items:
                    if existing is item or existing.type == "stay":
                        retained.append(existing)
                        continue
                    if existing.source == "confirmed:flight":
                        retained.append(existing)
                        continue
                    start = _clock_minutes(existing.time)
                    too_early = (
                        start is not None
                        and (cutover is None or start < cutover)
                    )
                    if too_early:
                        displaced.append(existing)
                    else:
                        retained.append(existing)
                day.items = retained
                _relocate_or_drop_early_activities(
                    days,
                    next(
                        index for index, candidate in enumerate(days)
                        if candidate is day
                    ),
                    displaced,
                )

    final_hotels: list[dict[str, Any]] = []
    hotel_cost = 0.0
    for raw in selected_hotels or []:
        if not isinstance(raw, Mapping):
            continue
        city = str(raw.get("city") or "").strip()
        checkin = str(raw.get("checkin") or "").strip()
        checkout = str(raw.get("checkout") or "").strip()
        nights = raw.get("nights")
        if type(nights) is not int:
            try:
                nights = (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days
            except ValueError:
                nights = 0
        if nights <= 0:
            continue
        hotel_value = raw.get("hotel")
        hotel = dict(hotel_value) if isinstance(hotel_value, Mapping) else {
            key: value for key, value in raw.items()
            if key not in {"city", "checkin", "checkout", "nights", "stayKey", "stay_key", "anchor", "hotel"}
        }
        name = str(hotel.get("name") or "").strip()
        if not name:
            continue
        stay_key = str(raw.get("stayKey") or raw.get("stay_key") or f"{city}|{checkin}|{checkout}")
        price = hotel.get("price_cny_per_night")
        total = (
            float(price) * nights
            if isinstance(price, (int, float)) and not isinstance(price, bool) and nights
            else None
        )
        if total is not None:
            hotel_cost += total
        row = {
            **hotel,
            "name": name,
            "city": city,
            "checkin": checkin,
            "checkout": checkout,
            "nights": nights,
            "stayKey": stay_key,
        }
        if raw.get("anchor"):
            row["anchor"] = str(raw.get("anchor"))
        if total is not None:
            row["total_cny"] = int(total) if float(total).is_integer() else total
        final_hotels.append(row)

        day = None
        for candidate in days:
            if _normalize_city(candidate.city) != _normalize_city(city):
                continue
            day = candidate
            if str(candidate.date or "") == checkin:
                break
        if day is not None:
            description_parts = [f"{checkin} 入住，{checkout} 退房，共 {nights} 晚"]
            area = str(hotel.get("area") or "").strip()
            if area:
                description_parts.append(f"区域：{area}")
            description = " · ".join(description_parts)
            cost = float(total) if total is not None else 0.0
            day.items.append(PlanItem(
                type="stay",
                name=name,
                time="入住",
                cost=cost,
                source="confirmed:hotel",
                description=description,
            ))

    # Both transport and hotel rows are injected after the per-city draft was
    # validated. Sort every day again after the last injection so the artifact
    # itself is chronological before persistence.
    for day in days:
        day.items.sort(key=_itinerary_item_key)

    title = final.title.rstrip()
    if "最终版" not in title:
        final.title = f"{title} · 最终版"
    if flight_cost or hotel_cost:
        final.total_cost_estimate = round(
            float(final.total_cost_estimate or 0) + flight_cost + hotel_cost, 2,
        )
    return final, final_hotels, final_flights


def _normalize_city(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city



def is_multi_city_request(constraints: Any) -> bool:
    if not isinstance(constraints, Mapping):
        return False
    for key in ("order", "route_order", "destinations"):
        value = constraints.get(key)
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            return True
    days_per_city = constraints.get("days_per_city")
    if isinstance(days_per_city, Mapping) and len(days_per_city) >= 2:
        return True
    return False


def _provided(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _ISO_DATE.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def resolve_plan(
    constraints: Any,
    route_draft: Any,
    today: date,
) -> tuple[RouteItineraryPlan | None, list[str]]:
    errors: list[str] = []
    if not isinstance(constraints, Mapping):
        return None, ["多城行程的 constraints 必须是对象"]

    draft: RouteDraft | None = None
    if route_draft is not None:
        if isinstance(route_draft, RouteDraft):
            draft = route_draft
        elif isinstance(route_draft, Mapping):
            try:
                draft = RouteDraft.model_validate(route_draft)
            except ValidationError:
                errors.append("路线草稿结构非法")
        else:
            errors.append("路线草稿结构非法")

    # -- city order -------------------------------------------------------
    raw_order = constraints.get("order")
    if raw_order is None or (
        isinstance(raw_order, (list, tuple)) and len(raw_order) == 0
    ):
        raw_order = constraints.get("route_order")
    order: list[str] = []
    if raw_order is None:
        errors.append("缺少游玩顺序 order")
    elif not isinstance(raw_order, (list, tuple)):
        errors.append("游玩顺序必须是城市数组")
    else:
        normalized: list[str] = []
        for item in raw_order:
            city = _normalize_city(item)
            if not city:
                errors.append("游玩顺序里的城市名必须是非空字符串")
                continue
            normalized.append(city)
        duplicates: list[str] = []
        for city in normalized:
            if city in order:
                if city not in duplicates:
                    duplicates.append(city)
            else:
                order.append(city)
        if duplicates:
            errors.append("游玩顺序里有重复城市：" + "、".join(duplicates))
        if not order:
            errors.append("游玩顺序不能为空")
        elif len(order) < 2:
            errors.append("多城行程至少需要 2 个不同城市")
        elif len(order) > MAX_ROUTE_CITIES:
            errors.append(f"多城行程最多支持 {MAX_ROUTE_CITIES} 个不同城市")

    if draft is not None and draft.destinations and order:
        draft_cities = list(draft.destinations)
        unknown = [city for city in order if city not in draft_cities]
        missing = [city for city in draft_cities if city not in order]
        if unknown:
            errors.append("游玩顺序包含未确认的城市：" + "、".join(unknown))
        if missing:
            errors.append("游玩顺序缺少已确认的城市：" + "、".join(missing))

    # -- days per city ----------------------------------------------------
    raw_days = constraints.get("days_per_city")
    model_days: dict[str, int] | None = None
    if raw_days is not None and not (
        isinstance(raw_days, Mapping) and len(raw_days) == 0
    ):
        if not isinstance(raw_days, Mapping):
            errors.append("每城天数必须是正整数（需为城市到正整数的对象）")
        else:
            model_days = {}
            for raw_city, raw_value in raw_days.items():
                city = _normalize_city(raw_city)
                if not city:
                    errors.append("每城天数的城市名必须是非空字符串")
                    continue
                if type(raw_value) is not int or raw_value < 1:
                    errors.append(
                        f"每城天数必须是正整数（{city}：{raw_value!r}）",
                    )
                    continue
                if city in model_days:
                    errors.append(f"每城天数有重复城市：{city}")
                    continue
                model_days[city] = raw_value

    draft_days_map: dict[str, int] | None = None
    if (
        draft is not None
        and draft.destinations
        and draft.days_per_city is not None
        and len(draft.destinations) == len(draft.days_per_city)
    ):
        draft_days_map = dict(
            zip(draft.destinations, draft.days_per_city, strict=True),
        )

    if model_days is not None and draft_days_map is not None:
        for city, draft_value in draft_days_map.items():
            if city in model_days and model_days[city] != draft_value:
                errors.append(
                    "每城天数与已确认路线不一致："
                    f"{city} 模型 {model_days[city]} 天 / 草稿 {draft_value} 天",
                )

    days_map = model_days if model_days is not None else draft_days_map
    if days_map is None:
        errors.append("缺少每城天数 days_per_city")
    elif order:
        missing_cities = [city for city in order if city not in days_map]
        extra_cities = [city for city in days_map if city not in order]
        if missing_cities:
            errors.append("每城天数缺少城市：" + "、".join(missing_cities))
        if extra_cities:
            errors.append("每城天数包含路线外城市：" + "、".join(extra_cities))

    # -- dates and total days --------------------------------------------
    model_start: date | None = None
    if _provided(constraints.get("start_date")):
        model_start = _parse_date(constraints.get("start_date"))
        if model_start is None:
            errors.append("出发日期 start_date 必须是 YYYY-MM-DD")
    model_end: date | None = None
    if _provided(constraints.get("end_date")):
        model_end = _parse_date(constraints.get("end_date"))
        if model_end is None:
            errors.append("返程日期 end_date 必须是 YYYY-MM-DD")

    model_total: int | None = None
    raw_total = constraints.get("days_total")
    if _provided(raw_total):
        if type(raw_total) is not int:
            errors.append("总天数 days_total 必须是整数")
        else:
            model_total = raw_total

    draft_start = draft.start_date if draft is not None else None
    draft_end = draft.end_date if draft is not None else None
    draft_total = draft.days_total if draft is not None else None

    if model_start is not None and draft_start is not None and model_start != draft_start:
        errors.append(
            "出发日期与已确认路线不一致："
            f"模型 {model_start.isoformat()} / 草稿 {draft_start.isoformat()}",
        )
    if model_end is not None and draft_end is not None and model_end != draft_end:
        errors.append(
            "返程日期与已确认路线不一致："
            f"模型 {model_end.isoformat()} / 草稿 {draft_end.isoformat()}",
        )
    if model_total is not None and draft_total is not None and model_total != draft_total:
        errors.append(
            "总天数与已确认路线不一致："
            f"模型 {model_total} 天 / 草稿 {draft_total} 天",
        )

    start_date = model_start if model_start is not None else draft_start
    end_date = model_end if model_end is not None else draft_end
    total_days = model_total if model_total is not None else draft_total

    if start_date is not None and start_date < today:
        errors.append("出发日期不能早于今天")
    if (
        start_date is not None
        and end_date is None
        and total_days is None
        and days_map is not None
    ):
        allocated_total = sum(days_map.values())
        if allocated_total >= 1:
            total_days = allocated_total

    if start_date is None:
        errors.append("缺少出发日期 start_date")
    if end_date is None and total_days is None:
        errors.append("缺少返程日期或总天数（end_date / days_total）")

    if start_date is not None and end_date is not None:
        if end_date < start_date:
            errors.append("返程日期不能早于出发日期")
        else:
            span = (end_date - start_date).days + 1
            if total_days is None:
                total_days = span
            elif total_days != span:
                errors.append(
                    "总天数与日期不一致："
                    f"days_total={total_days} / 起止日期共 {span} 天"
                    f"（{start_date.isoformat()} 至 {end_date.isoformat()}）",
                )
    elif start_date is not None and end_date is None and total_days is not None:
        if total_days >= 1:
            end_date = start_date + timedelta(days=total_days - 1)

    if total_days is not None and not (1 <= total_days <= MAX_TOTAL_DAYS):
        errors.append(f"总天数必须在 1–{MAX_TOTAL_DAYS} 天之间")

    if days_map is not None and total_days is not None:
        allocated = sum(days_map.values())
        if allocated != total_days:
            errors.append(
                f"每城天数合计为 {allocated} 天，与总天数 {total_days} 天不一致",
            )

    # -- other fields -----------------------------------------------------
    raw_origin = constraints.get("origin")
    if raw_origin is None:
        origin = draft.origin if draft is not None else None
    elif isinstance(raw_origin, str):
        origin = _normalize_city(raw_origin) or None
    else:
        errors.append("出发地 origin 必须是字符串")
        origin = draft.origin if draft is not None else None

    raw_preferences = constraints.get("preferences")
    if raw_preferences is None:
        preferences = (
            (draft.preferences or "").strip() or None
            if draft is not None else None
        )
    elif isinstance(raw_preferences, str):
        preferences = raw_preferences.strip() or None
    else:
        errors.append("偏好 preferences 必须是字符串")
        preferences = (
            (draft.preferences or "").strip() or None
            if draft is not None else None
        )

    raw_travelers = constraints.get("travelers")
    if raw_travelers is None:
        travelers = draft.travelers if draft is not None else 1
    elif type(raw_travelers) is not int or not (1 <= raw_travelers <= 9):
        errors.append("同行人数 travelers 必须是 1–9 的整数")
        travelers = draft.travelers if draft is not None else 1
    else:
        travelers = raw_travelers

    raw_return = constraints.get("return_to_origin")
    if raw_return is None:
        return_to_origin = draft.return_to_origin if draft is not None else True
    elif not isinstance(raw_return, bool):
        errors.append("return_to_origin 必须是布尔值")
        return_to_origin = draft.return_to_origin if draft is not None else True
    else:
        return_to_origin = raw_return

    if errors:
        return None, errors
    if (
        not order
        or days_map is None
        or start_date is None
        or end_date is None
        or total_days is None
    ):
        return None, ["多城行程约束不完整"]
    return RouteItineraryPlan(
        origin=origin,
        order=list(order),
        days_per_city=dict(days_map),
        start_date=start_date,
        end_date=end_date,
        total_days=total_days,
        preferences=preferences,
        travelers=travelers,
        return_to_origin=return_to_origin,
    ), []


def city_request(plan: RouteItineraryPlan, segment: CitySegment) -> str:
    head = (
        f"为「{segment.city}」安排 {segment.days} 天逐日行程"
        f"（本趟共 {plan.total_days} 天，第 {segment.start_index + 1}–"
        f"{segment.end_index + 1} 天，{segment.start_date.isoformat()} 至 "
        f"{segment.end_date.isoformat()}）。"
    )
    parts: list[str] = []
    if plan.origin:
        parts.append(f"出发地：{plan.origin}")
    parts.append(f"同行：{plan.travelers} 人")
    if plan.preferences:
        parts.append(f"偏好：{plan.preferences}")
    return head + "；".join(parts) + "。"


def city_params(plan: RouteItineraryPlan, segment: CitySegment) -> dict[str, Any]:
    params: dict[str, Any] = {
        "dest": segment.city,
        "days": segment.days,
        "start_date": segment.start_date.isoformat(),
        "interests": [plan.preferences] if plan.preferences else [],
    }
    if plan.origin:
        params["origin"] = plan.origin
    return params


def merge_itineraries(
    plan: RouteItineraryPlan,
    results: dict[str, Itinerary],
) -> tuple[Itinerary | None, list[str]]:
    errors: list[str] = []
    for city in plan.order:
        itinerary = results.get(city)
        if itinerary is None:
            errors.append(f"{city}：缺少行程结果")
            continue
        if getattr(itinerary, "status", None) == "error":
            errors.append(f"{city}：行程生成失败")
        expected = plan.days_per_city[city]
        actual = len(getattr(itinerary, "days", []) or [])
        if actual != expected:
            errors.append(
                f"{city}：行程天数不符（预期 {expected} 天，实际 {actual} 天）",
            )
    if errors:
        return None, errors

    merged_days = []
    index = 0
    for city in plan.order:
        for day in results[city].days:
            copied = day.model_copy(deep=True)
            copied.day_index = index + 1
            copied.city = city
            copied.date = (plan.start_date + timedelta(days=index)).isoformat()
            merged_days.append(copied)
            index += 1

    status = (
        "partial"
        if any(results[city].status == "partial" for city in plan.order)
        else "ok"
    )
    total_cost = sum(
        float(getattr(results[city], "total_cost_estimate", 0) or 0)
        for city in plan.order
    )
    return Itinerary(
        title=f"{'→'.join(plan.order)} · {plan.total_days} 天行程",
        total_cost_estimate=total_cost,
        days=merged_days,
        status=status,
    ), []
