"""城市名 → bbox 地理编码。Nominatim 为主，fallback 表兜底。"""

import httpx

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
GEOCODE_TIMEOUT = 5.0
USER_AGENT = "TripFlow-dev/0.1 (tripflow research)"

# 常用海外城市 fallback 坐标，元组顺序 (south, north, west, east)，与 Nominatim
# `boundingbox` 字段一致（bbox_from_name 返回同序）。Nominatim 失败时兜底。
FALLBACK_BBOX: dict[str, tuple[float, float, float, float]] = {
    "东京": (35.61, 35.73, 139.68, 139.82),
    "大阪": (34.60, 34.72, 135.44, 135.55),
    "京都": (34.98, 35.05, 135.72, 135.79),
}


async def bbox_from_name(
    city: str, client: httpx.AsyncClient
) -> tuple[float, float, float, float] | None:
    """城市名 → bbox。Nominatim 失败/无结果 → fallback 表；仍失败返回 None。"""
    params = {"q": city, "format": "json", "limit": 1}
    try:
        resp = await client.get(
            NOMINATIM_URL, params=params, timeout=GEOCODE_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        data = resp.json()
        if data:
            bb = data[0]["boundingbox"]
            return float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
    except (httpx.HTTPError, ValueError, KeyError, IndexError):
        pass
    return FALLBACK_BBOX.get(city)