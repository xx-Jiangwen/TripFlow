"""城市名 → bbox 地理编码，带公开端点故障转移。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
PHOTON_URL = "https://photon.komoot.io/api/"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# Public endpoints live in one place so lookup and failover use the same list.
GEOCODING_ENDPOINTS = (("nominatim", NOMINATIM_URL), ("photon", PHOTON_URL))
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)

GEOCODE_TIMEOUT = 4.0
USER_AGENT = "TripFlow-dev/0.1 (tripflow research)"

# 常用海外城市 fallback 坐标，元组顺序 (south, north, west, east)，与 Nominatim
# `boundingbox` 字段一致（bbox_from_name 返回同序）。所有地理编码端点失败时兜底。
FALLBACK_BBOX: dict[str, tuple[float, float, float, float]] = {
    "东京": (35.61, 35.73, 139.68, 139.82),
    "大阪": (34.60, 34.72, 135.44, 135.55),
    "京都": (34.98, 35.05, 135.72, 135.79),
}

_PARSERS: dict[str, Callable[[Any], tuple[float, float, float, float] | None]] = {
    "nominatim": lambda data: _parse_nominatim(data),
    "photon": lambda data: _parse_photon(data),
}


def _parse_nominatim(data: Any) -> tuple[float, float, float, float] | None:
    if not data:
        return None
    bb = data[0]["boundingbox"]
    return float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])


def _parse_photon(data: Any) -> tuple[float, float, float, float] | None:
    features = data.get("features") if isinstance(data, dict) else None
    if not features:
        return None
    props = features[0].get("properties") or {}
    extent = props.get("extent")
    if not isinstance(extent, list) or len(extent) != 4:
        return None
    west, north, east, south = (float(value) for value in extent)
    return south, north, west, east


def _retryable_status(status: int) -> bool:
    return status == 429 or 500 <= status < 600


async def bbox_from_name(
    city: str, client: httpx.AsyncClient
) -> tuple[float, float, float, float] | None:
    """城市名 → bbox，按公开端点顺序故障转移，最终使用本地兜底表。"""
    for name, url in GEOCODING_ENDPOINTS:
        parser = _PARSERS[name]
        params = (
            {"q": city, "format": "json", "limit": 1}
            if name == "nominatim"
            else {"q": city, "limit": 1}
        )
        for attempt in range(2):
            try:
                resp = await client.get(
                    url, params=params, timeout=GEOCODE_TIMEOUT,
                    headers={"User-Agent": USER_AGENT},
                )
                if _retryable_status(resp.status_code) and attempt == 0:
                    continue
                resp.raise_for_status()
                parsed = parser(resp.json())
                if parsed is not None:
                    return parsed
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
                # Try the next public endpoint. A healthy empty answer also
                # falls through, because another provider may know the city.
                pass
            break
    return FALLBACK_BBOX.get(city)
