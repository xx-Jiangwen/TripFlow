"""Deterministic trip lifecycle rules (memory compression slice 1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Mapping
from zoneinfo import ZoneInfo

TripState = Literal["planning", "ongoing", "ended"]
_PRODUCT_TIMEZONE = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class TripLifecycle:
    state: TripState
    ended_on: date | None
    reason: str


def _as_date(value: Any, *, database_timestamp: bool = False) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if database_timestamp and value.tzinfo is None:
            # MySQL DATETIME values are stored in UTC by this deployment.  A
            # user-facing lifecycle date must still be the calendar date in the
            # product timezone, including around the local midnight boundary.
            value = value.replace(tzinfo=timezone.utc).astimezone(
                _PRODUCT_TIMEZONE,
            )
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def trip_lifecycle(trip: Mapping[str, Any], today: date, *,
                   last_planned_day: date | None = None) -> TripLifecycle:
    """Classify one trip as planning/ongoing/ended (pure, no I/O).

    Rule order matches the plan: archived, explicitly ended, passed end date,
    passed start-date window, inactive for 180 days, then ongoing/planning.
    """
    archived_at = _as_date(trip.get("archived_at"), database_timestamp=True)
    if archived_at is not None:
        return TripLifecycle("ended", archived_at, "trip_deleted")

    updated_at = _as_date(trip.get("updated_at"), database_timestamp=True)
    if str(trip.get("status") or "").strip().lower() == "ended":
        return TripLifecycle("ended", updated_at or today, "user_marked")

    start_date = _as_date(trip.get("start_date"))
    end_date = _as_date(trip.get("end_date"))
    if end_date is not None and end_date < today:
        return TripLifecycle("ended", end_date, "end_date_passed")

    window_end = last_planned_day
    if window_end is None and start_date is not None:
        window_end = start_date + timedelta(days=14)
    if (
        end_date is None
        and start_date is not None
        and window_end is not None
        and window_end < today
    ):
        return TripLifecycle("ended", window_end, "start_date_passed")

    if start_date is None and end_date is None and updated_at is not None:
        inactive_on = updated_at + timedelta(days=180)
        if inactive_on < today:
            return TripLifecycle("ended", inactive_on, "inactive")

    if start_date is not None and window_end is not None:
        effective_end = end_date or window_end
        if start_date <= today <= effective_end:
            return TripLifecycle("ongoing", None, "")

    return TripLifecycle("planning", None, "")
