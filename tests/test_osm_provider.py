# tests/test_osm_provider.py
import urllib.parse

import httpx
import pytest
from src.models import AttractionResult
from src.providers.attractions import MockAttractionsProvider
from src.providers.geocoding import OVERPASS_URLS
from src.providers.osm_provider import OsmOverpassProvider
from src.providers.tag_mapping import map_interests_to_tags


def _overpass_handler(bbox: tuple) -> httpx.Response:
    """构造一个返回东京知名 POI 的 Overpass 响应。"""
    elements = [
        {"type": "node", "id": 1, "lat": 35.7148, "lon": 139.7967,
         "tags": {"name": "浅草寺", "tourism": "attraction"}},
        {"type": "node", "id": 2, "lat": 35.6580, "lon": 139.7016,
         "tags": {"name": "东京铁塔", "tourism": "viewpoint"}},
        # 无 name 的 POI 应被丢弃
        {"type": "node", "id": 3, "lat": 35.60, "lon": 139.70, "tags": {}},
    ]
    return httpx.Response(200, json={"elements": elements})


@pytest.mark.asyncio
async def test_osm_provider_maps_elements():
    def handler(request: httpx.Request) -> httpx.Response:
        # bbox_from_name 先发 Nominatim GET（无 body），断言只应作用于 Overpass POST
        if request.method == "POST":
            # form-encoded 的 body，解码后应包含默认 tag 查询条件
            query = urllib.parse.unquote(request.content.decode())
            assert '"tourism"~"attraction"' in query  # 默认 tag 进查询
        return _overpass_handler((35.61, 35.73, 139.68, 139.82))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert len(results) == 2          # 无 name 的被丢弃
    assert results[0].name == "浅草寺"
    assert results[0].lat == 35.7148
    assert results[0].category == "景点"
    assert results[0].rating == 4.0   # 缺省值，不伪造
    assert results[1].category == "观景"
    assert isinstance(results[0], AttractionResult)


@pytest.mark.asyncio
async def test_osm_provider_overpass_failure_falls_back_to_mock():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)  # Overpass 限流

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    # 降级 Mock：东京应有 >= 3 条
    assert len(results) >= 3
    assert results[0].name  # 是 mock 里的真实名字（如"浅草寺"）


@pytest.mark.asyncio
async def test_osm_provider_geocode_failure_falls_back():
    """Nominatim 失败 → fallback 表命中 → Overpass 正常。"""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "nominatim.openstreetmap.org":
            return httpx.Response(500)
        return _overpass_handler((35.61, 35.73, 139.68, 139.82))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert len(results) >= 1


@pytest.mark.asyncio
async def test_osm_provider_empty_overpass_returns_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"elements": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert results == []


@pytest.mark.asyncio
async def test_osm_provider_non_object_json_falls_back():
    """Overpass 返回 200 但 JSON 非对象（如 []）→ 解析失败降级 Mock 而非抛错。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])  # list 无 .get → AttributeError

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert len(results) >= 3          # 降级 Mock 东京数据


@pytest.mark.asyncio
async def test_osm_provider_malformed_element_falls_back():
    """元素 tags 不是 dict（解析期异常）→ 映射阶段也在降级边界内，降级 Mock。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"elements": [
            {"type": "node", "id": 99, "tags": "not-a-dict"},
        ]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert len(results) >= 3          # 降级 Mock 东京数据


