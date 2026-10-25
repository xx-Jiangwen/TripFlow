# tests/test_geocoding.py
import httpx
import pytest
from src.providers.geocoding import (
    FALLBACK_BBOX,
    bbox_from_name,
)


@pytest.mark.asyncio
async def test_bbox_from_nominatim_success():
    """MockTransport 返回合法 boundingbox → 解析成功。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"boundingbox": ["34.9", "35.9", "135.2", "135.9"]}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("大阪", client)
    assert bbox == (34.9, 35.9, 135.2, 135.9)


@pytest.mark.asyncio
async def test_bbox_empty_result_falls_back():
    """Nominatim 空结果 → fallback 表命中东京。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("东京", client)
    assert bbox == FALLBACK_BBOX["东京"]


@pytest.mark.asyncio
async def test_bbox_nominatim_error_falls_back():
    """Nominatim 网络错误 → fallback 表命中。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("东京", client)
    assert bbox == FALLBACK_BBOX["东京"]


@pytest.mark.asyncio
async def test_bbox_unknown_city_returns_none():
    """未知城市且 Nominatim 失败 → None（上层降级 Mock）。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("亚特兰蒂斯", client)
    assert bbox is None