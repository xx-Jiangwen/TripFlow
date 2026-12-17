"""MCP server exposing source-attributed Xiaohongshu guide search."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

_REPO = Path(__file__).resolve().parents[4]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from src.knowledge.search import search_guides as _search_guides  # noqa: E402

mcp = MCPServer("guide-search")


@mcp.tool()
def search_guides(city: str, topic: str | None = None, top_k: int = 5) -> dict[str, Any]:
    """按城市搜索小红书攻略笔记。city 是城市名，如「成都」；topic 是可选主题，如「美食」「拍照」「避雷」，会匹配标题、话题标签和正文，提供时只返回命中的笔记；若一篇都未命中，则返回该城市全部可用笔记，markdown 头会明确写「未命中主题」，这些笔记不得说成与该主题有关。top_k 是返回篇数（1–10，默认 5）。结果包含攻略摘要、作者、点赞数和小红书原文链接。"""
    result = _search_guides(city, topic, top_k=top_k)
    if not result.rows:
        return {"markdown": "", "guides": []}
    note_keys = [
        str(row.get("doc_id") or row.get("url") or "")
        for row in result.rows
    ]
    content_key = hashlib.sha256(
        json.dumps(note_keys, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "markdown": result.markdown,
        "guides": result.rows,
        "city": result.city,
        "topic": topic,
        "topic_matched": result.topic_matched,
        "snapshot_date": result.snapshot_date,
        "source": "小红书采集快照",
        "content_key": content_key,
    }


if __name__ == "__main__":
    import asyncio

    asyncio.run(mcp.run_stdio_async())