@pytest.mark.asyncio
async def test_osm_provider_missing_tags_element_skipped():
    """元素缺 tags 键 → _map_element 返回 None 被跳过，返回空数组而非崩溃。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"elements": [
            {"type": "node", "id": 100},  # 无 tags → 无 name → 丢弃
        ]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert results == []


@pytest.mark.asyncio
async def test_osm_provider_retries_transient_status_then_fails_over_and_caches():
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "nominatim.openstreetmap.org":
            return httpx.Response(200, json=[{
                "boundingbox": ["35.61", "35.73", "139.68", "139.82"],
            }])
        posts.append(str(request.url))
        if request.url.host == "overpass-api.de":
            return httpx.Response(502)
        return _overpass_handler((35.61, 35.73, 139.68, 139.82))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        first = await OsmOverpassProvider(http_client=client).search_attractions("东京")
        second = await OsmOverpassProvider(http_client=client).search_attractions("东京")

    assert [result.name for result in first] == [result.name for result in second]
    assert posts == [OVERPASS_URLS[0], OVERPASS_URLS[0], OVERPASS_URLS[1]]


@pytest.mark.asyncio
async def test_osm_provider_healthy_empty_is_cached_without_fallback():
    class TrackingFallback(MockAttractionsProvider):
        used = False

        async def search_attractions(self, city, interests=None):
            self.used = True
            return await super().search_attractions(city, interests)

    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.url.host == "nominatim.openstreetmap.org":
            return httpx.Response(200, json=[{
                "boundingbox": ["35.61", "35.73", "139.68", "139.82"],
            }])
        posts += 1
        return httpx.Response(200, json={"elements": []})

    fallback = TrackingFallback()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client, fallback=fallback)
        assert await provider.search_attractions("东京") == []
        assert await provider.search_attractions("东京") == []

    assert posts == 1
    assert fallback.used is False


def test_build_query_shop_wildcard_emits_key_presence():
    """`shop=*` 必须编译成键存在匹配 ``["shop"]``，而不是悬空量词 ``~"*"``。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(["shop=*"], bbox)
    assert '["shop"]' in query
    assert '~"*"' not in query


def test_build_query_mixed_value_and_wildcard():
    """跨 key 的值匹配与键存在匹配 → union 分括号，而非单括号内跨 key `|`。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(
        ["amenity=restaurant", "amenity=cafe", "shop=*"], bbox
    )
    assert '"amenity"~"restaurant|cafe"' in query
    assert 'node["shop"](' in query
    assert '|"shop"]' not in query
    assert '~"*"' not in query


def test_build_query_mixed_keys_produce_union():
    """跨 key（如 美食+历史）→ 每 key 一个括号，union 合并，绝不跨 key `|`。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(
        ["amenity=restaurant", "tourism=museum"], bbox
    )
    assert query.startswith("[out:json];(")
    assert 'node["amenity"~"restaurant"](' in query
    assert 'node["tourism"~"museum"](' in query
    assert '|"tourism"' not in query
    assert query.endswith("out center 20;")


def test_build_query_single_key_multi_value_single_bracket():
    """单 key 多值仍是单括号正则（不加 union 括号）。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(
        ["amenity=restaurant", "amenity=cafe", "amenity=bar"], bbox
    )
    assert 'node["amenity"~"restaurant|cafe|bar"](' in query
    assert '";node["' not in query  # 没有 union 子语句分隔
    assert not query.startswith("[out:json];(")


def test_build_query_shopping_food_mixed_valid_brackets():
    """购物(shop=*) + 美食(amenity=...) 映射后 → 各自独立括号，union 合并。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    tags = map_interests_to_tags(["购物", "美食"])
    query = OsmOverpassProvider._build_query(tags, bbox)
    assert query.startswith("[out:json];(")
    assert 'node["shop"](' in query
    assert 'node["amenity"~"restaurant|cafe|bar"](' in query
    assert '|"shop"]' not in query
    assert '~"*"' not in query


def test_build_query_emits_overpass_bbox_order():
    """bbox 以 Nominatim 序 (south, north, west, east) 传入，但必须按 Overpass QL
    顺序 (south, west, north, east) 输出；东京 (35.61, 35.73, 139.68, 139.82) 应
    变成 (35.61,139.68,35.73,139.82)，而不是原样拼接的 (35.61,35.73,139.68,139.82)。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(["tourism=attraction"], bbox)
    assert "(35.61,139.68,35.73,139.82)" in query
    assert "(35.61,35.73,139.68,139.82)" not in query
