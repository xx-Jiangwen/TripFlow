"""Guide-backed suggestions for allocating a route's days across cities."""

from __future__ import annotations

import asyncio
import json
import re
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


def _city_groups(guide_rows: Any, city: str) -> list[Mapping[str, Any]]:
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
    return groups


def _city_snapshot_date(guide_rows: Any, city: str) -> str:
    if isinstance(guide_rows, Mapping) and not isinstance(guide_rows, list):
        direct = guide_rows.get(city)
        if isinstance(direct, Mapping):
            return str(direct.get("snapshot_date") or "").strip()[:20]
        if isinstance(direct, list):
            for item in direct:
                if isinstance(item, Mapping) and item.get("snapshot_date"):
                    return str(item.get("snapshot_date") or "").strip()[:20]
        return ""
    for item in _guide_rows(guide_rows):
        if str(item.get("city") or "").strip() == city:
            value = str(item.get("snapshot_date") or "").strip()
            if value:
                return value[:20]
    return ""


def _note_source(row: Mapping[str, Any]) -> dict[str, Any] | None:
    title = str(row.get("title") or "").strip()[:200]
    author = str(row.get("author") or "").strip()[:100]
    url = str(row.get("url") or row.get("link") or "").strip()
    if url and not re.match(r"^https?://", url, flags=re.IGNORECASE):
        url = ""
    likes_raw = row.get("likes")
    likes = (
        int(likes_raw)
        if isinstance(likes_raw, (int, float)) and not isinstance(likes_raw, bool)
        else 0
    )
    excerpt = str(row.get("snippet") or row.get("excerpt") or "").strip()[:300]
    if not (title or author or url or excerpt):
        return None
    return {
        "title": title,
        "author": author,
        "url": url[:1000],
        "likes": likes,
        "excerpt": excerpt,
    }


def _reason_overlap(reason: str, note: Mapping[str, Any]) -> int:
    reason_clean = re.sub(r"\s+", "", reason)
    if len(reason_clean) < 1:
        return 0
    tags_raw = note.get("tags")
    tags = (
        " ".join(str(tag) for tag in tags_raw if str(tag).strip())
        if isinstance(tags_raw, list)
        else str(tags_raw or "")
    )
    text = " ".join([
        str(note.get("title") or ""),
        str(note.get("snippet") or note.get("excerpt") or ""),
        tags,
    ])
    text_clean = re.sub(r"\s+", "", text)
    if not text_clean:
        return 0
    if len(reason_clean) == 1:
        return int(reason_clean in text_clean)
    grams = {
        reason_clean[index:index + 2]
        for index in range(len(reason_clean) - 1)
    }
    return sum(1 for gram in grams if gram in text_clean)


def build_option_sources(
    cities: list[str],
    reasons: list[str] | None,
    guide_rows: Any,
    *,
    max_notes_per_city: int = 3,
) -> list[dict[str, Any]]:
    """Return per-city guide sources backing one split option's reasons."""
    if not reasons:
        return []
    groups: list[dict[str, Any]] = []
    for city, raw_reason in zip(cities, reasons):
        reason = str(raw_reason or "").strip()[:200]
        if not reason:
            continue
        rows = _city_groups(guide_rows, city)
        notes: list[tuple[int, dict[str, Any]]] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            source = _note_source(row)
            if source is None:
                continue
            key = source["url"] or source["title"]
            if key in seen:
                continue
            seen.add(key)
            notes.append((_reason_overlap(reason, row), source))
        if not notes:
            continue
        notes.sort(
            key=lambda item: (-item[0], -item[1]["likes"], item[1]["title"]),
        )
        groups.append({
            "city": city,
            "reason": reason,
            "snapshot_date": _city_snapshot_date(guide_rows, city),
            "notes": [source for _, source in notes[:max_notes_per_city]],
        })
    return groups


def _city_clue(guide_rows: Any, city: str) -> str:
    groups = _city_groups(guide_rows, city)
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
                "不要补充未提供的景点事实。只输出一个 JSON 对象，字段为 options，"
                "最多 3 个分法，第 1 个是最推荐的分法。每个 option 包含 days 和 reasons："
                "days 是按 cities 顺序排列的整数数组，每项至少 1，总和等于 days_total；"
                "reasons 与城市数等长，每项是不超过 30 字、说明该城市为何这样安排的中文理由，"
                "不写城市名，没有依据时可留空。不要输出 Markdown 或额外说明。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False),
        },
    ]


async def suggest_splits(
    draft: RouteDraft,
    guide_rows: Any,
    llm: Any,
) -> list[tuple[list[int], list[str]]] | None:
    """Return up to three validated splits, preserving the model's preference order."""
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
        if "options" in parsed:
            candidates = parsed.get("options")
            if not isinstance(candidates, list):
                return None
        else:
            # Accept the original single-plan shape so persisted or older
            # model responses remain usable while the new contract rolls out.
            candidates = [parsed] if "days" in parsed or "reasons" in parsed else []

        accepted: list[tuple[list[int], list[str]]] = []
        seen: set[tuple[int, ...]] = set()
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            days = candidate.get("days")
            raw_reasons = candidate.get("reasons", [])
            if (
                not isinstance(days, list)
                or any(type(value) is not int for value in days)
                or len(days) != len(cities)
                or any(value < 1 for value in days)
                or sum(days) != draft.days_total
                or not isinstance(raw_reasons, list)
                or any(not isinstance(value, str) for value in raw_reasons)
            ):
                continue
            key = tuple(days)
            if key in seen:
                continue
            seen.add(key)
            reasons = [
                (
                    raw_reasons[index]
                    if index < len(raw_reasons)
                    else ""
                ).strip()[:REASON_MAX_CHARS]
                for index in range(len(cities))
            ]
            accepted.append((list(days), reasons))
            if len(accepted) == 3:
                break
        return accepted or None
    except Exception:  # noqa: BLE001
        return None
