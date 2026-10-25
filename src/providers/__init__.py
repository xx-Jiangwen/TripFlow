"""数据源 Provider 层。"""

from src.providers.attractions import AttractionsProvider, MockAttractionsProvider
from src.providers.osm_provider import OsmOverpassProvider


def select_provider() -> AttractionsProvider:
    """选择景点数据源。本期固定 OSM；国内高德阶段在此加城市路由。"""
    return OsmOverpassProvider()