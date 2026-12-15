"""Constraint fingerprints for result-card provenance."""

from __future__ import annotations

import hashlib
import json
from typing import Any

_FIELDS = {
    "itinerary": (
        "dest", "origin", "start_date", "days", "members", "budget_cny", "interests",
    ),
    "flight-list": ("dest", "origin", "start_date", "days", "members"),
    "hotel-list": ("dest", "start_date", "days", "members"),
    "poi-list": ("dest", "interests"),
}


def _state_value(state: Any, name: str) -> Any:
    if state is None:
        return None
    if isinstance(state, dict):
        value = state.get(name)
    else:
        getter = getattr(state, "get", None)
        if callable(getter):
            try:
                value = getter(name)
            except (KeyError, TypeError, ValueError):
                value = getattr(state, name, None)
        else:
            value = getattr(state, name, None)
    if isinstance(value, dict) and "value" in value:
        return value["value"]
    return value


def constraints_fingerprint(renderer: str, travel_state: Any) -> str:
    """Return a stable short hash of only the state fields a renderer uses."""
    fields = _FIELDS.get(renderer, ("dest",))
    payload = {name: _state_value(travel_state, name) for name in fields}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def artifact_is_stale(
    renderer: str,
    provenance: Any,
    trip_id: str | None,
    travel_state: Any,
) -> bool:
    """Whether a card was computed for another trip or another constraint set."""
    if not isinstance(provenance, dict):
        return True
    return (
        provenance.get("trip_id") != trip_id
        or provenance.get("constraints") != constraints_fingerprint(renderer, travel_state)
    )
