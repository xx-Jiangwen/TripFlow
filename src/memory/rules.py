"""Deterministic memory classification and repair rules (design §8.6).

The language model can propose memories, but only these host-owned rules can make
one active. This module deliberately has no model or storage dependency.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

GLOBAL_CATEGORIES = {"diet", "mobility", "home"}
TRIP_CATEGORIES = {
    "companion", "pace", "interest", "visited", "date", "trip_date", "note",
}
ALLOWED_CATEGORIES = {
    "diet", "mobility", "pace", "interest", "visited",
    "companion", "home", "note", "date", "trip_date",
}
SENSITIVE_CATEGORIES = {"mobility"}

_NEGATIVE_DIET = re.compile(
    r"(?:我|本人)?(?:其实|现在)?(?:不吃|不能吃|忌口|过敏于)\s*"
    r"(海鲜|虾|蟹|辣|猪肉|牛肉|羊肉|鸡肉|奶|蛋|麸质|花生|坚果|清真|[^，。,.!?！？\s]{1,12})"
)
_POSITIVE_DIET = re.compile(
    r"(?:我|本人)(?:其实|现在)?(?:吃|能吃|可以吃)\s*"
    r"(海鲜|虾|蟹|辣|猪肉|牛肉|羊肉|鸡肉|奶|蛋|花生|坚果|[^，。,.!?！？\s]{1,12})"
)
_MOBILITY = re.compile(
    r"(我(?:走不了|走不远|行动不便|坐轮椅|腿脚不便|不能走太久)[^，。,.!?！？]{0,20})"
)
_PACE = re.compile(
    r"((?:这次|这趟|本次)?[^，。,.!?！？]{0,12}"
    r"(?:不想太累|轻松一点|慢节奏|别太赶|不要赶|行程松一点))"
)
_COMPANION = re.compile(
    r"((?:这次|这趟)?带(?:老人|长辈|孩子|小孩|儿童|婴儿)[^，。,.!?！？]{0,16})"
)
_HOME = re.compile(r"(我(?:住在|家在|来自)\s*[^，。,.!?！？]{1,20})")
_INTEREST = re.compile(r"(我(?:喜欢|偏爱|爱好)\s*[^，。,.!?！？]{1,24})")
_RELIGIOUS_DIET = re.compile(r"(清真|宗教饮食|素食|纯素)")
_CORRECTION = re.compile(
    r"(?:不是|不再|其实|纠正一下|记错了|改成|改为)[^，。,.!?！？]{0,24}"
)


@dataclass(frozen=True)
class ExplicitMemory:
    category: str
    value: Any
    evidence: str
    correction: bool = False


def normalize_category(category: str | None) -> str:
    value = (category or "").strip().lower()
    return value if value in ALLOWED_CATEGORIES else "note"


def default_scope(category: str | None) -> str:
    normalized = normalize_category(category)
    if normalized in GLOBAL_CATEGORIES:
        return "global"
    return "trip"


def canonical_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def value_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def is_sensitive(category: str, value: Any) -> bool:
    normalized = normalize_category(category)
    text = value_text(value)
    return normalized in SENSITIVE_CATEGORIES or (
        normalized == "diet"
        and any(word in text for word in ("宗教", "清真", "素食", "纯素"))
    )


def evidence_quotes_user(evidence: str, user_text: str) -> bool:
    quote = re.sub(r"\s+", "", (evidence or "").strip())
    source = re.sub(r"\s+", "", user_text or "")
    return bool(quote) and quote[:80] in source


def explicit_memories(text: str) -> list[ExplicitMemory]:
    """Return only statements explicitly authored by the user in this turn."""
    source = (text or "").strip()
    if not source:
        return []
    found: list[ExplicitMemory] = []

    religion = _RELIGIOUS_DIET.search(source)
    if religion:
        found.append(ExplicitMemory(
            "diet",
            {"religious": religion.group(1), "restriction": "宗教饮食"},
            source,
        ))
    else:
        negative = _NEGATIVE_DIET.search(source)
        if negative:
            found.append(ExplicitMemory(
                "diet", {"restriction": negative.group(1)}, source,
            ))
        else:
            positive = _POSITIVE_DIET.search(source)
            if positive:
                found.append(ExplicitMemory(
                    "diet", {"accepts": positive.group(1)}, source,
                    correction=bool(_CORRECTION.search(source) or _POSITIVE_DIET.search(source)),
                ))

    mobility = _MOBILITY.search(source)
    if mobility:
        found.append(ExplicitMemory("mobility", {"limitation": mobility.group(1)}, source))
    pace = _PACE.search(source)
    if pace:
        found.append(ExplicitMemory("pace", {"preference": pace.group(1)}, source))
    companion = _COMPANION.search(source)
    if companion:
        found.append(ExplicitMemory("companion", {"description": companion.group(1)}, source))
    home = _HOME.search(source)
    if home:
        found.append(ExplicitMemory("home", {"description": home.group(1)}, source))
    interest = _INTEREST.search(source)
    if interest and not any(item.category == "diet" for item in found):
        found.append(ExplicitMemory("interest", {"description": interest.group(1)}, source))

    seen: set[tuple[str, str]] = set()
    unique: list[ExplicitMemory] = []
    for item in found:
        key = (item.category, canonical_value(item.value))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def human_value(category: str, value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in (
            "restriction", "religious", "limitation", "preference",
            "description", "accepts", "style", "date",
        ):
            if value.get(key):
                return str(value[key])
        return canonical_value(value)
    return value_text(value)

