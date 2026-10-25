# tests/test_osm_provider.py
import urllib.parse

import httpx
import pytest
from src.models import AttractionResult
from src.providers.osm_provider import OsmOverpassProvider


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
        if request.url.host != "nominatim.openstreetmap.org":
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


def test_build_query_shop_wildcard_emits_key_presence():
    """`shop=*` 必须编译成键存在匹配 ``["shop"]``，而不是悬空量词 ``~"*"``。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(["shop=*"], bbox)
    assert '["shop"]' in query
    assert '~"*"' not in query


def test_build_query_mixed_value_and_wildcard():
    """值匹配与键存在匹配可共存于同一查询。"""
    bbox = (35.61, 35.73, 139.68, 139.82)
    query = OsmOverpassProvider._build_query(
        ["amenity=restaurant", "amenity=cafe", "shop=*"], bbox
    )
    assert '"amenity"~"restaurant|cafe"' in query
    assert '|"shop"]' in query
    assert '~"*"' not in query
