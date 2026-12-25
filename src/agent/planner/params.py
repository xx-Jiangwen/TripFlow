"""把宿主传入的约束确定性归一化成 planner 可执行的参数。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from src.destinations import SUPPORTED_CITIES, resolve_dest
from src.models import ParamResult, ParsedConstraint

_PREFERRED_CITIES = ("东京", "大阪", "京都", "北海道", "首尔", "曼谷")
_SPLIT_RE = re.compile(r"[,，、;；\n]+")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _items(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [_text(part) for part in _SPLIT_RE.split(value)]
    elif isinstance(value, (list, tuple, set)):
        parts = [_text(part) if isinstance(part, str) else str(part).strip() for part in value]
    elif isinstance(value, dict):
        parts = [
            f"{_text(key)}：{_text(item)}" if _text(item) else _text(key)
            for key, item in value.items()
            if _text(key) or _text(item)
        ]
    else:
        parts = [_text(value)]
    return list(dict.fromkeys(part for part in parts if part))


def _state_value(travel_state: Any, name: str) -> Any:
    if travel_state is None:
        return None
    raw = (
        travel_state.get(name)
        if isinstance(travel_state, Mapping)
        else getattr(travel_state, name, None)
    )
    if isinstance(raw, Mapping):
        raw = raw.get("value")
    elif hasattr(raw, "value"):
        raw = raw.value
    return raw


def merge_state_constraints(
    accumulated_params: dict | None,
    travel_state: Any,
) -> dict[str, Any]:
    """用 travel_state 补齐缺失参数，不覆盖调用方显式传入的 constraints。"""
    merged = dict(accumulated_params or {})
    dest = _state_value(travel_state, "dest")
    if _text(dest) == "":
        destinations = _state_value(travel_state, "destinations")
        if isinstance(destinations, (list, tuple)) and len(destinations) == 1:
            dest = destinations[0]
    if any(
        merged.get(name) is not None
        and not (isinstance(merged.get(name), str) and not merged[name].strip())
        for name in ("dest", "city")
    ):
        dest = None
    state_values = {
        "dest": dest,
        "days": _state_value(travel_state, "days"),
        "origin": _state_value(travel_state, "origin"),
        "start_date": _state_value(travel_state, "start_date"),
        "end_date": _state_value(travel_state, "end_date"),
        "budget_cny": _state_value(travel_state, "budget_cny"),
        "members": _state_value(travel_state, "members"),
    }
    for name, value in state_values.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        current = merged.get(name)
        if name in merged and current is not None and not (
            isinstance(current, str) and not current.strip()
        ):
            continue
        merged[name] = list(value) if isinstance(value, list) else value
    return merged


def _positive_days(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        days = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return days if days > 0 else None


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def supported_city_options(limit: int = 6) -> list[str]:
    """返回稳定排序的常用支持城市，供 NEED_INPUT 直接展示。"""

    preferred = [city for city in _PREFERRED_CITIES if city in SUPPORTED_CITIES]
    if len(preferred) >= limit:
        return preferred[:limit]
    remainder = sorted(SUPPORTED_CITIES.difference(preferred))
    return (preferred + remainder)[:limit]


def _incomplete(params: dict, reply: str, field: str, *, options: list[str] | None = None) -> tuple[None, ParamResult]:
    return None, ParamResult(
        params=params,
        complete=False,
        reply=reply,
        field=field,
        options=list(options or []),
    )


def normalize_constraints(
    accumulated_params: dict | None,
) -> tuple[ParsedConstraint | None, ParamResult]:
    """归一化约束并判断是否足够生成行程。

    此函数不调用 LLM。缺目的地、缺合法天数或目的地不受支持时，绝不返回
    ``ParsedConstraint``，从源头阻止 planner 为不确定输入编造行程。
    """

    raw = dict(accumulated_params or {})
    preferences = _items(raw.get("preferences"))
    constraints = _items(raw.get("constraints"))
    for preference in preferences:
        if preference not in constraints:
            constraints.append(preference)

    interests = _items(raw.get("interests"))
    if not interests and preferences:
        interests = list(preferences)

    dest_raw = _text(raw.get("dest")) or _text(raw.get("city"))
    dest = resolve_dest(dest_raw) if dest_raw else None
    origin_raw = _text(raw.get("origin"))
    origin = resolve_dest(origin_raw) or (origin_raw or None)
    days = _positive_days(raw.get("days"))

    params: dict[str, Any] = {
        **raw,
        **({"dest": dest, "city": dest} if dest else {}),
        **({"origin": origin} if origin else {}),
    }
    if preferences:
        params["preferences"] = preferences[0] if len(preferences) == 1 else list(preferences)
        params["interests"] = interests
        params["constraints"] = constraints
    elif interests or constraints:
        params["interests"] = interests
        params["constraints"] = constraints
    if days is not None:
        params["days"] = min(30, days)

    options = supported_city_options()
    if not dest_raw:
        if days is None:
            return _incomplete(
                params,
                "这个行程还差一点信息才能定下来：请告诉我目的地、出行天数。"
                + (f" 可选目的地包括：{'、'.join(options)} 等。" if options else ""),
                "dest",
                options=options,
            )
        return _incomplete(
            params,
            "这个行程还差一点信息才能定下来：请告诉我目的地。"
            + (f" 可选目的地包括：{'、'.join(options)} 等。" if options else ""),
            "dest",
            options=options,
        )

    if dest is None:
        return _incomplete(
            params,
            f"暂不支持目的地「{dest_raw}」。"
            + (f"请选择有资料的常用城市：{'、'.join(options)} 等。" if options else "请换一个目的地。"),
            "dest",
            options=options,
        )

    if days is None:
        return _incomplete(
            params,
            "这个行程还差一点信息才能定下来：请告诉我想玩几天（1–30 天）。",
            "days",
        )

    parsed = ParsedConstraint(
        dest=dest,
        origin=origin,
        days=days,
        budget_cny=_optional_int(raw.get("budget_cny")),
        start_date=raw.get("start_date"),
        members=raw.get("members", ["成人"]),
        interests=interests,
        constraints=constraints,
    )
    params.update(parsed.model_dump())
    return parsed, ParamResult(params=params, complete=True)

