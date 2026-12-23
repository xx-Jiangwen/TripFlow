"""Demo flight/hotel MCP server. Self-contained: only depends on the `mcp` package.

Run standalone (stdio):  python3 ./server/server.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

DATA = Path(__file__).resolve().parent / "data"

mcp = MCPServer("flight-hotel-mock")


def _load(name: str) -> dict[str, list[dict[str, Any]]]:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


@mcp.tool()
def search_flights(dest: str, origin: str = "上海", date: str | None = None) -> dict[str, Any]:
    """查询前往目的地城市的演示航班（非真实报价）。dest: 目的地城市中文名，如「东京」；origin: 出发城市；date: 出发日期 YYYY-MM-DD，可选。"""
    rows = _load("flights.json").get(dest.strip(), [])
    flights = [{**r, "origin": origin, "dest": dest, **({"date": date} if date else {})} for r in rows]
    return {"flights": sorted(flights, key=lambda r: r.get("price_cny", 0))}


@mcp.tool()
def search_hotels(
    city: str,
    checkin: str | None = None,
    checkout: str | None = None,
    keyword: str | None = None,
) -> dict[str, Any]:
    """查询城市的演示酒店（非真实报价）。city: 城市中文名；checkin/checkout: 入住/离店日期 YYYY-MM-DD，可选；keyword: 区域或地标，可选。"""
    rows = _load("hotels.json").get(city.strip(), [])
    if keyword and keyword.strip():
        needle = keyword.strip()
        rows = [
            row for row in rows
            if needle in str(row.get("name", "")) or needle in str(row.get("area", ""))
        ]
    return {"hotels": rows}


if __name__ == "__main__":
    import asyncio

    asyncio.run(mcp.run_stdio_async())
