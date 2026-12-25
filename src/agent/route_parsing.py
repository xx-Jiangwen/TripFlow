"""Deterministic route and date parsing shared by resolver and route planning."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from src.destinations import SUPPORTED_CITIES, province_prefix_conflict


_CITIES = tuple(sorted(SUPPORTED_CITIES, key=len, reverse=True))

_CITY_RE = "|".join(re.escape(city) for city in _CITIES)

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


@dataclass(frozen=True)
class RouteParse:
    origin: str | None
    destinations: tuple[str, ...]
    mentioned: tuple[str, ...]
    destination_marker: str | None = None
    explicit_replacement: bool = False
    invalid_mentions: tuple[str, ...] = ()

    @property
    def destination(self) -> str | None:
        return self.destinations[-1] if self.destinations else None

def _number(text: str) -> int | None:
    text = text.strip()
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if text.startswith("十"):
        tail = _CN_DIGITS.get(text[1:], 0)
        return 10 + tail
    if len(text) == 2 and text[0] in _CN_DIGITS and text[1] == "十":
        return _CN_DIGITS[text[0]] * 10
    if len(text) == 3 and text[1] == "十":
        return _CN_DIGITS.get(text[0], 0) * 10 + _CN_DIGITS.get(text[2], 0)
    return None

def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)

def parse_date_value(text: str, reference: date) -> date | None:
    """Parse the small, deterministic date vocabulary used by slot answers."""
    raw = (text or "").strip()
    iso = re.search(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", raw)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None

    cn_explicit = re.search(
        r"(?<!\d)(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?(?!\d)",
        raw,
    )
    if cn_explicit:
        try:
            return date(
                int(cn_explicit.group(1)),
                int(cn_explicit.group(2)),
                int(cn_explicit.group(3)),
            )
        except ValueError:
            return None

    relative = re.search(r"(下下|下|这|本)?周([一二三四五六日天])", raw)
    if relative:
        prefix, weekday_text = relative.groups()
        monday = reference - timedelta(days=reference.weekday())
        if prefix in ("下", "下下"):
            weeks = 1 if prefix == "下" else 2
            target = monday + timedelta(weeks=weeks, days=_WEEKDAYS[weekday_text])
        else:
            target = monday + timedelta(days=_WEEKDAYS[weekday_text])
            if target < reference:
                target += timedelta(weeks=1)
        return target

    if "大后天" in raw:
        return reference + timedelta(days=3)
    if "后天" in raw:
        return reference + timedelta(days=2)
    if "明天" in raw:
        return reference + timedelta(days=1)
    if "今天" in raw:
        return reference

    # Narrow start-date range: only 「X号或Y号」/「X号到Y号」 takes the later
    # date. Two unrelated dates (「20号去，21号回」) keep the legacy first-date
    # behaviour below.
    date_range = re.search(
        r"(?:(?P<m1>\d{1,2})\s*月)?\s*(?P<d1>\d{1,2})\s*(?:日|号)\s*"
        r"(?P<sep>或|到)\s*(?:(?P<m2>\d{1,2})\s*月)?\s*"
        r"(?P<d2>\d{1,2})\s*(?:日|号)",
        raw,
    )
    if date_range:
        candidates: list[date] = []
        for month_text, day_text in (
            (date_range.group("m1"), date_range.group("d1")),
            (date_range.group("m2"), date_range.group("d2")),
        ):
            day = int(day_text)
            if month_text:
                month = int(month_text)
                try:
                    candidate = date(reference.year, month, day)
                except ValueError:
                    continue
                if candidate < reference:
                    try:
                        candidate = date(reference.year + 1, month, day)
                    except ValueError:
                        continue
            else:
                try:
                    candidate = date(reference.year, reference.month, day)
                except ValueError:
                    continue
                if candidate < reference:
                    year, month = _next_month(reference.year, reference.month)
                    try:
                        candidate = date(year, month, day)
                    except ValueError:
                        continue
            candidates.append(candidate)
        if candidates:
            first, second = candidates[0], candidates[-1]
            if date_range.group("sep") == "或":
                return max(first, second)
            # 「到」 can introduce a trip span (1月20号到1月25号).  Only an
            # adjacent pair is an alternative date; longer spans fall through
            # to the legacy first-date behaviour below.
            if abs((second - first).days) <= 1:
                return max(first, second)

    month_day = re.search(r"(?<!\d)(\d{1,2})\s*(?:月|[./-])\s*(\d{1,2})\s*(?:日|号)?", raw)
    if month_day:
        month, day = int(month_day.group(1)), int(month_day.group(2))
        try:
            candidate = date(reference.year, month, day)
        except ValueError:
            return None
        if candidate < reference:
            try:
                candidate = date(reference.year + 1, month, day)
            except ValueError:
                return None
        return candidate

    day_only = re.search(
        r"(?<!\d)(\d{1,2})\s*(?:日|号)"
        r"(?!\s*(?:线|楼|房|口|站|层|站台|航站楼))",
        raw,
    )
    if day_only:
        day = int(day_only.group(1))
        try:
            candidate = date(reference.year, reference.month, day)
        except ValueError:
            return None
        if candidate < reference:
            year, month = _next_month(reference.year, reference.month)
            try:
                candidate = date(year, month, day)
            except ValueError:
                return None
        return candidate
    return None


_DATE_RANGE_ATOM = re.compile(
    r"(?<!\d)(?:"
    r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"|20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号]?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?"
    r"|\d{1,2}\s*[日号]"
    r")(?!\d)",
)


def parse_date_range_value(text: str, reference: date) -> tuple[date, date] | None:
    """Parse two explicit dates (including calendar output) in textual order."""
    raw = (text or "").strip()
    parsed: list[date] = []
    for match in _DATE_RANGE_ATOM.finditer(raw):
        candidate = parse_date_value(match.group(0), reference)
        if candidate is not None:
            parsed.append(candidate)
    if len(parsed) >= 2:
        return parsed[0], parsed[1]
    for separator in ("至", "到", "~", "～", "—"):
        if separator not in raw:
            continue
        left, right = (part.strip() for part in raw.split(separator, 1))
        if not left or not right:
            continue
        start = parse_date_value(left, reference)
        end = parse_date_value(right, reference)
        if start is not None and end is not None:
            return start, end
    return None

def _city_province_conflict(raw: str, city_start: int, city: str) -> str | None:
    """Return the conflicting province-prefixed city token, if any."""
    prov = province_prefix_conflict(raw, city_start, city)
    if prov is None:
        return None
    start = max(0, city_start - len(prov))
    end = city_start + len(city)
    if end < len(raw) and raw[end] == "市":
        end += 1
    return raw[start:end]

def parse_route(text: str) -> RouteParse:
    """Separate departure cities from marked destinations.

    A bare city is only a mention.  This is deliberate: 「从杭州出发」 and
    「我在杭州」 must never become a destination change on a Chengdu trip.
    """
    raw = (text or "").strip()
    if not raw:
        return RouteParse(origin=None, destinations=(), mentioned=())

    raw_mentions = sorted(
        ((match.start(), match.group(0)) for match in re.finditer(_CITY_RE, raw)),
        key=lambda item: item[0],
    )
    invalid_mentions: list[str] = []
    mentioned: list[tuple[int, str]] = []
    for start, city in raw_mentions:
        conflict = _city_province_conflict(raw, start, city)
        if conflict is not None:
            if conflict not in invalid_mentions:
                invalid_mentions.append(conflict)
            continue
        mentioned.append((start, city))
    mentioned_cities = tuple(dict.fromkeys(city for _, city in mentioned))
    origins: list[tuple[int, str]] = []
    destinations: list[tuple[int, str, str]] = []

    # X飞Y / X到Y / X去Y / 从X到Y.  The left city is an origin and the
    # right city is a destination unless a later marker says otherwise.
    for match in re.finditer(
        rf"(?P<origin>{_CITY_RE})\s*(?P<verb>飞往|飞|到|去|前往)\s*(?P<dest>{_CITY_RE})",
        raw,
    ):
        origin_city = match.group("origin")
        if _city_province_conflict(raw, match.start("origin"), origin_city) is None:
            origins.append((match.start("origin"), origin_city))
        dest_city = match.group("dest")
        if _city_province_conflict(raw, match.start("dest"), dest_city) is None:
            destinations.append((match.start("dest"), dest_city, match.group("verb")))

    for pattern in (
        rf"从\s*(?P<city>{_CITY_RE})",
        rf"(?P<city>{_CITY_RE})\s*(?:出发|走)",
        rf"由\s*(?P<city>{_CITY_RE})",
    ):
        for match in re.finditer(pattern, raw):
            city = match.group("city")
            if _city_province_conflict(raw, match.start("city"), city) is not None:
                continue
            origins.append((match.start("city"), city))

    destination_pattern = re.compile(
        rf"(?P<marker>飞往|前往|换成|改去|改成|(?<!不)去|到|往|飞)\s*"
        rf"(?P<city>{_CITY_RE})"
    )
    for match in destination_pattern.finditer(raw):
        city = match.group("city")
        if _city_province_conflict(raw, match.start("city"), city) is not None:
            continue
        destinations.append((
            match.start("city"), city, match.group("marker"),
        ))
    for match in re.finditer(
        rf"(?P<city>{_CITY_RE})\s*(?:玩玩?|旅行|游)", raw,
    ):
        city = match.group("city")
        if _city_province_conflict(raw, match.start("city"), city) is not None:
            continue
        destinations.append((match.start("city"), city, "activity"))

    origins_sorted = sorted(origins)
    destinations_sorted = sorted(destinations)
    origin = origins_sorted[-1][1] if origins_sorted else None
    destination_cities = tuple(dict.fromkeys(city for _, city, _ in destinations_sorted))

    # A city supported only by an origin marker is never a destination.
    if origin and destination_cities == (origin,) and not any(
        marker != "activity" for _, _, marker in destinations_sorted
    ):
        destination_cities = ()

    destination_marker = destinations_sorted[-1][2] if destinations_sorted else None
    explicit_replacement = bool(
        re.search(r"换成|改去|改成", raw)
        or re.search(rf"不去\s*(?:{_CITY_RE})\s*了", raw)
    )
    return RouteParse(
        origin=origin,
        destinations=destination_cities,
        mentioned=mentioned_cities,
        destination_marker=destination_marker,
        explicit_replacement=explicit_replacement,
        invalid_mentions=tuple(invalid_mentions),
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
