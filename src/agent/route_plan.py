"""Pure data model and pricing helpers for multi-city route comparison."""

from __future__ import annotations

import copy
import itertools
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.destinations import SUPPORTED_CITIES

from .resolver import parse_date_value, parse_route
from .travel_state import parse_day_number, parse_day_range_from_text

RouteLookupStatus = Literal[
    "ok", "empty", "error", "timeout", "auth", "skipped", "unavailable",
    "pending",
]
_NUMBER_TEXT = r"(?:\d+|[一二两三四五六七八九十]+)"
_USER_PRICE = re.compile(
    r"^\s*"
    r"(?:(?:价格|大概|大约|约|差不多)\s*(?:是|为)?\s*)?"
    r"[¥￥]?\s*"
    r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"\s*(?:元|块钱|块|左右|上下|吧)?"
    r"\s*$"
)
ROOM_TYPE_MAX_LENGTH = 20
RoomType = str

def draft_end_date(start: date, days_total: int, return_to_origin: bool) -> date:
    """Single source of truth for a draft's inclusive end date."""
    return start + timedelta(days=max(0, days_total - (1 if return_to_origin else 0)))


PREFERENCE_OPTIONS = [
    "经典景点｜第一次去，标志性景点都想看",
    "美食优先｜吃和逛并重",
    "轻松慢游｜少赶路，多留白",
    "人文历史｜博物馆、古迹、老街",
    "自然风光｜山水、公园、徒步",
    "拍照出片｜机位、观景、夜景",
]


