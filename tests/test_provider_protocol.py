# tests/test_provider_protocol.py
import pytest
from src.models import AttractionResult
from src.providers.attractions import AttractionsProvider, MockAttractionsProvider


@pytest.mark.asyncio
async def test_mock_provider_returns_tokyo_attractions():
    provider = MockAttractionsProvider()
    results = await provider.search_attractions("东京")
    assert len(results) >= 3
    assert isinstance(results[0], AttractionResult)
    assert results[0].lat is not None
    assert results[0].lng is not None


@pytest.mark.asyncio
async def test_mock_provider_filters_by_interests():
    provider = MockAttractionsProvider()
    # interests 为 None 时返回全部；给定 interests 时至少不崩
    all_results = await provider.search_attractions("东京")
    filtered = await provider.search_attractions("东京", ["美食"])
    assert len(filtered) <= len(all_results)


def test_mock_provider_satisfies_protocol():
    provider = MockAttractionsProvider()
    assert isinstance(provider, AttractionsProvider)


from src.providers import select_provider


def test_select_provider_returns_osm_provider():
    provider = select_provider()
    assert provider.__class__.__name__ == "OsmOverpassProvider"
    assert isinstance(provider, AttractionsProvider)


def test_select_provider_reuses_shared_client():
    """select_provider() 复用进程级单例：多个调用共享同一个 httpx.AsyncClient。

    这样长驻服务里不因每次请求新建连接池而泄漏（修复前每请求新建 client）。
    """
    p1 = select_provider()
    p2 = select_provider()
    assert p1 is not None
    assert p1 is p2
    assert p1._client is p2._client
