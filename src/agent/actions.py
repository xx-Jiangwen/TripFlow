"""Host-side actions that require conversation/user context rather than MCP data."""

from __future__ import annotations

from datetime import date, time
from typing import Any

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
        return time.fromisoformat(str(value))
    except ValueError:
        return None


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
    day_dates = [_date(day.get("date")) for day in days if isinstance(day, dict) and day.get("date")]
    start = min(day_dates) if day_dates else None
    end = max(day_dates) if day_dates else None
    service = TripService(TripStore(pool))
    trip = await service.create_trip(
        user_id,
        schemas.TripCreate(title=title, destinations=[], start_date=start, end_date=end),
    )
    for day_index, day in enumerate(days, start=1):
        if not isinstance(day, dict):
            continue
        created_day = await service.create_day(
            trip["trip_id"], user_id,
            schemas.DayCreate(day_date=_date(day.get("date")), day_index=day_index,
                              notes=str(day.get("theme") or "")[:200] or None),
        )
        items = day.get("items") if isinstance(day.get("items"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type") if item.get("type") in schemas.ITEM_TYPES else "note"
            title_value = str(item.get("name") or item.get("title") or "行程项目").strip()[:200]
            await service.create_item(
                trip["trip_id"], user_id, created_day["day_id"],
                schemas.ItemCreate(
                    title=title_value or "行程项目",
                    item_type=item_type,
                    start_time=_time(item.get("time")),
                    duration_min=item.get("duration_min") if isinstance(item.get("duration_min"), int) else None,
                    place_name=str(item.get("name") or "")[:200] or None,
                    lat=item.get("lat") if isinstance(item.get("lat"), (int, float)) else None,
                    lng=item.get("lng") if isinstance(item.get("lng"), (int, float)) else None,
                    notes=str(item.get("source") or "")[:500] or None,
                ),
            )
    return {"trip_id": trip["trip_id"], "title": title}
