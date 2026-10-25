"""数据源 Provider 层。"""

from src.providers.attractions import AttractionsProvider, MockAttractionsProvider
from src.providers.osm_provider import OsmOverpassProvider, default_provider


def select_provider() -> AttractionsProvider:
    """选择景点数据源。本期固定 OSM；国内高德阶段在此加城市路由。

    复用进程级共享的 OsmOverpassProvider（见 ``osm_provider.default_provider``），
    使其 httpx.AsyncClient 连接池在长驻服务里只创建一次，不随请求泄漏。
    """
    return default_provider()