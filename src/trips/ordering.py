"""Canonical ordering for itinerary items within one day.

The persisted ``sort_order`` is the display/API order.  It is derived from the
day's timeline rather than being an unrelated manual coordinate:

* timed slots are filled by timed items in ascending ``start_time`` order;
* untimed slots are filled by untimed items in their original relative order;
* the timed/untimed slot pattern is preserved.

Thus default append/import sequences (all timed items followed by untimed
items) keep hotels at the end, while a user-created ``T,U,T`` interleaving
survives reads, writes, refreshes and audit backfill. Ties retain input order.

The clock is interpreted modulo one day.  In particular, an item from 23:00
to 01:00 still belongs at 23:00; ``end_time`` never moves it to the next day.
"""

from __future__ import annotations

from datetime import time, timedelta
from typing import Any, Iterable

FIXED_FLIGHT_MARKER = "confirmed:flight"


def is_fixed_flight(row: dict[str, Any]) -> bool:
    """A confirmed flight cannot be manually reordered across days or items."""
    return FIXED_FLIGHT_MARKER in str(row.get("notes") or "").lower()


def time_seconds(value: Any) -> int | None:
    """Return a valid local clock time as seconds since midnight."""
    if value is None:
        return None
    if isinstance(value, timedelta):
        total = int(value.total_seconds())
    elif isinstance(value, time):
        total = value.hour * 3_600 + value.minute * 60 + value.second
    elif isinstance(value, str):
        try:
            parsed = time.fromisoformat(value)
        except ValueError:
            return None
        total = parsed.hour * 3_600 + parsed.minute * 60 + parsed.second
    else:
        return None
    return total if 0 <= total < 86_400 else None


def canonical_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort timed items into timed slots while preserving untimed placement."""
    copied = [dict(row) for row in rows]
    timed = sorted(
        (row for row in copied if time_seconds(row.get("start_time")) is not None),
        key=lambda row: time_seconds(row.get("start_time")) or 0,
    )
    untimed = [
        row for row in copied if time_seconds(row.get("start_time")) is None
    ]
    timed_iter = iter(timed)
    untimed_iter = iter(untimed)
    return [
        next(timed_iter)
        if time_seconds(row.get("start_time")) is not None
        else next(untimed_iter)
        for row in copied
    ]


def canonical_ids(rows: Iterable[dict[str, Any]]) -> list[str]:
    return [str(row["item_id"]) for row in canonical_rows(rows)]


def renumber_canonical(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return canonical rows with contiguous ``sort_order`` values.

    This is also used to shape read responses for legacy unsorted rows.  It is
    purely in-memory unless a Store caller persists the rewritten values.
    """
    ordered = canonical_rows(rows)
    for position, row in enumerate(ordered):
        row["sort_order"] = position
    return ordered
