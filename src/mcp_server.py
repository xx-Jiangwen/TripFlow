"""Mock MCP Server — 返回固定假数据，接口契约与真实一致"""

import json
from pathlib import Path
from src.models import FlightResult, HotelResult, AttractionResult


DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "mock"


class MockMCPServer:
    """本地 Mock MCP Server，后续替换为真实 MCP Server 时编排层零改动"""

    def __init__(self, data_dir: str | None = None):
        self.data_dir = Path(data_dir) if data_dir else DATA_DIR
        self._cache = {}

    def _load(self, name: str) -> dict:
        if name not in self._cache:
            path = self.data_dir / f"{name}.json"
            with open(path) as f:
                self._cache[name] = json.load(f)
        return self._cache[name]

    def search_flights(self, origin: str, dest: str, date: str | None = None) -> list[FlightResult]:
        """查询航班"""
        data = self._load("flights")
        results = data.get(dest, [])
        return [FlightResult(**r) for r in results]

    def search_hotels(self, city: str, checkin: str | None = None,
                      checkout: str | None = None, max_price: int | None = None) -> list[HotelResult]:
        """查询酒店"""
        data = self._load("hotels")
        results = data.get(city, [])
        if max_price:
            results = [r for r in results if r["price_cny_per_night"] <= max_price]
        return [HotelResult(**r) for r in results]

    def search_attractions(self, city: str, interests: list[str] | None = None) -> list[AttractionResult]:
        """查询景点"""
        data = self._load("attractions")
        results = data.get(city, [])
        return [AttractionResult(**r) for r in results]