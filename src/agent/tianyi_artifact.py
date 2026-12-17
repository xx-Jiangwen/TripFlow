"""Backend projection of Tianyi flight/hotel artifacts.

The frontend card renders Tianyi's nested provider payload by normalizing it
into compact rows.  The backend needs the same projection for three jobs:

* turn-wide content deduplication (the provider adds filters/pages that do not
  change the returned rows);
* a compact model-facing summary instead of a truncated raw JSON blob;
* locking a chosen card row without depending on the frontend renderer.

Keep the row order and field extraction in sync with
``frontend/src/utils/tianyiArtifact.ts``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _array(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _string(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _number(value: Any) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            parsed = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(parsed):
        return None
    return int(parsed) if parsed.is_integer() else parsed


def _clock(value: Any) -> str:
    match = re.search(r"(?:T|\s)(\d{2}:\d{2})", _string(value))
    return match.group(1) if match else ""


def _date(value: Any) -> str:
    return _string(value)[:10]


def _safe_link(value: Any) -> str | None:
    href = _string(value)
    return href if re.match(r"^https?://", href, flags=re.IGNORECASE) else None


def _artifact_parts(artifact: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(artifact, dict):
        data = artifact.get("data")
        provenance = artifact.get("provenance")
    else:
        data = getattr(artifact, "data", None)
        provenance = getattr(artifact, "provenance", None)
    if isinstance(data, (str, bytes, bytearray)):
        try:
            data = json.loads(data)
        except (TypeError, ValueError):
            data = {}
    if isinstance(provenance, (str, bytes, bytearray)):
        try:
            provenance = json.loads(provenance)
        except (TypeError, ValueError):
            provenance = {}
    return _object(data), _object(provenance)


def tianyi_flight_rows(artifact: Any) -> list[dict[str, Any]]:
    """Normalize a Tianyi flight payload in the same order the card displays."""
    data, provenance = _artifact_parts(artifact)
    if provenance.get("plugin") != "tianyi-travel":
        return []
    payload = _object(_object(data).get("data"))
    trip_list = _array(payload.get("tripList"))
    carriers: dict[str, str] = {}
    for raw in _array(payload.get("carrierInfos")):
        carrier = _object(raw)
        code = _string(carrier.get("carrierCode"))
        name = _string(carrier.get("carrierShortName")) or _string(
            carrier.get("carrierFullName"),
        )
        if code and name:
            carriers[code] = name

    rows: list[dict[str, Any]] = []
    for raw_trip in trip_list:
        for raw_itinerary in _array(_object(raw_trip).get("flightItineraryList")):
            itinerary = _object(raw_itinerary)
            segments = [_object(item) for item in _array(itinerary.get("flightSegments"))]
            first_segment = segments[0] if segments else {}
            last_segment = segments[-1] if segments else first_segment
            first_legs = [_object(item) for item in _array(first_segment.get("flightList"))]
            last_legs = [_object(item) for item in _array(last_segment.get("flightList"))]
            first_flight = first_legs[0] if first_legs else {}
            last_flight = last_legs[-1] if last_legs else first_flight
            if not first_flight:
                continue

            carrier_code = _string(first_flight.get("carrierCode"))
            flight_no = f"{carrier_code}{_string(first_flight.get('flightNo'))}"
            carrier_name = carriers.get(carrier_code) or carrier_code
            duration_values = [
                value for segment in segments
                if (value := _number(segment.get("duration"))) is not None
            ]
            duration = sum(duration_values) or _number(first_segment.get("duration"))
            prices = [_object(item) for item in _array(itinerary.get("priceList"))]
            economy = next(
                (price for price in prices if "经济" in _string(price.get("cabinName"))),
                None,
            )
            business = next(
                (price for price in prices if "公务" in _string(price.get("cabinName"))),
                None,
            )
            sale_price = None
            if economy is not None:
                sale_price = _number(economy.get("totalSalePrice"))
                if sale_price is None:
                    sale_price = _number(economy.get("totalTicketPrice"))
            if sale_price is None:
                sale_price = _number(itinerary.get("minPrice"))
            business_price = None
            if business is not None:
                business_price = _number(business.get("totalSalePrice"))
                if business_price is None:
                    business_price = _number(business.get("totalTicketPrice"))
            link = (
                _safe_link(itinerary.get("detailUrl"))
                or _safe_link(first_segment.get("detailUrl"))
                or _safe_link(first_flight.get("detailUrl"))
            )

            row: dict[str, Any] = {
                "airline": " ".join(part for part in (carrier_name, flight_no) if part),
                "depart": _clock(first_flight.get("takeoffTime")),
                "arrive": _clock(last_flight.get("arriveTime")),
                "origin": (
                    f"{_string(first_flight.get('depAirportName'))}"
                    f"{_string(first_flight.get('depTerminal'))}"
                ),
                "dest": (
                    f"{_string(last_flight.get('arrAirportName'))}"
                    f"{_string(last_flight.get('arrTerminal'))}"
                ),
                "date": (
                    _date(first_flight.get("takeoffTime"))
                    or _string(payload.get("ai_flightDate"))
                ),
            }
            if duration is not None:
                row["duration_min"] = duration
            if sale_price is not None:
                row["price_cny"] = sale_price
            if business_price is not None:
                row["business_price_cny"] = business_price
            if link:
                row["link"] = link
            rows.append(row)
    return rows


def tianyi_hotel_rows(artifact: Any) -> list[dict[str, Any]]:
    """Normalize a Tianyi hotel payload in the same order the card displays."""
    data, provenance = _artifact_parts(artifact)
    if provenance.get("plugin") != "tianyi-travel":
        return []
    payload = _object(data.get("data"))
    rows: list[dict[str, Any]] = []
    for raw in _array(payload.get("hotelList")):
        hotel = _object(raw)
        name = _string(hotel.get("hotelName")) or _string(hotel.get("shortHotelName"))
        if not name:
            continue
        pictures = _array(hotel.get("pictureUrls"))
        image = _safe_link(hotel.get("coverImage")) or _safe_link(
            pictures[0] if pictures else None,
        )
        tags = [
            tag for raw_tag in _array(hotel.get("tagList"))
            if (tag := _string(raw_tag))
        ][:4]
        row: dict[str, Any] = {
            "name": name,
            "area": (
                _string(hotel.get("busiZoneName"))
                or _string(hotel.get("zoneName"))
                or _string(hotel.get("address"))
            ),
            "summary": _string(hotel.get("summary")) or _string(hotel.get("recReason")),
            "tags": tags,
        }
        for source, target in (
            ("score", "rating"),
            ("memberLowestRoomPrice", "price_cny_per_night"),
            ("lowestRoomPrice", "price_cny_per_night"),
            ("originPrice", "price_cny_per_night"),
        ):
            if target in row and row[target] is not None:
                continue
            value = _number(hotel.get(source))
            if value is not None:
                row[target] = value
        star = _number(hotel.get("star"))
        if star is not None:
            row["star"] = star
        if image:
            row["image"] = image
        link = _safe_link(hotel.get("detailUrl"))
        if link:
            row["link"] = link
        rows.append(row)
    return rows


def _hash_json(value: Any) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _flight_number(airline: str) -> str:
    parts = airline.split()
    return parts[-1] if len(parts) > 1 else airline


def tianyi_content_key(artifact: Any) -> str | None:
    """Return a stable content key for Tianyi flight/hotel results.

    Provider filters, page numbers and wrapper labels are intentionally
    excluded: only the normalized rows' identifying content participates.
    """
    flights = tianyi_flight_rows(artifact)
    if flights:
        key_rows = [
            [
                _flight_number(_string(row.get("airline"))),
                row.get("depart"),
                row.get("arrive"),
                row.get("price_cny"),
            ]
            for row in flights
        ]
        return _hash_json(["flight", key_rows])
    hotels = tianyi_hotel_rows(artifact)
    if hotels:
        key_rows = [
            [row.get("name"), row.get("price_cny_per_night")]
            for row in hotels
        ]
        return _hash_json(["hotel", key_rows])
    return None


def _display_number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _format_duration(minutes: Any) -> str:
    if not isinstance(minutes, (int, float)) or minutes <= 0:
        return ""
    total = int(minutes)
    hours, mins = divmod(total, 60)
    if hours and mins:
        return f"{hours}小时{mins}分"
    if hours:
        return f"{hours}小时"
    return f"{mins}分钟"


def compact_tianyi_content(artifact: Any) -> str | None:
    """Build a compact, complete model-facing summary for Tianyi results."""
    flights = tianyi_flight_rows(artifact)
    if flights:
        lines = [
            f"[OK] 天翼出行航班结果（共 {len(flights)} 条；原始数据已保存在结果卡片中，"
            "请只依据以下完整列表回答，不要从原始 JSON 推断条数）：",
        ]
        for row in flights:
            airline = _string(row.get("airline")) or "未提供航班号"
            flight_no = _flight_number(airline)
            carrier = airline[: -len(flight_no)].strip() if flight_no and airline.endswith(flight_no) else ""
            carrier_part = f"{flight_no} {carrier}".strip() if carrier else airline
            date_part = f"{row.get('date')} " if row.get("date") else ""
            route = (
                f"{_string(row.get('origin'))} {row.get('depart') or '--:--'} → "
                f"{_string(row.get('dest'))} {row.get('arrive') or '--:--'}"
            ).strip()
            duration = _format_duration(row.get("duration_min"))
            prices = [
                (
                    f"经济舱 ¥{_display_number(row['price_cny'])}"
                    if row.get("price_cny") is not None else "经济舱 价格未提供"
                ),
            ]
            if row.get("business_price_cny") is not None:
                prices.append(
                    f"公务舱 ¥{_display_number(row['business_price_cny'])}",
                )
            parts = [f"航班 {carrier_part}", f"{date_part}{route}".strip()]
            if duration:
                parts.append(f"时长 {duration}")
            parts.append(" | ".join(prices))
            lines.append("- " + " | ".join(parts))
        if not any(row.get("business_price_cny") is not None for row in flights):
            lines.append("[舱位提示：本次结果未提供公务舱价格。]")
        if not any(row.get("link") for row in flights):
            lines.append(
                "[链接提示：本次结果未提供 http(s) detailUrl，"
                "不要声称可以点击卡片查看详情或预订。]",
            )
        return "\n".join(lines)

    hotels = tianyi_hotel_rows(artifact)
    if hotels:
        lines = [
            f"[OK] 天翼出行酒店结果（共 {len(hotels)} 条；原始数据已保存在结果卡片中，"
            "请只依据以下完整列表回答，不要从原始 JSON 推断条数）：",
        ]
        for row in hotels:
            parts = [f"酒店 {row.get('name') or '未命名酒店'}"]
            if row.get("area"):
                parts.append(str(row["area"]))
            if row.get("rating") is not None:
                parts.append(f"评分 {_display_number(row['rating'])}")
            if row.get("star") is not None:
                parts.append(f"{_display_number(row['star'])}星")
            price = (
                f"¥{_display_number(row['price_cny_per_night'])}/晚"
                if row.get("price_cny_per_night") is not None else "价格未提供"
            )
            parts.append(price)
            lines.append("- " + " | ".join(parts))
        if not any(row.get("link") for row in hotels):
            lines.append(
                "[链接提示：本次结果未提供 http(s) detailUrl，"
                "不要声称可以点击卡片查看详情或预订。]",
            )
        return "\n".join(lines)
    return None