def _city_name(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city


class RouteDraft(BaseModel):
    """Mutable-by-copy route constraints shared by the host and planner."""

    model_config = ConfigDict(extra="ignore")

    origin: str | None = None
    destinations: list[str] | None = None
    days_total: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    preferences: str | None = None
    days_per_city: list[int] | None = None
    order: list[str] | None = None
    return_to_origin: bool = True
    travelers: int = Field(default=1, ge=1, le=9)
    room_type: str = Field(default="大床房", min_length=1, max_length=ROOM_TYPE_MAX_LENGTH)
    party_confirmed: bool = False
    leg_overrides: dict[str, dict[str, Any]] | None = None
    pending: str | None = None
    pending_leg: str | None = None
    pending_legs: list[str] = Field(default_factory=list)
    pending_hotel_keys: list[list[str]] = Field(default_factory=list)
    asked_legs: list[str] = Field(default_factory=list)
    many_legs_asked: bool = False
    hotel_question_asked: bool = False
    suppress_missing_questions: bool = False
    date_error: str | None = None
    answer_error: str | None = None
    destination_error: str | None = None
    notes: list[str] = Field(default_factory=list)

    @field_validator("origin", mode="before")
    @classmethod
    def _normalize_origin(cls, value: Any) -> Any:
        return _city_name(value)

    @field_validator("room_type", mode="before")
    @classmethod
    def _normalize_room_type(cls, value: Any) -> Any:
        if value is None:
            return "大床房"
        if not isinstance(value, str):
            raise ValueError("房型必须是字符串")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("房型不能为空")
        if len(cleaned) > ROOM_TYPE_MAX_LENGTH:
            raise ValueError(f"房型不能超过 {ROOM_TYPE_MAX_LENGTH} 个字符")
        return cleaned

    @field_validator("destinations", "order", mode="before")
    @classmethod
    def _normalize_city_list(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("城市列表必须是数组")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("城市名必须是字符串")
            city = _city_name(item)
            if city and city not in out:
                out.append(city)
        return out

    @field_validator("days_per_city", mode="before")
    @classmethod
    def _validate_days_per_city(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("每城天数必须是整数数组")
        if any(type(item) is not int or item < 1 for item in value):
            raise ValueError("每城天数必须是不小于 1 的整数")
        return list(value)

    @model_validator(mode="after")
    def _normalize_and_validate_destinations(self) -> "RouteDraft":
        destinations = list(self.destinations or [])
        if self.origin:
            removed = [city for city in destinations if city == self.origin]
            destinations = [city for city in destinations if city != self.origin]
            if removed:
                note = f"已忽略与出发地相同的城市：{self.origin}"
                if note not in self.notes:
                    self.notes.append(note)
        self.destinations = destinations if self.destinations is not None else None
        if self.days_per_city is not None and len(self.days_per_city) != len(destinations):
            raise ValueError("每城天数的数量必须与目的地数量一致")
        if self.order is not None and (
            len(self.order) != len(destinations)
            or set(self.order) != set(destinations)
        ):
            invalid = "→".join(self.order) or "空"
            self.order = None
            note = f"已忽略无效的游玩顺序：{invalid}"
            if note not in self.notes:
                self.notes.append(note)
        if self.start_date is not None and self.days_total is not None:
            self.end_date = draft_end_date(
                self.start_date, self.days_total, self.return_to_origin,
            )
        return self


class Question(BaseModel):
    kind: str
    question: str
    options: list[str] = Field(default_factory=list)
    input_type: Literal["text", "date", "date_range", "party"] = "text"
    min: str | None = None
    max: str | None = None
    option_sources: list[list[dict[str, Any]]] | None = None


@dataclass(frozen=True)
class DateAnswerCheck:
    answer: dict[str, Any] | None = None
    feedback: str | None = None
    partial: dict[str, Any] | None = None


class RouteLeg(BaseModel):
    key: str
    origin: str
    dest: str
    date: str
    mode: Literal["flight", "train", "user", "missing"] = "flight"
    status: RouteLookupStatus = "empty"
    price_cny: int | float | None = None
    carrier: str = ""
    dep_time: str = ""
    arr_time: str = ""
    dep_place: str = ""
    arr_place: str = ""
    duration_min: int | float | None = None
    url: str = ""
    source: str = ""
    demo: bool = False
    cached: bool = False
    message: str = ""


class RouteStay(BaseModel):
    city: str
    checkin: str
    checkout: str
    nights: int
    status: RouteLookupStatus = "empty"
    price_cny_per_night: int | float | None = None
    total_cny: int | float | None = None
    hotels: list[dict[str, Any]] = Field(default_factory=list)
    source: str = ""
    demo: bool = False
    cached: bool = False
    message: str = ""


class RouteCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int
    rank: int | None = None
    complete: bool = False
    order: list[str]
    flight_cny: int | float | None = None
    hotel_cny: int | float | None = None
    total_cny: int | float | None = None
    partial_cny: int | float = 0
    legs: list[RouteLeg] = Field(default_factory=list)
    stays: list[RouteStay] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    travelers: int = 1
    rooms: int = 1
    room_type: str = "大床房"
    return_to_origin: bool = True
    dropped: bool = False


class RouteQueryResult(BaseModel):
    """Normalized result for one flight or hotel query."""

    status: RouteLookupStatus = "ok"
    price_cny: int | float | None = None
    carrier: str = ""
    dep_time: str = ""
    arr_time: str = ""
    dep_place: str = ""
    arr_place: str = ""
    duration_min: int | float | None = None
    url: str = ""
    hotels: list[dict[str, Any]] = Field(default_factory=list)
    source: str = ""
    demo: bool = False
    cached: bool = False
    message: str = ""


@dataclass(frozen=True)
class QueryPlan:
    flights: list[tuple[str, str, str]]
    hotels: list[tuple[str, str, str]]

    @property
    def flight_keys(self) -> list[tuple[str, str, str]]:
        return self.flights

    @property
    def hotel_keys(self) -> list[tuple[str, str, str]]:
        return self.hotels

    @property
    def flight_queries(self) -> list[tuple[str, str, str]]:
        return self.flights

    @property
    def hotel_queries(self) -> list[tuple[str, str, str]]:
        return self.hotels


def propose_splits(destinations: list[str], days_total: int) -> list[list[int]]:
    """Return up to three concrete allocations, keeping only distinct plans."""
    count = len(destinations)
    if count < 1 or days_total < count or count > 3:
        return []
    base, remainder = divmod(days_total, count)
    if count == 1:
        return [[days_total]]

    plans: list[list[int]] = []

    last = [base] * count
    last[-1] += remainder
    plans.append(last)

    first = [base] * count
    first[0] += remainder
    plans.append(first)

    spread = [base + (1 if index < remainder else 0) for index in range(count)]
    plans.append(spread)

    unique: list[list[int]] = []
    for plan in plans:
        if plan not in unique:
            unique.append(plan)
    return unique[:3]


def _split_option(destinations: list[str], split: list[int]) -> str:
    return " · ".join(
        f"{city} {days} 天" for city, days in zip(destinations, split, strict=True)
    )


_DATE_TOKEN = re.compile(
    r"(?<!\d)(?:"
    r"(?P<iso_year>20\d{2})-(?P<iso_month>\d{1,2})-(?P<iso_day>\d{1,2})"
    r"|"
    r"(?:(?P<cn_year>20\d{2})\s*年\s*)?"
    r"(?P<cn_month>\d{1,2})\s*月\s*(?P<cn_day>\d{1,2})\s*[日号]"
    r")(?!\d)"
)
_DATE_RANGE_SEPARATOR = re.compile(
    r"\s*(?:到|至|~|～|—|–|(?<!\d)-(?!\d))\s*"
)
_DATE_LIKE_TOKEN = re.compile(
    r"(?<!\d)(?:"
    r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"|(?:20\d{2}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]"
    r"|\d{1,2}\s*[日号]"
    r")(?!\d)"
)


def invalid_date_token_feedback(text: str, today: date) -> str | None:
    """Name the first syntactically date-like token that cannot be a date."""
    for match in _DATE_LIKE_TOKEN.finditer(text or ""):
        token = re.sub(r"\s+", "", match.group(0))
        if parse_date_value(token, today) is None:
            return f"「{token}」不是有效日期，请重新输入"
    return None


def _yearless_date(month: int, day: int, today: date) -> date | None:
    for year in range(today.year, today.year + 9):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    return None


def _yearless_date_after(month: int, day: int, after: date) -> date | None:
    for year in range(after.year, after.year + 9):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= after:
            return candidate
    return None


def _parse_dates(text: str, today: date) -> list[date]:
    parsed: list[date] = []
    previous: date | None = None
    for match in _DATE_TOKEN.finditer(text or ""):
        try:
            if match.group("iso_year") is not None:
                candidate = date(
                    int(match.group("iso_year")),
                    int(match.group("iso_month")),
                    int(match.group("iso_day")),
                )
            elif match.group("cn_year") is not None:
                candidate = date(
                    int(match.group("cn_year")),
                    int(match.group("cn_month")),
                    int(match.group("cn_day")),
                )
            else:
                month = int(match.group("cn_month"))
                day = int(match.group("cn_day"))
                candidate = (
                    _yearless_date(month, day, today)
                    if previous is None
                    else _yearless_date_after(month, day, previous)
                )
        except ValueError:
            continue
        if candidate is not None:
            parsed.append(candidate)
            previous = candidate
    return parsed


def parse_date_pair(text: str, today: date) -> tuple[date, date] | None:
    """Return the first two ISO or Chinese dates in textual order."""
    parsed = _parse_dates(text, today)
    if len(parsed) < 2:
        return None
    return parsed[0], parsed[1]


def _date_role(text: str, parsed_date: date, today: date) -> str:
    """Return "end" when the date is explicitly marked as a return date."""
    for segment in re.split(r"[，,、；;\s]+", text or ""):
        if parse_date_value(segment, today) != parsed_date:
            continue
        if any(token in segment for token in ("回", "返")) and not any(
            token in segment for token in ("出发", "启程", "去程")
        ):
            return "end"
        return "start"
    return "start"


def parse_single_date(text: str, today: date) -> tuple[date | None, str]:
    """Return the first valid date and whether the text marks it as return."""
    parsed = _parse_dates(text, today)
    if not parsed:
        return None, "start"
    return parsed[0], _date_role(text, parsed[0], today)


def _parse_date_range_answer(text: str, today: date) -> list[date]:
    raw = (text or "").strip()
    parsed = _parse_dates(raw, today)
    if len(parsed) >= 2:
        return parsed[:2]
    for separator in _DATE_RANGE_SEPARATOR.finditer(raw):
        left = raw[:separator.start()].strip()
        right = raw[separator.end():].strip()
        if not left or not right:
            continue
        start = parse_date_value(left, today)
        end = parse_date_value(right, today)
        if start is not None and end is not None:
            return [start, end]
    relative = [
        candidate
        for part in re.split(r"[，,、；;\s]+", raw)
        if part and (candidate := parse_date_value(part, today)) is not None
    ]
    if relative:
        return relative[:2]
    return parsed


def _single_date_range_feedback(
    text: str,
    parsed_date: date,
    today: date,
) -> str:
    role = _date_role(text, parsed_date, today)
    if role == "end":
        return (
            f"只认出了返程日期 {parsed_date.month}月{parsed_date.day}日，"
            "还缺出发日期"
        )
    return (
        f"只认出了出发日期 {parsed_date.month}月{parsed_date.day}日，"
        "还缺返程日期"
    )


def _date_question(
    kind: str,
    question: str,
    today: date,
) -> Question:
    return Question(
        kind=kind,
        question=question,
        input_type="date" if kind in {"start_date", "end_date"} else "date_range",
        min=today.isoformat(),
        max=(today + timedelta(days=365)).isoformat(),
    )


def _with_date_feedback(question: Question, draft: RouteDraft) -> Question:
    feedback = draft.answer_error or draft.date_error
    if (
        question.kind == "destinations"
        and draft.destination_error
        and not draft.answer_error
    ):
        feedback = draft.destination_error
    if not feedback:
        return question
    feedback = feedback.strip().rstrip("。")
    if question.kind == "too_few_days" and draft.date_error and not draft.answer_error:
        text = f"{feedback}。{question.question}"
    elif any(marker in feedback for marker in (
        "输入或用日历选择",
        "重新输入",
        "重新选择",
        "重试",
        "请直接输入",
        "还缺",
        "请换一个城市",
        "请直接告诉",
        "请点上面的选项",
        "或按「",
    )):
        text = f"{question.question}{feedback}。"
    else:
        text = f"{question.question}{feedback}，请重新选择。"
    return question.model_copy(update={"question": text})


def with_route_feedback(question: Question, draft: RouteDraft) -> Question:
    return _with_date_feedback(question, draft)


def next_question(draft: RouteDraft, today: date) -> Question | None:
    """Return the first missing or invalid route constraint in fixed priority order."""
    def ask(question: Question) -> Question:
        return _with_date_feedback(question, draft)

    if not draft.origin:
        return ask(Question(kind="origin", question="从哪里出发？"))
    destinations = draft.destinations or []
    if draft.destination_error or not destinations:
        return ask(Question(kind="destinations", question="想去哪些城市？"))
    if len(destinations) > 3:
        return ask(Question(
            kind="too_many",
            question="这次先比较哪 3 个城市？（目前最多比较 3 个）",
        ))
    total = draft.days_total
    valid_total = total if total is not None and 1 <= total <= 30 else None
    valid_start = draft.start_date is not None and draft.start_date >= today
    if not valid_start:
        if valid_total is None:
            return ask(
                _date_question(
                    "date_range",
                    "哪天出发、哪天返程？",
                    today,
                ),
            )
        return ask(
            _date_question("start_date", "哪天出发？", today),
        )
    if valid_total is None:
        return ask(
            _date_question("end_date", "哪天返程？", today),
        )
    if valid_total < len(destinations):
        return ask(
            Question(
                kind="too_few_days",
                question=f"只有 {valid_total} 天，不够每个城市至少 1 天，要玩几天？",
            ),
        )
    if not (draft.preferences or "").strip():
        return ask(Question(
            kind="preferences",
            question="这次更想怎么玩？",
            options=list(PREFERENCE_OPTIONS),
            input_type="text",
        ))
    if draft.days_per_city is None:
        options = [
            _split_option(destinations, split)
            for split in propose_splits(destinations, valid_total)
        ]
        return ask(Question(
            kind="days_per_city",
            question="每个城市各玩几天？",
            options=options,
        ))
    allocated = sum(draft.days_per_city)
    if allocated != valid_total:
        return ask(Question(
            kind="days_mismatch",
            question=f"加起来是 {allocated} 天，和你说的 {valid_total} 天不一致，按哪个？",
            options=[
                f"按 {valid_total} 天｜请重新分配",
                f"按 {allocated} 天｜把总天数改成 {allocated} 天",
            ],
        ))
    return None


def _validate_date_pair(
    start: date,
    end: date,
    destinations: list[str],
    today: date,
) -> DateAnswerCheck:
    if end < start:
        return DateAnswerCheck(feedback="返程日期不能早于出发日期")
    if start < today:
        return DateAnswerCheck(feedback="出发日期不能早于今天")
    total = (end - start).days + 1
    if total > 30:
        return DateAnswerCheck(
            feedback=(
                f"从 {start.isoformat()} 到 {end.isoformat()} 是 {total} 天，"
                "超过了 30 天，请缩短"
            ),
        )
    if total < len(destinations):
        feedback = (
            f"从 {start.isoformat()} 到 {end.isoformat()} 是 {total} 天，"
            "不够每城 1 天，请调整日期"
        )
        return DateAnswerCheck(
            feedback=feedback,
            partial={
                "start_date": start,
                "days_total": total,
                "date_error": feedback,
            },
        )
    return DateAnswerCheck(answer={"end_date": end, "days_total": total})


def check_date_answer(
    draft: RouteDraft,
    text: str,
    today: date,
) -> DateAnswerCheck | None:
    """Validate a pending date answer without applying it to the draft."""
    kind = (draft.pending or "").removeprefix("route_")
    raw = (text or "").strip()
    if kind in {"start_date", "end_date", "date_range"}:
        invalid = invalid_date_token_feedback(raw, today)
        if invalid:
            return DateAnswerCheck(feedback=invalid)
    if kind == "start_date":
        start = parse_date_value(raw, today)
        if start is None:
            return None
        if start < today:
            return DateAnswerCheck(feedback="出发日期不能早于今天")
        return DateAnswerCheck(answer={"start_date": start})
    if kind == "end_date":
        end = parse_date_value(raw, today)
        start = draft.start_date
        if end is None or start is None:
            return None
        return _validate_date_pair(
            start,
            end,
            list(draft.destinations or []),
            today,
        )
    if kind == "date_range":
        parsed = _parse_date_range_answer(raw, today)
        if len(parsed) < 2:
            if len(parsed) == 1:
                return DateAnswerCheck(feedback=_single_date_range_feedback(
                    raw, parsed[0], today,
                ))
            return None
        checked = _validate_date_pair(
            parsed[0],
            parsed[1],
            list(draft.destinations or []),
            today,
        )
        if checked.answer is not None:
            return DateAnswerCheck(answer={
                "start_date": parsed[0],
                **checked.answer,
            })
        return checked
    if kind in _DATE_CHANGE_KINDS:
        return _parse_date_change_answer(draft, raw, today)
    return None


_DATE_CHANGE_KINDS = frozenset({
    "origin", "destinations", "too_many", "days_total", "too_few_days",
    "preferences", "days_per_city", "days_mismatch",
})
_DATE_CHANGE_TOKEN = re.compile(
    r"(?<!\d)(?:"
    r"(?P<iso_year>20\d{2})[-/.](?P<iso_month>\d{1,2})[-/.](?P<iso_day>\d{1,2})"
    r"|(?:(?P<cn_year>20\d{2})\s*年\s*)?"
    r"(?P<cn_month>\d{1,2})\s*月\s*(?P<cn_day>\d{1,2})\s*[日号]"
    r"|(?P<day_only>\d{1,2})\s*[日号]"
    r")(?!\d)"
)
_DATE_CHANGE_MARKERS = (
    "改成", "改为", "改到", "改一下", "改回", "换成", "换到",
    "调整", "变更", "修改", "变成", "推迟", "提前", "延后", "晚点", "早点", "改",
)
_DATE_ROLE_MARKERS = (
    ("end", ("回来", "返程", "回程", "返回", "回去", "回城", "返")),
    ("start", ("出发", "启程", "去程", "动身")),
)


def _format_route_date(value: date) -> str:
    return f"{value.year}年{value.month}月{value.day}日"


def _date_token_role(raw: str, start: int, end: int) -> str | None:
    delimiters = "，,。；;、\n"
    seg_start = 0
    for index in range(start - 1, -1, -1):
        if raw[index] in delimiters:
            seg_start = index + 1
            break
    seg_end = len(raw)
    for index in range(end, len(raw)):
        if raw[index] in delimiters:
            seg_end = index
            break
    segment = raw[seg_start:seg_end]
    token_start = start - seg_start
    token_end = end - seg_start
    best: tuple[int, int, str] | None = None
    for role, markers in _DATE_ROLE_MARKERS:
        for marker in markers:
            pos = segment.find(marker)
            while pos != -1:
                if pos + len(marker) <= token_start:
                    distance = token_start - (pos + len(marker))
                    direction = 1
                elif pos >= token_end:
                    distance = pos - token_end
                    direction = 0
                else:
                    distance = 0
                    direction = 0
                candidate = (distance, direction, role)
                if best is None or candidate < best:
                    best = candidate
                pos = segment.find(marker, pos + 1)
    return best[2] if best is not None else None


def _date_change_tokens(raw: str) -> list[dict[str, Any]] | None:
    matches = list(_DATE_CHANGE_TOKEN.finditer(raw))
    if not matches:
        return None
    has_change = any(marker in raw for marker in _DATE_CHANGE_MARKERS)
    tokens: list[dict[str, Any]] = []
    for match in matches:
        if match.group("iso_year") is not None:
            year: int | None = int(match.group("iso_year"))
            month: int | None = int(match.group("iso_month"))
            day = int(match.group("iso_day"))
        elif match.group("cn_month") is not None:
            cn_year = match.group("cn_year")
            year = int(cn_year) if cn_year is not None else None
            month = int(match.group("cn_month"))
            day = int(match.group("cn_day"))
        else:
            year = None
            month = None
            day = int(match.group("day_only"))
        tokens.append({
            "raw": match.group(0),
            "role": _date_token_role(raw, match.start(), match.end()),
            "year": year,
            "month": month,
            "day": day,
        })
    if not has_change and not any(token["role"] for token in tokens):
        return None
    return tokens


def _resolve_date_change_token(
    token: Mapping[str, Any],
    draft: RouteDraft,
    today: date,
) -> date | None:
    role = token.get("role")
    year = token.get("year")
    month = token.get("month")
    day = int(token.get("day") or 0)
    if month is not None:
        if year is not None:
            try:
                return date(int(year), int(month), day)
            except ValueError:
                return None
        anchor = (
            draft.start_date if role == "start"
            else draft.end_date if role == "end"
            else None
        ) or draft.start_date or today
        try:
            candidate = date(anchor.year, int(month), day)
        except ValueError:
            return None
        minimum = (
            today if role == "start"
            else (draft.start_date or today) if role == "end"
            else today
        )
        for _ in range(8):
            if candidate >= minimum:
                return candidate
            try:
                candidate = date(candidate.year + 1, int(month), day)
            except ValueError:
                return None
        return candidate if candidate >= minimum else None
    anchor = (
        draft.start_date if role == "start"
        else draft.end_date if role == "end"
        else None
    ) or draft.start_date or draft.end_date or today
    try:
        return date(anchor.year, anchor.month, day)
    except ValueError:
        return None


def _parse_date_change_answer(
    draft: RouteDraft,
    text: str,
    today: date,
) -> DateAnswerCheck | None:
    raw = (text or "").strip()
    if not raw:
        return None
    tokens = _date_change_tokens(raw)
    if tokens is None:
        return None
    invalid = invalid_date_token_feedback(raw, today)
    if invalid:
        return DateAnswerCheck(feedback=invalid)
    ambiguous = (
        "没认出要改出发日期还是返程日期，请重新输入，"
        "例如「改成29号回来」或「改成25号出发」"
    )
    start_token = next((token for token in tokens if token["role"] == "start"), None)
    end_token = next((token for token in tokens if token["role"] == "end"), None)
    unknown = [token for token in tokens if token["role"] is None]
    if start_token is None and end_token is None:
        if len(tokens) == 2:
            start_token, end_token = tokens
        else:
            return DateAnswerCheck(feedback=ambiguous)
    elif start_token is None and unknown:
        start_token = unknown[0]
    elif end_token is None and unknown:
        end_token = unknown[0]
    resolved_start = (
        _resolve_date_change_token(start_token, draft, today)
        if start_token is not None else draft.start_date
    )
    resolved_end = (
        _resolve_date_change_token(end_token, draft, today)
        if end_token is not None else draft.end_date
    )
    if start_token is not None and resolved_start is None:
        return DateAnswerCheck(
            feedback=f"「{start_token['raw']}」不是有效日期，请重新输入",
        )
    if end_token is not None and resolved_end is None:
        return DateAnswerCheck(
            feedback=f"「{end_token['raw']}」不是有效日期，请重新输入",
        )
    if resolved_start is None:
        return DateAnswerCheck(feedback="还缺出发日期，请把出发和返程日期一起告诉我")
    if resolved_end is None:
        return DateAnswerCheck(feedback="还缺返程日期，请把出发和返程日期一起告诉我")
    checked = _validate_date_pair(
        resolved_start,
        resolved_end,
        list(draft.destinations or []),
        today,
    )
    if checked.answer is None:
        return DateAnswerCheck(feedback=checked.feedback)
    total = int(checked.answer["days_total"])
    old_start = draft.start_date
    old_end = draft.end_date
    if old_start == resolved_start and old_end == resolved_end:
        feedback = (
            f"日期没有变化，仍是 {_format_route_date(resolved_start)} 出发、"
            f"{_format_route_date(resolved_end)} 返程，共 {total} 天"
        )
    elif old_start == resolved_start:
        feedback = (
            f"已把返程日期改为 {_format_route_date(resolved_end)}，"
            f"行程共 {total} 天"
        )
    elif old_end == resolved_end:
        feedback = (
            f"已把出发日期改为 {_format_route_date(resolved_start)}，"
            f"行程共 {total} 天"
        )
    else:
        feedback = (
            f"已把行程改为 {_format_route_date(resolved_start)} 出发、"
            f"{_format_route_date(resolved_end)} 返程，共 {total} 天"
        )
    return DateAnswerCheck(answer={
        "start_date": resolved_start,
        "end_date": resolved_end,
        "days_total": total,
        "answer_feedback": feedback,
    })


def parse_days_per_city(text: str, destinations: list[str]) -> list[int] | None:
    """Parse city-labelled day counts or k bare counts in destination order."""
    raw = (text or "").strip()
    cities = [_city_name(city) for city in destinations]
    if not raw or not cities or any(not city for city in cities):
        return None

    labelled = True
    by_city: dict[str, int] = {}
    for city in cities:
        pattern = re.compile(
            rf"{re.escape(city)}市?\s*[：:]?\s*"
            rf"(?:(?:停留|计划|玩|住|待|游|逛|留|去)\s*)?"
            rf"({_NUMBER_TEXT})\s*天",
        )
        matches = list(pattern.finditer(raw))
        if len(matches) != 1:
            labelled = False
            break
        number = parse_day_number(matches[0].group(1))
        if number is None:
            labelled = False
            break
        by_city[city] = number
    if labelled:
        return [by_city[city] for city in cities]

    parts = re.split(r"\s*(?:[,，、/;；]|\s)\s*", raw)
    if len(parts) == len(cities):
        numbers: list[int] = []
        for part in parts:
            token = re.sub(r"天$", "", part.strip())
            number = parse_day_number(token)
            if number is None:
                numbers = []
                break
            numbers.append(number)
        if numbers:
            return numbers
    return None


def _answer_cities(text: str) -> tuple[str | None, list[str], tuple[str, ...]]:
    parsed = parse_route(text)
    invalid = parsed.invalid_mentions
    mentioned = [city for city in parsed.mentioned if city in SUPPORTED_CITIES]
    if parsed.explicit_replacement and parsed.destinations:
        destinations = [city for city in parsed.destinations if city in SUPPORTED_CITIES]
    else:
        destinations = [
            city for city in mentioned
            if parsed.origin is None or city != parsed.origin
        ]
    origin = parsed.origin if parsed.origin in SUPPORTED_CITIES else None
    if origin is None and len(mentioned) == 1:
        origin = mentioned[0]
    return origin, list(dict.fromkeys(destinations)), invalid


def parse_party_answer(text: str) -> dict[str, Any] | None:
    """Parse travelers and room type from the confirmation modal or free text."""
    raw = (text or "").strip()
    if not raw:
        return None
    # Capture any room type from 「1 间<房型>」 before dropping the count.
    room_type: str | None = None
    room_match = re.search(r"\d+\s*间\s*(?P<room>[^\s·,，。;；]+)", raw)
    if room_match:
        candidate = room_match.group("room").strip()
        if candidate and candidate != "间":
            room_type = candidate[:ROOM_TYPE_MAX_LENGTH]
    # Drop the room count (「1 间大床房」) so it is never mistaken for people.
    cleaned = re.sub(r"\d+\s*间\s*[^\s·,，。;；]*", " ", raw)
    if room_type is None:
        if "双床" in raw:
            room_type = "双床房"
        elif "大床" in raw:
            room_type = "大床房"
        else:
            residual = re.sub(
                r"(?:\d+|[一二两三四五六七八九])\s*(?:位|个)?\s*(?:人|成人|游客)",
                " ",
                cleaned,
            )
            residual = re.sub(
                r"同行|一共|总共|请|帮我|预订|订房|住|酒店|房间|房型",
                " ",
                residual,
            )
            residual = re.sub(r"[\s·,，。;；、:：!?！？]+", "", residual)
            if (
                residual
                and len(residual) <= ROOM_TYPE_MAX_LENGTH
                and re.search(r"[\u4e00-\u9fa5A-Za-z]", residual)
                and re.search(r"房|床|套|别墅|公寓|间|舱|榻|居", residual)
            ):
                room_type = residual
    travelers: int | None = None
    match = re.search(
        r"(\d+|[一二两三四五六七八九])\s*(?:位|个)?\s*(?:人|成人|游客)",
        cleaned,
    )
    if match:
        number = parse_day_number(match.group(1))
        if number is not None and 1 <= number <= 9:
            travelers = number
    elif re.fullmatch(r"\d+", cleaned.strip()):
        number = int(cleaned.strip())
        if 1 <= number <= 9:
            travelers = number
    if travelers is None and room_type is None:
        return None
    answer: dict[str, Any] = {"party_confirmed": True}
    if travelers is not None:
        answer["travelers"] = travelers
    if room_type is not None:
        answer["room_type"] = room_type
    return answer


def parse_answer(draft: RouteDraft, text: str, today: date) -> dict[str, Any] | None:
    """Parse a user's answer for the currently pending route question."""
    kind = (draft.pending or "").removeprefix("route_")
    raw = (text or "").strip()
    if not kind or not raw:
        return None

    if kind in _DATE_CHANGE_KINDS:
        changed = _parse_date_change_answer(draft, raw, today)
        if changed is not None:
            return changed.answer
    if kind == "origin":
        origin, _, invalid = _answer_cities(raw)
        return {"origin": origin} if origin and not invalid else None
    if kind in {"destinations", "too_many"}:
        _, destinations, invalid = _answer_cities(raw)
        return {"destinations": destinations} if destinations and not invalid else None
    if kind in {"days_total", "too_few_days"}:
        parsed = parse_day_range_from_text(raw)
        if parsed:
            return {"days_total": parsed[1]}
        number = parse_day_number(raw)
        return {"days_total": number} if number is not None else None
    if kind == "start_date":
        checked = check_date_answer(draft, raw, today)
        return checked.answer if checked is not None else None
    if kind in {"end_date", "date_range"}:
        checked = check_date_answer(draft, raw, today)
        return checked.answer if checked is not None else None
    if kind == "preferences":
        preference = raw.split("｜", 1)[0].strip()
        return {"preferences": preference} if preference else None
    if kind == "days_per_city":
        allocation = raw.split("｜", 1)[0].strip()
        parsed = parse_days_per_city(allocation, draft.destinations or [])
        return {"days_per_city": parsed} if parsed is not None else None
    if kind == "days_mismatch":
        total = draft.days_total
        allocated = sum(draft.days_per_city or [])
        if total is None or not draft.days_per_city:
            return None
        match = re.search(rf"按\s*({_NUMBER_TEXT})\s*天", raw)
        if not match:
            return None
        selected = parse_day_number(match.group(1))
        if selected == total:
            return {"days_per_city": None}
        if selected == allocated:
            return {"days_total": allocated}
    if kind == "leg":
        return _parse_leg_answer(draft, raw)
    if kind == "hotel":
        return _parse_hotel_answer(draft, raw)
    if kind == "party":
        return parse_party_answer(raw)
    return None


def _retry_route_keys(draft: RouteDraft, leg_keys: list[str]) -> list[list[str]]:
    """Return the exact transport query keys that a retry should bypass cache for."""
    overrides = draft.leg_overrides or {}
    keys: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    found: set[str] = set()
    for candidate in build_candidates(draft):
        for leg in candidate.legs:
            if leg.key not in leg_keys:
                continue
            found.add(leg.key)
            override = overrides.get(leg.key)
            mode = override.get("mode") if isinstance(override, Mapping) else None
            query = ("train" if mode == "train" else "flight", leg.origin, leg.dest, leg.date)
            if query not in seen:
                seen.add(query)
                keys.append(list(query))
    for key in leg_keys:
        if key in found:
            continue
        try:
            origin, dest, travel_date = key.split("-", 2)
        except ValueError:
            continue
        override = overrides.get(key)
        mode = override.get("mode") if isinstance(override, Mapping) else None
        query = ("train" if mode == "train" else "flight", origin, dest, travel_date)
        if query not in seen:
            seen.add(query)
            keys.append(list(query))
    return keys


def _positive_user_price(text: str) -> int | float | None:
    match = _USER_PRICE.fullmatch(text or "")
    if not match:
        return None
    value = float(match.group("amount").replace(",", ""))
    if not 1 <= value <= 50000:
        return None
    return int(value) if value.is_integer() else value


def _parse_leg_answer(draft: RouteDraft, raw: str) -> dict[str, Any] | None:
    if not draft.pending:
        return None
    bulk = draft.pending_leg is None
    keys = list(dict.fromkeys(
        draft.pending_legs if bulk else ([draft.pending_leg] if draft.pending_leg else [])
    ))
    if not keys:
        return None
    overrides = copy.deepcopy(draft.leg_overrides or {})
    clear = {
        "pending": None,
        "pending_leg": None,
        "pending_legs": [],
    }

    if "先看已有结果" in raw:
        return {
            **clear,
            "suppress_missing_questions": True,
        }

    if "全部改用火车" in raw:
        for key in keys:
            overrides[key] = {"mode": "train"}
        return {**clear, "leg_overrides": overrides}

    if "稍后重试" in raw or any(word in raw for word in ("重试", "再查一次", "再查")):
        return {
            **clear,
            "refresh_keys": _retry_route_keys(draft, keys),
        }

    if "改用火车" in raw:
        overrides[keys[0]] = {"mode": "train"}
        return {**clear, "leg_overrides": overrides}

    if "放弃" in raw and not bulk:
        overrides[keys[0]] = {"mode": "skip"}
        return {**clear, "leg_overrides": overrides}

    price = _positive_user_price(raw)
    if price is not None and not bulk:
        overrides[keys[0]] = {"mode": "user", "price_cny": price}
        return {**clear, "leg_overrides": overrides}
    return None


def _parse_hotel_answer(draft: RouteDraft, raw: str) -> dict[str, Any] | None:
    keys = [
        list(item) for item in draft.pending_hotel_keys
        if isinstance(item, list) and len(item) == 3
    ]
    clear = {
        "pending": None,
        "pending_hotel_keys": [],
    }
    if "先看已有结果" in raw:
        return {**clear, "suppress_missing_questions": True}
    if "稍后重试" in raw or any(word in raw for word in ("重试", "再查一次", "再查")):
        return {
            **clear,
            "refresh_keys": [["hotel", *item] for item in keys],
        }
    return None


def apply_leg_overrides(
    candidates: list[RouteCandidate],
    overrides: Mapping[str, Mapping[str, Any]] | None,
) -> list[RouteCandidate]:
    """Apply user choices to copies before any pricing or ranking happens."""
    configured = overrides or {}
    out: list[RouteCandidate] = []
    for candidate in candidates:
        item = copy.deepcopy(candidate)
        for leg in item.legs:
            override = configured.get(leg.key)
            if not isinstance(override, Mapping):
                continue
            mode = override.get("mode")
            if mode == "skip":
                item.dropped = True
            elif mode == "train":
                leg.mode = "train"
                leg.status = "empty"
                leg.price_cny = None
                leg.message = ""
            elif mode == "user":
                price = _amount(override.get("price_cny"))
                if price is not None:
                    leg.mode = "user"
                    leg.status = "ok"
                    leg.price_cny = price
                    leg.source = "user"
                    leg.demo = False
                    leg.cached = False
                    leg.message = "用户提供，非实时"
        out.append(item)
    return out


def build_candidates(draft: RouteDraft) -> list[RouteCandidate]:
    """Expand confirmed constraints into all requested city orders."""
    if not (
        draft.origin
        and draft.destinations
        and draft.start_date
        and draft.days_total
        and draft.days_per_city
    ):
        return []
    day_map = dict(zip(draft.destinations, draft.days_per_city, strict=True))
    orders = (
        [list(draft.order)]
        if draft.order
        else [list(order) for order in itertools.permutations(draft.destinations)]
    )
    start = draft.start_date
    rooms = math.ceil(draft.travelers / 2)
    candidates: list[RouteCandidate] = []
    for index, order in enumerate(orders):
        if any(city not in day_map for city in order):
            continue
        elapsed = 0
        current = draft.origin
        legs: list[RouteLeg] = []
        stays: list[RouteStay] = []
        for city in order:
            leg_date = start + timedelta(days=elapsed)
            legs.append(RouteLeg(
                key=f"{current}-{city}-{leg_date.isoformat()}",
                origin=current,
                dest=city,
                date=leg_date.isoformat(),
            ))
            nights_for_city = day_map[city]
            stays.append(RouteStay(
                city=city,
                checkin=leg_date.isoformat(),
                checkout=(leg_date + timedelta(days=nights_for_city)).isoformat(),
                nights=nights_for_city,
            ))
            elapsed += nights_for_city
            current = city
        if draft.return_to_origin:
            return_date = start + timedelta(days=draft.days_total - 1)
            legs.append(RouteLeg(
                key=f"{current}-{draft.origin}-{return_date.isoformat()}",
                origin=current,
                dest=draft.origin,
                date=return_date.isoformat(),
            ))
            last = stays[-1]
            last.checkout = return_date.isoformat()
            last.nights = max(0, (return_date - date.fromisoformat(last.checkin)).days)
        candidates.append(RouteCandidate(
            index=index,
            order=order,
            legs=legs,
            stays=stays,
            travelers=draft.travelers,
            rooms=rooms,
            room_type=draft.room_type,
            return_to_origin=draft.return_to_origin,
        ))
    return candidates


def query_plan(candidates: list[RouteCandidate]) -> QueryPlan:
    """Collect each flight and required hotel key once, preserving first-seen order."""
    flights: list[tuple[str, str, str]] = []
    hotels: list[tuple[str, str, str]] = []
    seen_flights: set[tuple[str, str, str]] = set()
    seen_hotels: set[tuple[str, str, str]] = set()
    for candidate in candidates:
        for leg in candidate.legs:
            key = (leg.origin, leg.dest, leg.date)
            if key not in seen_flights:
                seen_flights.add(key)
                flights.append(key)
        for stay in candidate.stays:
            if stay.nights <= 0:
                continue
            key = (stay.city, stay.checkin, stay.checkout)
            if key not in seen_hotels:
                seen_hotels.add(key)
                hotels.append(key)
    return QueryPlan(flights=flights, hotels=hotels)


def _value(source: Any, key: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def _lookup(
    results: Mapping[Any, Any],
    key: tuple[str, str, str],
    kind: str,
) -> Any:
    nested = results.get(kind)
    if isinstance(nested, Mapping):
        found = nested.get(key)
        if found is not None:
            return found
    singular = kind[:-1] if kind.endswith("s") else kind
    prefixed = (singular, *key)
    if prefixed in results:
        return results[prefixed]
    if key in results:
        return results[key]
    joined = "-".join(key)
    return results.get(joined)


def _amount(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return int(number) if number.is_integer() else number


def _money(value: float | int) -> int | float:
    return int(value) if float(value).is_integer() else value


def _status(result: Any) -> str:
    if result is None:
        return "empty"
    if isinstance(result, (int, float)) and not isinstance(result, bool):
        return "ok"
    status = _value(result, "status", "ok")
    status = str(getattr(status, "value", status) or "error").lower()
    if status in {
        "ok", "empty", "error", "timeout", "auth", "skipped",
        "unavailable", "pending",
    }:
        return status
    return "error"


def _message(result: Any, status: str) -> str:
    message = str(_value(result, "message", "") or "")
    if message:
        return message
    return {
        "empty": "未查到结果",
        "error": "查询失败",
        "timeout": "查询超时",
        "auth": "需要先连接授权",
        "unavailable": "查询来源不可用",
        "skipped": "无需查询",
        "pending": "查询中",
    }.get(status, "")


def _apply_price_result(
    candidate: RouteCandidate,
    results: Mapping[Any, Any],
    pending: set[tuple[str, ...]] | None = None,
) -> None:
    pending = pending or set()
    missing: list[str] = []
    flight_total = 0.0
    flight_failed = False
    hotel_total = 0.0
    hotel_failed = False

    for leg in candidate.legs:
        if leg.mode == "user" and leg.status == "ok" and leg.price_cny is not None:
            flight_total += float(leg.price_cny)
            continue
        requested_mode = "train" if leg.mode == "train" else "flight"
        raw = _lookup(
            results,
            (leg.origin, leg.dest, leg.date),
            "trains" if requested_mode == "train" else "flights",
        )
        status = _status(raw)
        price = (
            _amount(raw)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool)
            else _amount(_value(raw, "price_cny")) if raw is not None else None
        )
        if status == "ok" and price is None:
            status = "empty"
        if raw is None and (
            (requested_mode == "train" and (
                "train", leg.origin, leg.dest, leg.date,
            ) in pending)
            or (requested_mode == "flight" and (
                "flight", leg.origin, leg.dest, leg.date,
            ) in pending)
        ):
            status = "pending"
        if status == "ok":
            leg.mode = requested_mode
            leg.status = "ok"
            leg.price_cny = price
            leg.carrier = str(_value(raw, "carrier", "") or "")
            leg.dep_time = str(_value(raw, "dep_time", _value(raw, "depart", "")) or "")
            leg.arr_time = str(_value(raw, "arr_time", _value(raw, "arrive", "")) or "")
            leg.dep_place = str(_value(raw, "dep_place", _value(raw, "origin", "")) or "")
            leg.arr_place = str(_value(raw, "arr_place", _value(raw, "dest", "")) or "")
            leg.duration_min = _value(raw, "duration_min")
            leg.url = str(_value(raw, "url", _value(raw, "link", "")) or "")
            leg.source = str(_value(raw, "source", "") or "")
            leg.demo = bool(_value(raw, "demo", False))
            leg.cached = bool(_value(raw, "cached", False))
            leg.message = ""
            flight_total += float(price)
        elif status == "pending":
            leg.mode = requested_mode
            leg.status = "pending"
            leg.price_cny = None
            leg.message = "查询中"
            leg.source = ""
            leg.demo = False
            leg.cached = False
            flight_failed = True
        else:
            leg.mode = requested_mode if requested_mode == "train" else "missing"
            leg.status = status
            leg.price_cny = None
            leg.message = _message(raw, status)
            if requested_mode == "train" and status == "empty" and not _value(raw, "message", ""):
                leg.message = "未查到火车"
            leg.source = str(_value(raw, "source", "") or "")
            leg.demo = bool(_value(raw, "demo", False))
            leg.cached = bool(_value(raw, "cached", False))
            missing.append(leg.key)
            flight_failed = True

    for stay in candidate.stays:
        if stay.nights <= 0:
            stay.status = "skipped"
            stay.price_cny_per_night = None
            stay.total_cny = 0
            stay.message = ""
            continue
        raw = _lookup(results, (stay.city, stay.checkin, stay.checkout), "hotels")
        status = _status(raw)
        price = (
            _amount(raw)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool)
            else _amount(_value(raw, "price_cny")) if raw is not None else None
        )
        if status == "ok" and price is None:
            status = "empty"
        if raw is None and (
            "hotel", stay.city, stay.checkin, stay.checkout,
        ) in pending:
            status = "pending"
        stay.source = str(_value(raw, "source", "") or "")
        stay.demo = bool(_value(raw, "demo", False))
        stay.cached = bool(_value(raw, "cached", False))
        if status == "ok":
            stay.status = "ok"
            stay.price_cny_per_night = price
            stay.total_cny = _money(float(price) * stay.nights)
            stay.hotels = copy.deepcopy(list(_value(raw, "hotels", []) or []))
            stay.message = ""
            hotel_total += float(price) * stay.nights
        elif status == "pending":
            stay.status = "pending"
            stay.price_cny_per_night = None
            stay.total_cny = None
            stay.hotels = []
            stay.message = "查询中"
            hotel_failed = True
        else:
            stay.status = status
            stay.price_cny_per_night = None
            stay.total_cny = None
            stay.hotels = []
            stay.message = _message(raw, status)
            hotel_failed = True

    candidate.missing = missing
    candidate.complete = not missing and not flight_failed and not hotel_failed
    candidate.flight_cny = (
        _money(flight_total * candidate.travelers) if candidate.complete else None
    )
    candidate.hotel_cny = (
        _money(hotel_total * candidate.rooms) if candidate.complete else None
    )
    candidate.partial_cny = _money(
        flight_total * candidate.travelers + hotel_total * candidate.rooms,
    )
    candidate.total_cny = candidate.partial_cny if candidate.complete else None


def rank(
    candidates: list[RouteCandidate],
    results: Mapping[Any, Any],
    *,
    pending: set[tuple[str, ...]] | None = None,
) -> list[RouteCandidate]:
    """Price routes and put complete routes first, ordered by total reference price."""
    priced = [copy.deepcopy(candidate) for candidate in candidates if not candidate.dropped]
    for candidate in priced:
        _apply_price_result(candidate, results, pending)
    if pending:
        # While lookups are still in flight keep the placeholder order stable
        # and withhold ranking labels until every query has returned.
        priced.sort(key=lambda item: item.index)
        for candidate in priced:
            candidate.rank = None
        return priced
    priced.sort(key=lambda item: (
        not item.complete,
        float(item.total_cny) if item.complete and item.total_cny is not None else math.inf,
        item.index,
    ))
    for position, candidate in enumerate(priced, start=1):
        candidate.rank = position
    return priced


def reprice_route_artifact(
    data: Mapping[str, Any],
    travelers: int,
    room_type: RoomType,
) -> dict[str, Any]:
    """Recompute per-route reference prices for a new party/room type.

    Pure: returns a deep copy and never mutates the input artifact data.
    Room type is recorded on the request but does not change current prices.
    """
    if not isinstance(data, Mapping):
        raise ValueError("路线卡片数据格式不正确")
    out = copy.deepcopy(dict(data))
    request = out.get("request")
    if not isinstance(request, dict):
        request = {}
        out["request"] = request
    rooms = math.ceil(travelers / 2)
    request["travelers"] = travelers
    request["rooms"] = rooms
    request["room_type"] = room_type

    routes = out.get("routes")
    if not isinstance(routes, list):
        return out

    repriced: list[dict[str, Any]] = []
    original_index: dict[int, int] = {}
    for position, route in enumerate(routes):
        if not isinstance(route, dict):
            continue
        original_index[id(route)] = position
        legs = route.get("legs")
        stays = route.get("stays")
        legs = legs if isinstance(legs, list) else []
        stays = stays if isinstance(stays, list) else []
        if not legs and not stays:
            repriced.append(route)
            continue
        flight_total = 0.0
        hotel_total = 0.0
        complete = True
        for leg in legs:
            if not isinstance(leg, dict):
                complete = False
                continue
            status = str(leg.get("status") or "").lower()
            price = _amount(leg.get("price_cny"))
            if status == "ok" and price is not None:
                flight_total += float(price)
            else:
                complete = False
        for stay in stays:
            if not isinstance(stay, dict):
                complete = False
                continue
            nights = stay.get("nights")
            if not isinstance(nights, (int, float)) or isinstance(nights, bool):
                nights = 0
            if nights <= 0:
                continue
            status = str(stay.get("status") or "").lower()
            price = _amount(stay.get("price_cny_per_night"))
            if status == "ok" and price is not None:
                hotel_total += float(price) * float(nights)
            else:
                complete = False
        partial = _money(flight_total * travelers + hotel_total * rooms)
        route["partial_cny"] = partial
        route["complete"] = complete
        if complete:
            route["flight_cny"] = _money(flight_total * travelers)
            route["hotel_cny"] = _money(hotel_total * rooms)
            route["total_cny"] = partial
        else:
            route["flight_cny"] = None
            route["hotel_cny"] = None
            route["total_cny"] = None
        repriced.append(route)

    def _sort_key(route: dict[str, Any]) -> tuple[Any, Any, Any]:
        complete = bool(route.get("complete"))
        total = route.get("total_cny")
        numeric_total = (
            float(total)
            if complete and isinstance(total, (int, float)) and not isinstance(total, bool)
            else math.inf
        )
        index = route.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            index = original_index.get(id(route), 0)
        return (not complete, numeric_total, index)

    repriced.sort(key=_sort_key)
    for position, route in enumerate(repriced, start=1):
        route["rank"] = position
    out["routes"] = repriced
    return out


def _display_money(value: Any) -> str:
    if value is None:
        return "未提供"
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.2f}".rstrip("0").rstrip(".")


def _clip(line: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(line) <= limit:
        return line
    if limit == 1:
        return "…"
    return line[:limit - 1] + "…"


def route_digest(
    draft: RouteDraft,
    routes: list[RouteCandidate],
    guides: list[Any],
) -> str:
    """Render a compact model-facing summary within the 1800-character budget."""
    footer = "卡片已展示明细，不要逐条复述；攻略只能引用返回的笔记。"
    route_lines: list[str] = []
    for position, route in enumerate(routes, start=1):
        order = "→".join(route.order)
        if route.complete:
            price = f"参考总价 ¥{_display_money(route.total_cny)}"
        else:
            price = f"不完整，已知 ¥{_display_money(route.partial_cny)}"
        parts = []
        for leg in route.legs:
            if leg.status == "ok" and leg.price_cny is not None:
                parts.append(f"{leg.origin}→{leg.dest} ¥{_display_money(leg.price_cny)}")
            else:
                reason = leg.message or "缺失"
                parts.append(f"{leg.origin}→{leg.dest} 缺失（{reason}）")
        missing = "、".join(
            leg.key for leg in route.legs if leg.status != "ok"
        )
        detail = "；".join(parts)
        if missing:
            detail += f"；缺失段：{missing}"
        missing_stays = [
            f"{stay.city}（{stay.message or '未查到酒店'}）"
            for stay in route.stays
            if stay.nights > 0 and stay.status != "ok"
        ]
        if missing_stays:
            detail += "；住宿缺失：" + "、".join(missing_stays)
        route_lines.append(
            f"{route.rank or position}. {order} | {price} | {detail}",
        )

    guide_lines: list[str] = []
    guide_cities: set[str] = set()
    for guide in guides:
        city = str(_value(guide, "city", "") or "")
        guide_cities.add(city)
        status = str(_value(guide, "status", "empty") or "empty")
        notes = list(_value(guide, "notes", []) or [])
        if status == "ok" and notes:
            hints = []
            for note in notes[:3]:
                title = str(_value(note, "title", "") or "").strip()
                author = str(_value(note, "author", "") or "").strip()
                hints.append(f"《{title}》{f'（{author}）' if author else ''}")
            guide_lines.append(f"{city}攻略线索：" + "、".join(hints))
        elif status == "empty":
            guide_lines.append(f"{city}：暂无采集攻略")
        else:
            reason = {
                "timeout": "查询超时",
                "error": "查询失败",
                "unavailable": "来源不可用",
            }.get(status, "查询失败")
            guide_lines.append(f"{city}攻略：{reason}")

    for city in draft.destinations or []:
        if city not in guide_cities:
            guide_lines.append(f"{city}：暂无采集攻略")
    if not guide_lines:
        guide_lines = ["暂无采集攻略"]
    lines = [*route_lines, *guide_lines]
    available = 1800 - len(footer) - len(lines)
    if available < len(lines):
        available = len(lines)
    budget_each = max(1, available // max(1, len(lines)))
    rendered = [_clip(line, budget_each) for line in lines]
    body = "\n".join(rendered)
    if len(body) > 1800 - len(footer) - 1:
        body = body[:max(0, 1800 - len(footer) - 1)]
    return f"{body}\n{footer}"
