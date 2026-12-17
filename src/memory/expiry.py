"""Deterministic memory expiry rules (memory compression slice 1)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from src.trips.lifecycle import TripLifecycle, trip_lifecycle

PROPOSAL_TTL = timedelta(days=14)
TRIPLESS_TTL = timedelta(days=180)
ENDED_TRIP_GRACE = timedelta(days=30)


def utcnow() -> datetime:
    """Naive UTC clock matching MySQL CURRENT_TIMESTAMP/NOW in this deployment."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


def expiry_for_ended_trip(lifecycle: TripLifecycle) -> datetime | None:
    if lifecycle.state != "ended" or lifecycle.ended_on is None:
        return None
    if lifecycle.reason == "trip_deleted":
        return datetime.combine(lifecycle.ended_on, time.min)
    return datetime.combine(
        lifecycle.ended_on + ENDED_TRIP_GRACE, time.min,
    )


def desired_expiry(
    *,
    scope: str,
    status: str,
    trip_id: str | None,
    updated_at: Any,
    lifecycle: TripLifecycle | None,
    now: datetime | None = None,
) -> datetime | None:
    """Return the expiry timestamp for one item per the slice-1 table."""
    updated = as_datetime(updated_at) or now or utcnow()
    if status == "proposed":
        return updated + PROPOSAL_TTL
    if status != "active":
        return None
    if scope == "global":
        return None
    if trip_id and lifecycle is not None:
        return expiry_for_ended_trip(lifecycle)
    return updated + TRIPLESS_TTL


def _normalize_dt(value: Any) -> datetime | None:
    parsed = as_datetime(value)
    if parsed is None:
        return None
    return parsed.replace(microsecond=(parsed.microsecond // 1000) * 1000)


async def load_trip_lifecycles(
    cur: Any,
    user_id: str,
    *,
    today: date | None = None,
) -> dict[str, tuple[dict[str, Any], TripLifecycle]]:
    today = today or date.today()
    await cur.execute(
        "SELECT trip_id, user_id, start_date, end_date, status, archived_at, updated_at "
        "FROM trips WHERE user_id=%s",
        (user_id,),
    )
    trips = [dict(row) for row in await cur.fetchall()]
    if not trips:
        return {}
    ids = [str(trip["trip_id"]) for trip in trips]
    placeholders = ",".join(["%s"] * len(ids))
    await cur.execute(
        f"SELECT trip_id, MAX(day_date) AS last_day FROM itinerary_days "
        f"WHERE trip_id IN ({placeholders}) GROUP BY trip_id",
        tuple(ids),
    )
    last_days = {
        str(row["trip_id"]): as_datetime(row.get("last_day")).date()
        if as_datetime(row.get("last_day")) else None
        for row in await cur.fetchall()
    }
    result: dict[str, tuple[dict[str, Any], TripLifecycle]] = {}
    for trip in trips:
        trip_id = str(trip["trip_id"])
        lifecycle = trip_lifecycle(
            trip, today, last_planned_day=last_days.get(trip_id),
        )
        result[trip_id] = (trip, lifecycle)
    return result


async def refresh_trip_item_expiries(
    cur: Any,
    user_id: str,
    trip_id: str,
    *,
    today: date | None = None,
    dry_run: bool = False,
) -> int:
    """Refresh active trip-scoped items for one trip when its dates change."""
    lifecycles = await load_trip_lifecycles(cur, user_id, today=today)
    found = lifecycles.get(str(trip_id))
    if found is None:
        return 0
    _, lifecycle = found
    await cur.execute(
        "SELECT id, updated_at, expires_at FROM memory_items "
        "WHERE user_id=%s AND scope='trip' AND trip_id=%s AND status='active'",
        (user_id, trip_id),
    )
    changed = 0
    for row in await cur.fetchall():
        desired = expiry_for_ended_trip(lifecycle)
        if lifecycle.state != "ended":
            desired = None
        current = _normalize_dt(row.get("expires_at"))
        if current == desired:
            continue
        changed += 1
        if not dry_run:
            await cur.execute(
                "UPDATE memory_items SET expires_at=%s WHERE id=%s AND user_id=%s",
                (desired, row["id"], user_id),
            )
    return changed
