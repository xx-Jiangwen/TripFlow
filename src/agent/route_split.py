"""Guide-backed suggestions for allocating a route's days across cities."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

from src.agents.json_utils import extract_json

from .route_plan import RouteDraft

REQUEST_TIMEOUT_S = 30.0
GUIDE_CLUE_MAX_CHARS = 300
REASON_MAX_CHARS = 40


def _guide_rows(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def _nested_guides(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    for key in ("guides", "notes", "rows"):
        nested = row.get(key)
        if isinstance(nested, list):
            return [item for item in nested if isinstance(item, Mapping)]
    return [row]


def _city_clue(guide_rows: Any, city: str) -> str:
    groups: list[Mapping[str, Any]] = []
    if isinstance(guide_rows, Mapping) and not isinstance(guide_rows, list):
        direct = guide_rows.get(city)
        if direct is not None:
            normalized = direct if isinstance(direct, list) else [direct]
            for item in normalized:
                if isinstance(item, Mapping):
                    groups.extend(_nested_guides(item))
        else:
            for item in _guide_rows(guide_rows):
                if str(item.get("city") or "").strip() == city:
                    groups.extend(_nested_guides(item))
    else:
        for item in _guide_rows(guide_rows):
            if str(item.get("city") or "").strip() != city:
                continue
            groups.extend(_nested_guides(item))

    clues: list[str] = []
    for group in groups:
        tags_raw = group.get("tags")
        if isinstance(tags_raw, list):
            tags = "、".join(
                str(tag).strip() for tag in tags_raw if str(tag).strip()
            )
        else:
            tags = str(tags_raw or "").strip()
        snippet = str(group.get("snippet") or "").strip()
        parts = [part for part in (tags, snippet) if part]
        if parts:
            clues.append("；".join(parts))
    if not clues:
        return "暂无采集攻略"
    return "；".join(clues)[:GUIDE_CLUE_MAX_CHARS]


def _messages(draft: RouteDraft, guide_rows: Any) -> list[dict[str, str]]:
    cities = list(draft.destinations or [])
    payload = {
        "cities": cities,
        "days_total": draft.days_total,
        "preferences": draft.preferences or "",
        "guides": [
            {"city": city, "clues": _city_clue(guide_rows, city)}
            for city in cities
        ],
    }
    return [
        {
            "role": "system",
            "content": (
                "你是旅行路线天数分配助手。只依据用户偏好和给定采集攻略分配天数，"
                "不要补充未提供的景点事实。只输出一个 JSON 对象，字段为 "
                "days 和 reasons。days 是按 cities 顺序排列的整数数组，每项至少 1，"
                "总和等于 days_total；reasons 与城市数等长，每项是不超过 30 字的中文理由，"
                "不写城市名，没有依据时可留空。不要输出 Markdown 或额外说明。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False),
        },
    ]


async def suggest_split(
    draft: RouteDraft,
    guide_rows: Any,
    llm: Any,
) -> tuple[list[int], list[str]] | None:
    """Ask for one bounded split; invalid, failed, or late output means fallback."""
    cities = list(draft.destinations or [])
    if not cities or llm is None or draft.days_total is None:
        return None
    try:
        response = await asyncio.wait_for(
            llm.chat_messages(
                _messages(draft, guide_rows),
                stream=False,
                disable_thinking=True,
                response_format={"type": "json_object"},
            ),
            REQUEST_TIMEOUT_S,
        )
        parsed = extract_json(response.content or "")
        if not isinstance(parsed, dict):
            return None
        days = parsed.get("days")
        reasons = parsed.get("reasons", [])
        if (
            not isinstance(days, list)
            or any(type(value) is not int for value in days)
            or len(days) != len(cities)
            or any(value < 1 for value in days)
            or sum(days) != draft.days_total
            or not isinstance(reasons, list)
            or any(not isinstance(value, str) for value in reasons)
        ):
            return None
        normalized_reasons = [
            (reasons[index] if index < len(reasons) else "").strip()[:REASON_MAX_CHARS]
            for index in range(len(cities))
        ]
        return list(days), normalized_reasons
    except Exception:  # noqa: BLE001
        return None
