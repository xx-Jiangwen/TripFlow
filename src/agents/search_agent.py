"""搜索比价 Agent — 通过 Function Calling 决策调用 MCP 工具"""

import json
from src.models import ParsedConstraint
from src.mcp_server import MockMCPServer
from src.providers import AttractionsProvider, MockAttractionsProvider

SYSTEM_PROMPT = """你是旅行搜索比价助手。

你负责根据用户的需求，调用搜索工具获取航班、酒店、景点信息。

工具列表：
1. search_flights(origin, dest, date) — 查询航班价格
2. search_hotels(city, checkin, checkout, max_price) — 查询酒店
3. search_attractions(city, interests) — 查询景点

执行规则：
- 优先查到达日航班与住宿，再按兴趣查景点
- 价格超预算时主动降档
- 输出 JSON 格式：{"flights": [...], "hotels": [...], "attractions": [...]}
- 如果某个工具无数据，返回空数组"""


async def search_agent(
    llm,
    mcp: MockMCPServer,
    parsed: ParsedConstraint,
    attractions_provider: AttractionsProvider = MockAttractionsProvider(),
) -> dict:
    """执行搜索比价。景点走 attractions_provider（真实/Mock），航班酒店走 mcp。"""
    # 简化实现：直接调用工具，不经过 LLM 决策
    # 后续可升级为 LLM 决定调用顺序
    flights = [f.model_dump() for f in mcp.search_flights("上海", parsed.dest, parsed.start_date)]
    hotels = [h.model_dump() for h in mcp.search_hotels(parsed.dest, max_price=parsed.budget_cny // parsed.days if parsed.budget_cny else None)]
    attractions = [a.model_dump() for a in await attractions_provider.search_attractions(parsed.dest, parsed.interests)]

    return {
        "flights": flights,
        "hotels": hotels,
        "attractions": attractions,
    }