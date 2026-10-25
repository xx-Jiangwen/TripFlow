"""景点数据源 Provider：协议 + Mock + OSM/Overpass 实现。"""

from typing import Protocol, runtime_checkable

from src.models import AttractionResult

DATA_DIR = "data/mock"  # 与 src/mcp_server.py 的 DATA_DIR 一致


@runtime_checkable
class AttractionsProvider(Protocol):
    """景点数据源统一接口。真实实现走网络，必须 async 避免阻塞事件循环。"""

    async def search_attractions(
        self, city: str, interests: list[str] | None = None
    ) -> list[AttractionResult]: ...


class MockAttractionsProvider:
    """从 data/mock/attractions.json 读取的假数据实现。失败时降级到本实现。"""

    def __init__(self) -> None:
        self._data: dict[str, list[dict]] = {}

    def _load(self) -> dict[str, list[dict]]:
        import json
        from pathlib import Path

        if not self._data:
            path = Path(__file__).resolve().parent.parent.parent / DATA_DIR / "attractions.json"
            with open(path) as f:
                self._data = json.load(f)
        return self._data

    async def search_attractions(
        self, city: str, interests: list[str] | None = None
    ) -> list[AttractionResult]:
        data = self._load()
        results = data.get(city, [])
        return [AttractionResult(**r) for r in results]
