"""OSM/Overpass 真实景点数据源。"""

import httpx
from src.models import AttractionResult
from src.providers.attractions import AttractionsProvider, MockAttractionsProvider
from src.providers.geocoding import OVERPASS_URL, USER_AGENT, bbox_from_name
from src.providers.tag_mapping import (
    CATEGORY_DURATION,
    DEFAULT_DURATION,
    DEFAULT_RATING,
    map_interests_to_tags,
    osm_tag_to_category,
)

MAX_RESULTS = 20
OVERPASS_TIMEOUT = 10.0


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
        """tags: ["amenity=restaurant", "amenity=cafe"] → Overpass OR 条件。

        `shop=*` 这类 key-presence 通配符展开为 `["shop"]`（键存在即匹配），
        而不是 `"shop"~"*"` ——后者是一个悬空的 `*` 量词，Overpass QL 会拒绝。
        """
        key_groups: dict[str, list[str]] = {}
        for tag in tags:
            key, _, value = tag.partition("=")
            key_groups.setdefault(key, []).append(value)
        fragments = []
        for key, vals in key_groups.items():
            if "*" in vals:
                fragments.append(f'"{key}"')
            else:
                fragments.append(f'"{key}"~"{"|".join(vals)}"')
        conds = "|".join(fragments)
        south, north, west, east = bbox
        return (
            f'[out:json];node[{conds}]({south},{north},{west},{east});'
            f"out center {MAX_RESULTS};"
        )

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
            bbox = await bbox_from_name(city, self._client)
            if bbox is None:
                return await self._fallback.search_attractions(city, interests)
            elements = await self._client.post(
                OVERPASS_URL,
                data={"data": self._build_query(tags, bbox)},
                headers={"User-Agent": USER_AGENT},
            )
            elements.raise_for_status()
            raw = elements.json().get("elements", [])
            # 映射阶段也在降级边界内：任何解析/映射异常 → fallback（spec：解析失败即降级）
            results = []
            for el in raw:
                mapped = self._map_element(el)
                if mapped is not None:
                    results.append(mapped)
            return results
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
            return await self._fallback.search_attractions(city, interests)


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
