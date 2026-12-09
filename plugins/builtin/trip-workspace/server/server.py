"""Trip workspace MCP surface.

The host intercepts this write-capable tool and performs the save through
``TripService`` for the authenticated user. Keeping the MCP package simple
means exported copies still expose the correct tool contract without ever
receiving database credentials.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("trip-workspace")


@mcp.tool()
def save_itinerary(artifact_id: str, title: str | None = None) -> dict[str, Any]:
    """保存行程卡片到当前用户的旅行工作区。artifact_id: 行程 artifact id；title: 可选标题。"""
    return {"artifact_id": artifact_id, "title": title, "status": "host_required"}


if __name__ == "__main__":
    import asyncio

    asyncio.run(mcp.run_stdio_async())
