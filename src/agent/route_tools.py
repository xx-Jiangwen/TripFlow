"""Capability selection and row normalization for route-price queries."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from src.plugin_host.outcome import ToolStatus

from .tianyi_artifact import tianyi_flight_rows, tianyi_hotel_rows

TIANYI_FLIGHT = "tianyi_travel__check_flight"
TIANYI_HOTEL = "tianyi_travel__check_hotel"
TIANYI_TRAIN = "tianyi_travel__check_train"
MOCK_FLIGHT = "flight_hotel_mock__search_flights"
MOCK_HOTEL = "flight_hotel_mock__search_hotels"

# Keep the manifest-name aliases accepted as well: model-facing names are
# sanitized at runtime, while the product plan uses the readable package names.
FLIGHT_TOOLS = (
    TIANYI_FLIGHT,
    "tianyi-travel__check_flight",
    MOCK_FLIGHT,
    "flight-hotel-mock__search_flights",
)
HOTEL_TOOLS = (
    TIANYI_HOTEL,
    "tianyi-travel__check_hotel",
    MOCK_HOTEL,
    "flight-hotel-mock__search_hotels",
)
TRAIN_TOOLS = (TIANYI_TRAIN, "tianyi-travel__check_train")


def tool_plugin(tool_name: str) -> str:
    prefix = tool_name.split("__", 1)[0].replace("_", "-")
    return {
        "tianyi-travel": "tianyi-travel",
        "flight-hotel-mock": "flight-hotel-mock",
        "guide-search": "guide-search",
    }.get(prefix, prefix)


@dataclass(frozen=True)
class Capabilities:
    flight: str
    hotel: str | None = None
    train: str | None = None

    @property
    def is_demo(self) -> bool:
        return any(
            tool_plugin(name) == "flight-hotel-mock"
            for name in (self.flight, self.hotel, self.train)
            if name
        )

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(
            tool_plugin(name)
            for name in (self.flight, self.hotel, self.train)
            if name
        ))


def _entry_name(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, Mapping):
        return str(entry.get("name") or "")
    return str(getattr(entry, "name", "") or "")


def resolve_capabilities(entries: list[Any]) -> Capabilities | None:
    """Choose the best available tools; without flights the delegate is unusable."""
    names = {_entry_name(entry) for entry in entries}
    flight = next((name for name in FLIGHT_TOOLS if name in names), None)
    if flight is None:
        return None
    hotel = next((name for name in HOTEL_TOOLS if name in names), None)
    train = next((name for name in TRAIN_TOOLS if name in names), None)
    return Capabilities(flight=flight, hotel=hotel, train=train)


def resolve_hotel_tool(entries: list[Any]) -> str | None:
    """Choose the hotel tool without requiring a flight tool (hotel stage)."""
    names = {_entry_name(entry) for entry in entries}
    return next((name for name in HOTEL_TOOLS if name in names), None)


def _get(value: Any, key: str, default: Any = "") -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def flight_args(tool_name: str, leg: Any) -> dict[str, Any]:
    origin = str(_get(leg, "origin", ""))
    dest = str(_get(leg, "dest", ""))
    travel_date = str(_get(leg, "date", ""))
    if tool_plugin(tool_name) == "flight-hotel-mock":
        return {"dest": dest, "origin": origin, "date": travel_date}
    if tool_name in {TIANYI_FLIGHT, "tianyi-travel__check_flight"}:
        return {
            "ori_cityname": origin,
            "des_cityname": dest,
            "date": travel_date,
            "orderField": "amount",
        }
    raise ValueError(f"不支持的机票工具：{tool_name}")


def hotel_args(tool_name: str, stay: Any) -> dict[str, Any]:
    city = str(_get(stay, "city", ""))
    checkin = str(_get(stay, "checkin", ""))
    checkout = str(_get(stay, "checkout", ""))
    keyword = str(_get(stay, "keyword", "") or "").strip()
    if tool_plugin(tool_name) == "flight-hotel-mock":
        args = {"city": city, "checkin": checkin, "checkout": checkout}
        if keyword:
            args["keyword"] = keyword
        return args
    if tool_name in {TIANYI_HOTEL, "tianyi-travel__check_hotel"}:
        args = {"cityname": city, "datein": checkin, "dateout": checkout}
        if keyword:
            args["keyword"] = keyword
        return args
    raise ValueError(f"不支持的酒店工具：{tool_name}")


def train_args(tool_name: str, leg: Any) -> dict[str, Any]:
    if tool_name not in {TIANYI_TRAIN, "tianyi-travel__check_train"}:
        raise ValueError(f"不支持的火车工具：{tool_name}")
    return {
        "ori_cityname": str(_get(leg, "origin", "")),
        "des_cityname": str(_get(leg, "dest", "")),
        "date": str(_get(leg, "date", "")),
        "orderField": "amount",
    }


# Readable aliases for callers that prefer verb-first names.
build_flight_args = flight_args
build_hotel_args = hotel_args
build_train_args = train_args


def _artifact(outcome: Any) -> Any:
    return getattr(outcome, "artifact", outcome)


def _artifact_data(value: Any) -> dict[str, Any]:
    artifact = _artifact(value)
    data = artifact.get("data") if isinstance(artifact, Mapping) else getattr(artifact, "data", None)
    return data if isinstance(data, Mapping) else {}


def flight_rows(outcome: Any, tool_name: str) -> list[dict[str, Any]]:
    """Normalize flight rows from either the real Tianyi or demo artifact shape."""
    artifact = _artifact(outcome)
    if artifact is None:
        return []
    if tool_plugin(tool_name) == "flight-hotel-mock":
        rows = _artifact_data(outcome).get("flights")
        return [dict(row) for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []
    return tianyi_flight_rows(artifact)


def hotel_rows(outcome: Any, tool_name: str) -> list[dict[str, Any]]:
    """Normalize hotel rows from either the real Tianyi or demo artifact shape."""
    artifact = _artifact(outcome)
    if artifact is None:
        return []
    if tool_plugin(tool_name) == "flight-hotel-mock":
        rows = _artifact_data(outcome).get("hotels")
        return [dict(row) for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []
    return tianyi_hotel_rows(artifact)


normalize_flight_rows = flight_rows
normalize_hotel_rows = hotel_rows

def _positive_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
        if not match:
            return None
        number = float(match.group(0))
    else:
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return int(number) if number.is_integer() else number


def _clock(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})", value)
    return f"{int(match.group(1)):02d}:{match.group(2)}" if match else ""


def _first_text(node: Any, keys: tuple[str, ...], *, depth: int = 2) -> str:
    if isinstance(node, Mapping):
        for key in keys:
            value = node.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                text = str(value).strip()
                if text:
                    return text
        if depth > 0:
            for value in node.values():
                found = _first_text(value, keys, depth=depth - 1)
                if found:
                    return found
    elif isinstance(node, list) and depth > 0:
        for value in node:
            found = _first_text(value, keys, depth=depth - 1)
            if found:
                return found
    return ""


def _duration_number(value: Any) -> int | float | None:
    if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)?", value.strip()):
        return _positive_number(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _positive_number(value)
    return None


def _first_duration_number(
    node: Any, keys: tuple[str, ...], *, depth: int = 2,
) -> int | float | None:
    if isinstance(node, Mapping):
        for key in keys:
            value = _duration_number(node.get(key))
            if value is not None:
                return value
        if depth > 0:
            for value in node.values():
                found = _first_duration_number(value, keys, depth=depth - 1)
                if found is not None:
                    return found
    elif isinstance(node, list) and depth > 0:
        for value in node:
            found = _first_duration_number(value, keys, depth=depth - 1)
            if found is not None:
                return found
    return None


def _all_prices(node: Any, *, depth: int = 3) -> list[int | float]:
    keys = (
        "minPrice", "lowestPrice", "price", "salePrice", "ticketPrice",
        "totalSalePrice", "totalTicketPrice", "minTicketPrice", "priceValue",
    )
    found: list[int | float] = []
    if isinstance(node, Mapping):
        for key in keys:
            price = _positive_number(node.get(key))
            if price is not None:
                found.append(price)
        if depth > 0:
            for value in node.values():
                if isinstance(value, (Mapping, list)):
                    found.extend(_all_prices(value, depth=depth - 1))
    elif isinstance(node, list) and depth > 0:
        for value in node:
            found.extend(_all_prices(value, depth=depth - 1))
    return found


_TRAIN_LIST_KEYS = (
    "trainList", "trains", "trainInfos", "trainInfoList", "trainListInfo",
    "resultList", "dataList", "list", "data",
)


def _train_items(node: Any, *, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 6:
        return []
    if isinstance(node, list):
        dicts = [dict(item) for item in node if isinstance(item, Mapping)]
        if dicts and any(
            _first_text(item, ("trainCode", "trainNo", "trainNumber", "trainName"))
            or _all_prices(item)
            for item in dicts
        ):
            return dicts
        for item in node:
            found = _train_items(item, depth=depth + 1)
            if found:
                return found
        return []
    if not isinstance(node, Mapping):
        return []
    for key in _TRAIN_LIST_KEYS:
        if key in node:
            candidate = node[key]
            if isinstance(candidate, list):
                found = _train_items(candidate, depth=depth + 1)
                if found:
                    return found
            elif isinstance(candidate, Mapping):
                found = _train_items(candidate, depth=depth + 1)
                if found:
                    return found
    for key, value in node.items():
        if key in _TRAIN_LIST_KEYS:
            continue
        found = _train_items(value, depth=depth + 1)
        if found:
            return found
    return []


def tianyi_train_rows(artifact: Any) -> list[dict[str, Any]]:
    """Best-effort, tolerant normalization of Tianyi's train response.

    The live response field names are not yet backed by a captured fixture.
    Only rows with a positive price survive, so an unknown payload can never
    be presented as a zero-cost train option.
    """
    source = _artifact(artifact)
    if source is None:
        return []
    provenance = source.get("provenance") if isinstance(source, Mapping) else getattr(source, "provenance", {})
    if isinstance(provenance, Mapping) and provenance.get("plugin") not in (None, "tianyi-travel"):
        return []
    data = _artifact_data(artifact)
    rows: list[dict[str, Any]] = []
    for item in _train_items(data):
        prices = _all_prices(item)
        if not prices:
            continue
        carrier = _first_text(item, (
            "trainCode", "trainNo", "trainNumber", "trainName",
            "train_code", "train_no",
        ))
        dep_place = _first_text(item, (
            "depStationName", "depStation", "startStation", "fromStation",
            "departStation", "departStationName", "dep_station",
        ))
        arr_place = _first_text(item, (
            "arrStationName", "arrStation", "arriveStation", "endStation",
            "toStation", "arrivalStation", "arr_station",
        ))
        dep_time = _clock(_first_text(item, (
            "depTime", "departTime", "startTime", "departureTime", "dep_time",
        )))
        arr_time = _clock(_first_text(item, (
            "arrTime", "arriveTime", "arrivalTime", "endTime", "arr_time",
        )))
        duration = _first_duration_number(item, (
            "duration", "durationMin", "duration_min", "travelTime",
        ))
        row: dict[str, Any] = {
            "carrier": carrier,
            "dep_place": dep_place,
            "arr_place": arr_place,
            "dep_time": dep_time,
            "arr_time": arr_time,
            "price_cny": min(prices),
        }
        if duration is not None:
            row["duration_min"] = duration
        link = _first_text(item, ("detailUrl", "url", "link"), depth=1)
        if re.match(r"^https?://", link, flags=re.IGNORECASE):
            row["url"] = link
        train_date = _first_text(item, ("trainDate", "date", "departDate"), depth=1)
        if train_date:
            row["date"] = train_date[:10]
        rows.append(row)
    return rows


train_rows = tianyi_train_rows


def classify(outcome: Any, rows: list[Any]) -> str:
    """Separate empty responses from every failure class exactly once."""
    status = getattr(outcome, "status", None)
    status_value = str(getattr(status, "value", status) or "").upper()
    has_rows = bool(rows)
    if status_value == str(ToolStatus.OK):
        return "ok" if has_rows else "empty"
    if status_value == str(ToolStatus.EMPTY):
        return "empty"
    if status_value == str(ToolStatus.TIMEOUT):
        return "timeout"
    if status_value == str(ToolStatus.NEEDS_AUTH):
        return "auth"
    if status_value in {
        str(ToolStatus.ERROR),
        str(ToolStatus.DENIED),
        str(ToolStatus.SKIPPED),
    }:
        return "error"
    return "error"
