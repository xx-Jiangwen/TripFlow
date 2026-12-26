"""Canonical ordering for itinerary items within one day.

The persisted ``sort_order`` is the display/API order.  It is derived from the
day's timeline rather than being an unrelated manual coordinate:

* items with a valid ``start_time`` come first, ascending by that clock time;
* items without a valid ``start_time`` come after all timed items;
* ties retain the input order.  Callers pass rows from their existing
  persisted order, so this preserves relative order for equal/untimed items.

The clock is interpreted modulo one day.  In particular, an item from 23:00
to 01:00 still belongs at 23:00; ``end_time`` never moves it to the next day.
"""

from __future__ import annotations

from datetime import time, timedelta
from typing import Any, Iterable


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


def canonical_key(row: dict[str, Any]) -> tuple[int, int]:
    """Sort key only; Python's stable sort supplies the tie-break."""
    seconds = time_seconds(row.get("start_time"))
    return (1, 0) if seconds is None else (0, seconds)


def canonical_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a stable chronological copy of ``rows``."""
    return sorted((dict(row) for row in rows), key=canonical_key)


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
