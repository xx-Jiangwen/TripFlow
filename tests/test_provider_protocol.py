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
