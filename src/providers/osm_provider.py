"""OSM/Overpass 真实景点数据源。"""

import time
import weakref

import httpx
from src.models import AttractionResult
from src.providers.attractions import AttractionsProvider, MockAttractionsProvider
from src.providers.geocoding import OVERPASS_URLS, USER_AGENT, bbox_from_name
from src.providers.tag_mapping import (
    CATEGORY_DURATION,
    DEFAULT_DURATION,
    DEFAULT_RATING,
    map_interests_to_tags,
    osm_tag_to_category,
)

MAX_RESULTS = 20
OVERPASS_TIMEOUT = 4.0
LOOKUP_CACHE_TTL_S = 3600.0

# The POI MCP server creates a provider per tool call but reuses one process-wide
# AsyncClient. Weak client keys keep the hour-long cache effective in production
# while isolating independent clients (including test transports).
_LOOKUP_CACHE: weakref.WeakKeyDictionary[
    httpx.AsyncClient,
    dict[tuple[str, tuple[str, ...]], tuple[float, list[AttractionResult]]],
] = weakref.WeakKeyDictionary()


def reset_lookup_cache() -> None:
    """Clear the in-process POI cache (used by tests and provider reloads)."""
    _LOOKUP_CACHE.clear()


class OsmOverpassProvider:
    """经 Nominatim + Overpass 查真实 OSM POI。失败降级到 fallback（Mock）。"""

    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        fallback: AttractionsProvider | None = None,
    ) -> None:
        self._client = http_client or httpx.AsyncClient(timeout=OVERPASS_TIMEOUT)
        self._fallback = fallback or MockAttractionsProvider()

    @staticmethod
    def _build_query(tags: list[str], bbox: tuple[float, float, float, float]) -> str:
        """tags → 单条 Overpass 语句。跨 key 条件拆成 union，避免单个方括号内 `|` 拼接。

        同一 key 的多值用单括号正则 ``"amenity"~"restaurant|cafe|bar"``（合法）。
        跨 key 条件（如 ``["amenity=restaurant", "tourism=museum"]``）若拼进同一个
        方括号会非法（Overpass 400：``',' or ']' expected - '|' found``），因此每个
        key 生成一个独立子语句，多个 key 时用 ``(...;...)`` union 合并成一条语句：
        ``(node["amenity"~"restaurant"](bbox);node["tourism"~"museum"](bbox);)``。

        `shop=*` 这类 key-presence 通配符展开为 `["shop"]`（键存在即匹配），
        而不是 `"shop"~"*"` ——后者是一个悬空的 `*` 量词，Overpass QL 会拒绝。

        bbox: (south, north, west, east) — Nominatim/FALLBACK_BBOX order;
        emitted to Overpass as (south, west, north, east).
        """
        key_groups: dict[str, list[str]] = {}
        for tag in tags:
            key, _, value = tag.partition("=")
            key_groups.setdefault(key, []).append(value)
        south, north, west, east = bbox
        bbox_q = f"({south},{west},{north},{east})"  # Overpass QL 顺序: (south, west, north, east)
        child_statements = []
        for key, vals in key_groups.items():
            if "*" in vals:
                cond = f'"{key}"'
            else:
                cond = f'"{key}"~"{"|".join(vals)}"'
            child_statements.append(f"node[{cond}]{bbox_q}")
        if len(child_statements) == 1:
            body = child_statements[0] + ";"
        else:
            body = "(" + ";".join(child_statements) + ";);"
        return f"[out:json];{body}out center {MAX_RESULTS};"

    @staticmethod
    def _map_element(el: dict) -> AttractionResult | None:
        tags = el.get("tags") or {}
        name = tags.get("name")
        if not name:
            return None
        if "center" in el:
            lat, lon = float(el["center"]["lat"]), float(el["center"]["lon"])
        else:
            lat, lon = float(el["lat"]), float(el["lon"])
        # 用第一个匹配已知 tag 的作为 category
        category = "景点"
        for tag in tags:
            if tag in {"tourism", "historic", "amenity", "shop", "leisure"}:
                mapped = osm_tag_to_category(f"{tag}={tags[tag]}")
                if mapped != "景点":
                    category = mapped
                    break
        return AttractionResult(
            name=name,
            rating=DEFAULT_RATING,
            duration_min=CATEGORY_DURATION.get(category, DEFAULT_DURATION),
            category=category,
            lat=lat,
            lng=lon,
        )

    async def search_attractions(
        self, city: str, interests: list[str] | None = None
    ) -> list[AttractionResult]:
        tags = map_interests_to_tags(interests)
        try:
            interest_key = tuple(sorted({str(interest) for interest in (interests or [])}))
            lookup_key = (city, interest_key)
            client_cache = _LOOKUP_CACHE.setdefault(self._client, {})
            cached = client_cache.get(lookup_key)
            if cached is not None and cached[0] > time.monotonic():
                return [item.model_copy(deep=True) for item in cached[1]]

            bbox = await bbox_from_name(city, self._client)
            if bbox is None:
                return await self._fallback.search_attractions(city, interests)

            raw = await self._fetch_elements(tags, bbox)
            if raw is None:
                return await self._fallback.search_attractions(city, interests)
            # 映射阶段也在降级边界内：任何解析/映射异常 → fallback（spec：解析失败即降级）
            results = []
            for el in raw:
                mapped = self._map_element(el)
                if mapped is not None:
                    results.append(mapped)
            client_cache[lookup_key] = (
                time.monotonic() + LOOKUP_CACHE_TTL_S,
                [item.model_copy(deep=True) for item in results],
            )
            return results
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
            return await self._fallback.search_attractions(city, interests)

    async def _fetch_elements(
        self, tags: list[str], bbox: tuple[float, float, float, float]
    ) -> list[dict] | None:
        """Try each mirror, retrying one 429/5xx response per mirror."""
        query = self._build_query(tags, bbox)
        for url in OVERPASS_URLS:
            for attempt in range(2):
                try:
                    response = await self._client.post(
                        url,
                        data={"data": query},
                        headers={"User-Agent": USER_AGENT},
                        timeout=OVERPASS_TIMEOUT,
                    )
                    if (
                        response.status_code == 429
                        or 500 <= response.status_code < 600
                    ) and attempt == 0:
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, dict):
                        raise TypeError("Overpass response is not an object")
                    elements = payload.get("elements", [])
                    if not isinstance(elements, list):
                        raise TypeError("Overpass elements is not a list")
                    return elements
                except (httpx.HTTPError, ValueError, TypeError):
                    break
        return None


_default_provider: OsmOverpassProvider | None = None


def default_provider() -> OsmOverpassProvider:
    """进程级共享的 OsmOverpassProvider（复用同一个 httpx.AsyncClient）。

    只作用于 ``select_provider()`` 的默认路径：调用方未注入 http_client 时复用
    同一连接池，避免长驻服务每个请求新建 AsyncClient 而泄漏。测试注入自己的
    MockTransport client，不经过本单例。
    """
    global _default_provider
    if _default_provider is None:
        _default_provider = OsmOverpassProvider()
    return _default_provider
