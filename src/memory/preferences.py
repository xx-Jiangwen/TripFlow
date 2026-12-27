"""Strict long-term preference values shared by model parsing and persistence.

This module is deliberately about shapes and normalization, not natural-language
understanding.  A model may propose one of these values; it may not invent a
new category, shape or label, and it may not turn a trip parameter into a
long-term preference.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PreferenceCategory = Literal[
    "diet", "mobility", "pace", "interest", "home", "note",
]

LONG_TERM_CATEGORIES = (
    "diet", "mobility", "pace", "interest", "home", "note",
)
GLOBAL_CATEGORIES = frozenset({"diet", "mobility", "home"})
SINGLE_VALUED_CATEGORIES = frozenset({"pace", "home"})
MULTI_VALUED_CATEGORIES = frozenset({"diet", "mobility", "interest", "note"})

MOBILITY_VALUES = (
    "轮椅", "提重物", "爬楼梯", "站太久", "走远", "走太久",
    "行动不便", "腿脚不好",
)
PACE_VALUES = ("慢", "适中", "快")
RELIGIOUS_DIET_VALUES = ("清真", "素食", "纯素", "宗教饮食")

_SHORT_VALUE = re.compile(r"^[\u3400-\u9fffA-Za-z0-9·+._ -]{1,32}$")
_HUMAN_VALUE = re.compile(r"^[^\x00-\x1f\x7f<>{}\[\]]{1,500}$")
_NO_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TRIP_PARAMETER = re.compile(
    r"(?:"
    r"同行(?:人数|\s*\d+\s*人|者|人|伙伴|成员)"
    r"|(?:随行|同行)\s*\d+\s*(?:人|位)"
    r"|\d+\s*(?:位|个)?同行(?:人|者)?"
    r"|(?:房型|房间数|房间类型|大床房|双床房|标间|套房)"
    r"|(?:出发|返程|入住|退房|结束|开始)(?:日期|时间)"
    r"|(?:预算|总价|人均)\s*(?:[:=：]|[¥￥]?\s*\d)"
    r"|(?:start_date|end_date|room_type|count|rooms?|travelers?|people|budget|trip_id)"
    r"\s*[:=]"
    r"|\d{4}\s*[-/.年]\s*\d{1,2}(?:\s*[-/.月]\s*\d{1,2}\s*日?)?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*日"
    r")",
    re.IGNORECASE,
)


class PreferenceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote: str = Field(min_length=1, max_length=500)
    source: Literal["user"] = "user"


class PreferenceCandidate(BaseModel):
    """One model-authored long-term preference proposal.

    Value shapes are intentionally small and closed:

    - diet: ``{"restriction": "海鲜"}``, ``{"accepts": "海鲜"}`` or
      ``{"religious": "清真", "restriction": "宗教饮食"}``;
    - mobility: ``{"limitation": "走太久"}``;
    - pace: ``{"preference": "慢"}``;
    - interest: ``{"description": "博物馆"}`` (optional ``polarity``) or a
      short list of topic strings;
    - home: ``{"description": "上海"}``;
    - note: ``{"text": "..."}``.
    """

    model_config = ConfigDict(extra="forbid")

    category: PreferenceCategory
    value: str | list[str] | dict[str, Any]
    evidence: PreferenceEvidence
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    explicit: bool = False
    correction: bool = False

    @field_validator("value")
    @classmethod
    def _strict_value(cls, value: Any, info: Any) -> Any:
        category = info.data.get("category")
        if category is None:
            return value
        canonicalize_preference(category, value)
        return value


@dataclass(frozen=True)
class CanonicalPreference:
    category: str
    value: dict[str, Any]
    key: str
    human_value: str
    scope: str

    @property
    def sensitive(self) -> bool:
        return self.category in {"mobility", "diet"} and (
            self.category == "mobility"
            or bool(self.value.get("religious"))
            or self.value.get("restriction") == "宗教饮食"
        )


def _text(value: Any, *, field: str, limit: int = 32, human: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    text = re.sub(r"\s+", " ", value).strip().strip("。.!！,，;；")
    if not text or len(text) > limit or _NO_CONTROL.search(text):
        raise ValueError(f"{field} is empty, too long, or contains control characters")
    pattern = _HUMAN_VALUE if human else _SHORT_VALUE
    if not pattern.fullmatch(text):
        raise ValueError(f"{field} is not a bounded preference value")
    if text in {"一个人", "独自一人", "房型"} or _TRIP_PARAMETER.search(text):
        raise ValueError("trip parameters are not long-term preferences")
    return text


def _exact_keys(value: dict[str, Any], required: set[str], optional: set[str] = set()) -> None:
    keys = set(value)
    if not required.issubset(keys) or not keys.issubset(required | optional):
        raise ValueError("preference object has unknown or missing fields")


def _one(pref: CanonicalPreference) -> tuple[CanonicalPreference, ...]:
    return (pref,)


def canonicalize_preference(
    category: str, value: Any,
) -> tuple[CanonicalPreference, ...]:
    """Return one or more strict canonical values, or reject the candidate."""
    if category not in LONG_TERM_CATEGORIES:
        raise ValueError("only diet/mobility/pace/interest/home/note are long-term preferences")

    if category == "diet":
        if not isinstance(value, dict):
            raise ValueError("diet value must be a structured restriction or acceptance")
        keys = set(value)
        if keys in ({"restriction"}, {"restriction", "religious"}):
            _exact_keys(value, {"restriction"}, {"religious"})
            religious = value.get("religious")
            if religious is not None:
                if religious not in RELIGIOUS_DIET_VALUES:
                    raise ValueError("unsupported religious diet label")
                if value["restriction"] != "宗教饮食":
                    raise ValueError("religious diet must use restriction=宗教饮食")
                return _one(CanonicalPreference(
                    "diet",
                    {"religious": religious, "restriction": "宗教饮食"},
                    f"不吃 {religious}",
                    f"不吃{religious}",
                    "global",
                ))
            food = _text(value["restriction"], field="diet.restriction", limit=24)
            if food.startswith(("不", "没", "忌")):
                raise ValueError("diet.restriction must be a food or dietary topic")
            return _one(CanonicalPreference(
                "diet", {"restriction": food}, f"不吃 {food}",
                f"不吃{food}", "global",
            ))
        _exact_keys(value, {"accepts"})
        food = _text(value["accepts"], field="diet.accepts", limit=24)
        if food.startswith(("不", "没", "忌")):
            raise ValueError("diet.accepts must be positive")
        return _one(CanonicalPreference(
            "diet", {"accepts": food}, f"吃 {food}", f"吃{food}", "global",
        ))

    if category == "mobility":
        if not isinstance(value, dict):
            raise ValueError("mobility value must be a structured limitation")
        _exact_keys(value, {"limitation"})
        raw = _text(value["limitation"], field="mobility.limitation")
        aliases = {
            "不能走太久": "走太久", "走不了": "走太久",
            "走不了太久": "走太久",
            "不能走太远": "走远", "走不远": "走远",
            "不能走很远": "走远", "不能提重物": "提重物",
            "不能爬楼梯": "爬楼梯", "不能站太久": "站太久",
        }
        limitation = aliases.get(raw, raw)
        if limitation not in MOBILITY_VALUES:
            raise ValueError("mobility.limitation is not an allowed enum value")
        return _one(CanonicalPreference(
            "mobility", {"limitation": limitation},
            f"不能 {limitation}", limitation, "global",
        ))

    if category == "pace":
        if not isinstance(value, dict):
            raise ValueError("pace value must be a structured preference")
        _exact_keys(value, {"preference"})
        raw = _text(value["preference"], field="pace.preference")
        aliases = {
            "非常慢": "慢", "慢节奏": "慢", "轻松": "慢",
            "不紧不慢": "适中", "正常": "适中", "紧凑": "快",
        }
        pace = aliases.get(raw, raw)
        if pace not in PACE_VALUES:
            raise ValueError("pace.preference must be 慢, 适中 or 快")
        return _one(CanonicalPreference(
            "pace", {"preference": pace}, pace, f"{pace}节奏", "trip",
        ))

    if category == "interest":
        if isinstance(value, list):
            if not value or len(value) > 10:
                raise ValueError("interest list must contain 1 to 10 topics")
            topics = [_text(item, field="interest.topic", limit=32) for item in value]
            if len(topics) != len(set(topics)):
                raise ValueError("interest list contains duplicates")
            return tuple(
                CanonicalPreference(
                    "interest", {"description": topic}, f"喜欢 {topic}",
                    f"喜欢 {topic}", "trip",
                )
                for topic in topics
            )
        if not isinstance(value, dict):
            raise ValueError("interest value must be a structured topic or list")
        _exact_keys(value, {"description"}, {"polarity"})
        topic = _text(value["description"], field="interest.description", limit=32)
        polarity_value = value.get("polarity", "positive")
        if polarity_value not in {"positive", "negative"}:
            raise ValueError("interest.polarity must be positive or negative")
        stored: dict[str, Any] = {"description": topic}
        if polarity_value == "negative":
            stored["polarity"] = "negative"
        negative = polarity_value == "negative"
        return _one(CanonicalPreference(
            "interest", stored,
            f"{'不喜欢' if negative else '喜欢'} {topic}",
            f"{'不喜欢' if negative else '喜欢'} {topic}", "trip",
        ))

    if category == "home":
        if not isinstance(value, dict):
            raise ValueError("home value must be a structured place")
        _exact_keys(value, {"description"})
        place = _text(value["description"], field="home.description", limit=24)
        if place.startswith(("不", "没")) or any(
            marker in place for marker in ("同行", "人数", "房间", "房型", "预算")
        ):
            raise ValueError("home.description must be a place")
        return _one(CanonicalPreference(
            "home", {"description": place}, place, place, "global",
        ))

    if not isinstance(value, dict):
        raise ValueError("note value must be structured text")
    _exact_keys(value, {"text"})
    note = _text(
        value["text"], field="note.text", limit=500, human=True,
    )
    return _one(CanonicalPreference(
        "note", {"text": note}, note, note, "trip",
    ))


def canonical_key(category: str, value: Any) -> str:
    return canonicalize_preference(category, value)[0].key


def canonical_json(category: str, value: Any) -> str:
    return json.dumps(
        canonicalize_preference(category, value)[0].value,
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def human_value(category: str, value: Any) -> str:
    """Display old or new rows defensively; never dump machine JSON."""
    try:
        return canonicalize_preference(category, value)[0].human_value
    except (TypeError, ValueError):
        if isinstance(value, dict):
            for key in (
                "restriction", "accepts", "limitation", "preference",
                "description", "text", "name", "topic", "style",
            ):
                item = value.get(key)
                if isinstance(item, str) and item.strip():
                    text = re.sub(r"\s+", " ", item).strip()
                    if _TRIP_PARAMETER.search(text) or _NO_CONTROL.search(text):
                        return "未识别的偏好"
                    return text
            return "未识别的偏好"
        if isinstance(value, list):
            texts = [
                re.sub(r"\s+", " ", item).strip()
                for item in value if isinstance(item, str) and item.strip()
            ]
            if texts and not any(_TRIP_PARAMETER.search(item) for item in texts):
                return "、".join(texts)
            return "未识别的偏好"
        if isinstance(value, str):
            text = re.sub(r"\s+", " ", value).strip()
            if text and not _TRIP_PARAMETER.search(text) and not _NO_CONTROL.search(text):
                return text
            return "未识别的偏好"
        return "未识别的偏好"


def editor_value(category: str, value: Any) -> Any:
    """Normalize an explicit edit from the preference form into a typed value.

    This accepts only a compact editor-friendly shorthand.  It is never used by
    dialogue parsing and cannot infer a category or trip parameter.
    """
    if not isinstance(value, str):
        return canonicalize_preference(category, value)[0].value
    text = value.strip()
    if category == "diet":
        if text.startswith("不吃"):
            value_text = text[2:].strip()
            if value_text in RELIGIOUS_DIET_VALUES:
                return {"religious": value_text, "restriction": "宗教饮食"}
            return {"restriction": value_text}
        if text.startswith("吃"):
            return {"accepts": text[1:].strip()}
        raise ValueError("饮食请填写“不吃…”或“吃…”")
    if category == "mobility":
        return {"limitation": text}
    if category == "pace":
        return {"preference": text}
    if category == "interest":
        negative = text.startswith("不喜欢")
        topic = text[3:].strip() if negative else text.removeprefix("喜欢").strip()
        return {"description": topic, **({"polarity": "negative"} if negative else {})}
    if category == "home":
        return {"description": text}
    if category == "note":
        return {"text": text}
    raise ValueError("unsupported preference category")
