"""Deterministic recognition of multi-city price-comparison requests."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from src.destinations import SUPPORTED_CITIES

from .resolver import parse_date_value, parse_route
from .route_plan import parse_days_per_city
from .travel_state import parse_day_number

_DAY_MENTION = re.compile(r"(\d+|[一二两三四五六七八九十]+)\s*天")
_CITIES = tuple(sorted(SUPPORTED_CITIES, key=len, reverse=True))


def _total_days(text: str) -> int | None:
    """Find an N-day mention that is not attached to a city's allocation."""
    for match in _DAY_MENTION.finditer(text):
        number = parse_day_number(match.group(1))
        if number is None:
            continue
        prefix = text[:match.start()].rstrip()
        if any(prefix.endswith(city) or prefix.endswith(f"{city}市") for city in _CITIES):
            continue
        return number
    return None


def parse_request(text: str, today: date | None = None) -> dict[str, Any] | None:
    """Parse a request when it clearly compares at least two cities over N days."""
    raw = (text or "").strip()
    reference = today or date.today()
    if not raw:
        return None
    route = parse_route(raw)
    mentioned = [city for city in route.mentioned if city in SUPPORTED_CITIES]
    destinations = [
        city for city in mentioned
        if city != route.origin
    ]
    destinations = list(dict.fromkeys(destinations))
    if len(destinations) < 2:
        return None
    total_days = _total_days(raw)
    if total_days is None:
        return None

    parsed: dict[str, Any] = {
        "destinations": destinations,
        "days_total": total_days,
    }
    if route.origin in SUPPORTED_CITIES:
        parsed["origin"] = route.origin
    start_date = parse_date_value(raw, reference)
    if start_date is not None:
        parsed["start_date"] = start_date
    days_per_city = parse_days_per_city(raw, destinations)
    if days_per_city is not None:
        parsed["days_per_city"] = days_per_city
    return parsed
