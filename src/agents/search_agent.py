"""搜索 Agent — 通过 Function Calling 决策调用 MCP 工具。

**历史兼容入口，正在退役**：新路线（§2.1）明确不做机酒搜索与比价，
``search_flights`` / ``search_hotels`` 两个分支不再服务产品目标。编排层
已改为并行调用三个独立函数（``orchestrator`` 的 fan-out），本模块的
``search_agent`` 只被测试使用（``tests/test_search_agent.py``）。
**整体摘除排在退役顺序第 6 步（最后）**，理由见
``docs/technical/TripFlow_M0_Boundary_Audit.md`` §9——它一次翻红 5 个测试文件，
要等前面的步骤先建立新基线。

因此下面的 ``SYSTEM_PROMPT`` 与函数清单**保持原样**（它是历史的忠实记录，
不是当前的产品承诺）；但**不要**把它当作本系统对外能力的描述。用户可见
文案已同步为"景点检索"，见 ``src/cli.py`` 与前端 ``InputPanel.vue``。
"""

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


async def search_flights(mcp: MockMCPServer, parsed: ParsedConstraint) -> list[dict]:
    """查询到达日航班。独立函数以便并行分支单独调用。"""
    return [
        f.model_dump()
        for f in mcp.search_flights(parsed.origin or "上海", parsed.dest, parsed.start_date)
    ]


async def search_hotels(mcp: MockMCPServer, parsed: ParsedConstraint) -> list[dict]:
    """查询住宿。预算按天数摊到单晚，无预算时不限价。"""
    max_price = parsed.budget_cny // parsed.days if parsed.budget_cny and parsed.days else None
    return [h.model_dump() for h in mcp.search_hotels(parsed.dest, max_price=max_price)]


async def search_attractions(
    attractions_provider: AttractionsProvider, parsed: ParsedConstraint
) -> list[dict]:
    """按兴趣查询景点。走 provider（真实 OSM / Mock）。"""
    return [
        a.model_dump()
        for a in await attractions_provider.search_attractions(parsed.dest, parsed.interests)
    ]


async def search_agent(
    llm,
    mcp: MockMCPServer,
    parsed: ParsedConstraint,
    attractions_provider: AttractionsProvider = MockAttractionsProvider(),
) -> dict:
    """串行执行全部搜索。保留为兼容入口（测试与外部调用方在用）。

    编排层已改为并行调用上面三个独立函数（Agent 2），本函数不再被
    ``orchestrator`` 使用。三个子任务彼此无依赖，这里刻意保持串行以维持
    原有可观察行为，避免兼容入口悄悄改变语义。
    """
    return {
        "flights": await search_flights(mcp, parsed),
        "hotels": await search_hotels(mcp, parsed),
        "attractions": await search_attractions(attractions_provider, parsed),
    }
