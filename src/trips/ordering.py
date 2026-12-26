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

import re
from datetime import time, timedelta
from typing import Any, Iterable

FIXED_FLIGHT_MARKER = "confirmed:flight"
_FIXED_FLIGHT_TOKEN = re.compile(
    r"(?:^|[^A-Za-z0-9_:-])confirmed:flight(?=$|[^A-Za-z0-9_:-])",
    re.IGNORECASE,
)


def is_fixed_flight(row: dict[str, Any]) -> bool:
    """A confirmed flight cannot be manually reordered across days or items."""
    return bool(_FIXED_FLIGHT_TOKEN.search(str(row.get("notes") or "")))


def preserve_fixed_flight_marker(original: dict[str, Any], new_notes: Any) -> Any:
    """Keep fixed-flight protection when an existing fixed row edits notes."""
    if not is_fixed_flight(original):
        return new_notes
    text = str(new_notes or "").strip()
    if _FIXED_FLIGHT_TOKEN.search(text):
        return text
    return f"{text} · {FIXED_FLIGHT_MARKER}" if text else FIXED_FLIGHT_MARKER


def default_append_index(rows: Iterable[dict[str, Any]], start_time: Any) -> int:
    """Default timed append goes before the trailing untimed block.

    Explicit insertion positions still come from the caller and deliberately
    establish their own T/U pattern. Only omitted positions use this helper:
    untimed items append at the end; timed items append after existing timed
    slots but before a trailing block of hotels/other untimed items.
    """
    copied = list(rows)
    if time_seconds(start_time) is None:
        return len(copied)
    trailing_untimed = 0
    for row in reversed(copied):
        if time_seconds(row.get("start_time")) is not None:
            break
        trailing_untimed += 1
    return len(copied) - trailing_untimed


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
