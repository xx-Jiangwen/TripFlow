"""POI search MCP server wrapping src/providers/osm_provider.py.

Depends on the TripFlow repository (``src.providers``); see README.
When OSM is unreachable the provider falls back to mock data — the result then
carries ``fallback: true`` and the host marks it on the card and in the
model-facing summary (design §10).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

_REPO = Path(__file__).resolve().parents[4]
if str(_REPO) not in sys.path:  # standalone stdio run from inside the package
    sys.path.insert(0, str(_REPO))

from src.providers.attractions import MockAttractionsProvider  # noqa: E402
from src.providers.osm_provider import OsmOverpassProvider, default_provider  # noqa: E402

mcp = MCPServer("poi-search")


class _TrackingFallback(MockAttractionsProvider):
    """Mock provider that remembers it was used, so the result can say so."""

    used = False

    async def search_attractions(self, city, interests=None):
        self.used = True
        return await super().search_attractions(city, interests)


@mcp.tool()
async def search_pois(city: str, interests: list[str] | None = None) -> dict[str, Any]:
    """查询城市的景点 POI，返回带经纬度的地点列表。city: 城市名，如「东京」；interests: 兴趣类别，如 ["寺庙"]、["博物馆"]，可选。"""
    fallback = _TrackingFallback()
    # Reuse the process-wide HTTP client of the default provider (connection pool).
    provider = OsmOverpassProvider(http_client=default_provider()._client, fallback=fallback)
    results = await provider.search_attractions(city.strip(), interests or None)
    pois = [{"name": p.name, "category": p.category, "lat": p.lat, "lng": p.lng, "rating": p.rating,
             "source": "示例数据" if fallback.used else "OpenStreetMap"}
            for p in results[:30] if p.lat is not None and p.lng is not None]
    return {"pois": pois, "fallback": fallback.used}


if __name__ == "__main__":
    import asyncio

    asyncio.run(mcp.run_stdio_async())
