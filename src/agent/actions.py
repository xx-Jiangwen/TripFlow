"""Host-side actions that require conversation/user context rather than MCP data."""

from __future__ import annotations

import json
import math
from datetime import date, time, timedelta
from typing import Any

from src.destinations import SUPPORTED_CITIES
from src.agent.store import MySQLConversationStore
from src.trips import schemas
from src.trips.service import TripService
from src.trips.store import TripStore


def _date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _time(value: Any) -> time | None:
    if not value:
        return None
    try:
        parsed = time.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is None else None


def _artifact_item_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Sanitize one artifact item without discarding its user-visible content."""
    raw_name = item.get("name") or item.get("title") or "行程项目"
    name = str(raw_name).strip()[:200] or "行程项目"
    item_type = item.get("type") if item.get("type") in schemas.ITEM_TYPES else "note"
    start_time = _time(item.get("time"))
    end_time = _time(item.get("end_time"))
    if start_time is not None and end_time == start_time:
        # Equal SQL TIME values cannot represent a range and would fail the
        # ItemCreate invariant. Keep the start/display time, drop only the
        # contradictory end bound.
        end_time = None
    duration = item.get("duration_min")
    if (
        not isinstance(duration, int)
        or isinstance(duration, bool)
        or not 0 <= duration <= 65_535
    ):
        duration = None
    lat, lng = item.get("lat"), item.get("lng")
    valid_coords = (
        isinstance(lat, (int, float))
        and not isinstance(lat, bool)
        and isinstance(lng, (int, float))
        and not isinstance(lng, bool)
        and math.isfinite(float(lat))
        and math.isfinite(float(lng))
        and -90 <= float(lat) <= 90
        and -180 <= float(lng) <= 180
    )
    return {
        "title": name,
        "item_type": item_type,
        "start_time": start_time,
        "end_time": end_time,
        "duration_min": duration,
        "place_name": name,
        "lat": float(lat) if valid_coords else None,
        "lng": float(lng) if valid_coords else None,
        "notes": str(item.get("source") or "")[:500] or None,
    }


def _json_value(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def _unique_strings(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if text and text not in out:
            out.append(text)
    return out


def _field_value(value: Any) -> Any:
    if isinstance(value, dict) and "value" in value:
        return value["value"]
    return value


def _travel_state_destinations(value: Any) -> list[str]:
    state = _json_value(value)
    if not isinstance(state, dict):
        return []
    raw_destinations = _field_value(state.get("destinations"))
    if isinstance(raw_destinations, (str, bytes, bytearray)):
        raw_destinations = _json_value(raw_destinations)
    destinations = _unique_strings(raw_destinations)
    if destinations:
        return destinations
    raw_dest = _field_value(state.get("dest"))
    return _unique_strings([raw_dest]) if isinstance(raw_dest, str) else []


def _travel_state_origin(value: Any) -> str | None:
    state = _json_value(value)
    if not isinstance(state, dict):
        return None
    raw_origin = _field_value(state.get("origin"))
    if not isinstance(raw_origin, str):
        return None
    return raw_origin.strip() or None


def _title_destinations(value: Any, origin: str | None) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        return []
    # A saved title is trusted display data, not a new user turn. Match the
    # shared whitelist literally and retain textual order without inferring
    # route roles or parameters.
    found = [
        (value.find(city), city)
        for city in SUPPORTED_CITIES
        if city != origin and city in value
    ]
    return _unique_strings([
        city for _, city in sorted(found, key=lambda item: (item[0], -len(item[1])))
    ])


async def save_itinerary_artifact(*, pool: Any, user_id: str, conversation_id: str,
                                  args: dict[str, Any]) -> dict[str, Any]:
    """Load an owned artifact and persist it through the normal TripService."""
    if pool is None:
        raise RuntimeError("workspace unavailable")
    artifact_id = args.get("artifact_id")
    if not isinstance(artifact_id, str) or not artifact_id:
        raise ValueError("artifact_id is required")
    artifact = await MySQLConversationStore(pool).get_artifact_for_conversation(
        user_id, conversation_id, artifact_id,
    )
    payload = artifact.get("data") or {}
    itinerary = payload.get("itinerary") if isinstance(payload.get("itinerary"), dict) else payload
    if not isinstance(itinerary, dict):
        raise ValueError("artifact is not an itinerary")
    days = itinerary.get("days")
    if not isinstance(days, list):
        raise ValueError("itinerary has no days")
    title = str(args.get("title") or itinerary.get("title") or artifact.get("title") or "旅行计划").strip()[:160]
    if not title:
        title = "旅行计划"
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT t.title, t.destinations, t.start_date, t.end_date, t.travel_state "
                "FROM conversations c JOIN trips t ON t.trip_id=c.current_trip_id "
                "WHERE c.id=%s AND c.user_id=%s",
                (conversation_id, user_id),
            )
            source = await cur.fetchone()
        await conn.commit()
    source = source if isinstance(source, dict) else {}
    destinations = _unique_strings([
        day.get("city") for day in days if isinstance(day, dict)
    ])
    if not destinations:
        destinations = _unique_strings(_json_value(source.get("destinations")))
    if not destinations:
        destinations = _travel_state_destinations(source.get("travel_state"))
    if not destinations:
        origin = _travel_state_origin(source.get("travel_state"))
        for candidate_title in (title, source.get("title")):
            destinations = _title_destinations(candidate_title, origin)
            if destinations:
                break
    day_dates = [
        parsed for day in days if isinstance(day, dict)
        if (parsed := _date(day.get("date"))) is not None
    ]
    start = min(day_dates) if day_dates else _date(source.get("start_date"))
    end = max(day_dates) if day_dates else _date(source.get("end_date"))
    if end is None and start is not None:
        end = start + timedelta(days=max(0, len(days) - 1))
    service = TripService(TripStore(pool))
    trip_payload = schemas.TripCreate(
        title=title, destinations=destinations,
        start_date=start, end_date=end,
    )
    planned_days: list[tuple[schemas.DayCreate, list[schemas.ItemCreate]]] = []
    for day_position, day in enumerate(days):
        if not isinstance(day, dict):
            continue
        day_date = _date(day.get("date"))
        if day_date is None and start is not None:
            day_date = start + timedelta(days=day_position)
        day_payload = schemas.DayCreate(
            day_date=day_date,
            day_index=day_position + 1,
            notes=str(day.get("theme") or "")[:200] or None,
        )
        items = day.get("items") if isinstance(day.get("items"), list) else []
        prepared_items: list[schemas.ItemCreate] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            prepared_items.append(
                schemas.ItemCreate(**_artifact_item_payload(item))
            )
        planned_days.append((day_payload, prepared_items))

    # All schema validation above is completed before the first database
    # insert. Service/Store then commits the trip, days and items atomically.
    return await service.import_itinerary(user_id, trip_payload, planned_days)
