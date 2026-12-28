"""Lifecycle date boundaries for naive UTC database timestamps."""

from __future__ import annotations

from datetime import date, datetime

from src.lifecycle import trip_lifecycle


def test_archived_at_utc_crosses_product_midnight():
    trip = {"archived_at": datetime(2026, 12, 1, 16, 0)}

    lifecycle = trip_lifecycle(trip, date(2026, 12, 3))

    assert (lifecycle.state, lifecycle.ended_on, lifecycle.reason) == (
        "ended",
        date(2026, 12, 2),
        "trip_deleted",
    )


def test_user_marked_updated_at_utc_crosses_product_midnight():
    trip = {
        "status": "ended",
        "updated_at": datetime(2026, 12, 10, 17, 0),
    }

    lifecycle = trip_lifecycle(trip, date(2026, 12, 16))

    assert (lifecycle.state, lifecycle.ended_on, lifecycle.reason) == (
        "ended",
        date(2026, 12, 11),
        "user_marked",
    )
