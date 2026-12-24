"""Deterministic recognition of multi-city price-comparison requests."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from src.destinations import SUPPORTED_CITIES

from .route_parsing import parse_route
from .route_plan import (
    parse_date_pair,
    parse_days_per_city,
    parse_single_date,
)
from .route_parsing import invalid_date_token_feedback
from .travel_state import parse_day_number

_DAY_MENTION = re.compile(r"(\d+|[一二两三四五六七八九十]+)\s*天")
_CITIES = tuple(sorted(SUPPORTED_CITIES, key=len, reverse=True))
_PREFERENCE_KEYWORDS = (
    "轻松", "慢游", "慢一点", "不赶", "特种兵", "美食", "吃", "拍照", "出片",
    "人文", "历史", "博物馆", "自然", "山水", "亲子", "带娃", "父母", "老人",
)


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
    invalid_mentions = list(route.invalid_mentions)
    if len(destinations) < 2 and not invalid_mentions:
        return None
    parsed: dict[str, Any] = {
        "destinations": destinations,
    }
    if route.origin in SUPPORTED_CITIES:
        parsed["origin"] = route.origin
    if invalid_mentions:
        parsed["destination_error"] = (
            f"暂不支持「{invalid_mentions[0]}」作为目的地，请换一个城市"
        )
    total_days = _total_days(raw)
    invalid_date = invalid_date_token_feedback(raw, reference)
    if invalid_date:
        parsed["date_error"] = invalid_date
        single_date, role = parse_single_date(raw, reference)
        if single_date is not None:
            if role == "end":
                parsed["end_date"] = single_date
                if total_days is not None:
                    parsed["days_total"] = total_days
            else:
                parsed["start_date"] = single_date
        elif total_days is not None:
            parsed["days_total"] = total_days
    else:
        date_pair = parse_date_pair(raw, reference)
        if date_pair is not None:
            start_date, end_date = date_pair
            calculated = (end_date - start_date).days + 1
            if end_date < start_date:
                parsed["start_date"] = start_date
                parsed["date_error"] = "返程日期不能早于出发日期"
            elif calculated > 30:
                parsed.update({
                    "start_date": start_date,
                    "end_date": end_date,
                    "days_total": calculated,
                    "date_error": (
                        f"从 {start_date.isoformat()} 到 {end_date.isoformat()} 是 "
                        f"{calculated} 天，超过了 30 天，请缩短"
                    ),
                })
            else:
                parsed.update({
                    "start_date": start_date,
                    "end_date": end_date,
                    "days_total": calculated,
                })
                if start_date < reference:
                    parsed["date_error"] = "出发日期不能早于今天"
        else:
            single_date, role = parse_single_date(raw, reference)
            if single_date is not None:
                if role == "end":
                    parsed["end_date"] = single_date
                    if total_days is not None:
                        parsed["days_total"] = total_days
                    parsed["date_error"] = (
                        f"只认出了返程日期 {single_date.month}月{single_date.day}日，"
                        "还缺出发日期"
                    )
                else:
                    parsed["start_date"] = single_date
                    if total_days is not None:
                        parsed["days_total"] = total_days
                    if single_date < reference:
                        parsed["date_error"] = "出发日期不能早于今天"
            elif total_days is not None:
                parsed["days_total"] = total_days
    if not invalid_mentions:
        days_per_city = parse_days_per_city(raw, destinations)
        if days_per_city is not None:
            parsed["days_per_city"] = days_per_city
    if any(keyword in raw for keyword in _PREFERENCE_KEYWORDS):
        parsed["preferences"] = raw[:200]
    if (
        total_days is None
        and "start_date" not in parsed
        and "end_date" not in parsed
        and "origin" not in parsed
        and not invalid_mentions
    ):
        return None
    return parsed
