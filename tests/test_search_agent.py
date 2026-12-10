# tests/test_search_agent.py
import os
import pytest
from src.agents.search_agent import search_agent, search_flights
from src.mcp_server import MockMCPServer
from src.models import ParsedConstraint


@pytest.mark.skipif(
    not os.getenv("ANTHROPIC_API_KEY") and not os.getenv("DASHSCOPE_API_KEY") and not os.getenv("OPENAI_API_KEY"),
    reason="需要 LLM API key 才能运行集成测试",
)
@pytest.mark.asyncio
async def test_search_agent_returns_all_categories():
    from src.llm import LLM
    llm = LLM("config/models.yaml")
    mcp = MockMCPServer()
    parsed = ParsedConstraint(dest="东京", days=5, budget_cny=5000, interests=["美食"])
    result = await search_agent(llm, mcp, parsed)
    assert "flights" in result
    assert "hotels" in result
    assert "attractions" in result
    assert len(result["attractions"]) > 0


import pytest_asyncio
from src.providers import MockAttractionsProvider


@pytest.mark.asyncio
async def test_search_agent_returns_categories_with_mock_provider():
    """不依赖 LLM key：直接注入 Mock provider，验证三分类结构。"""
    llm = None  # 本用例不触发 LLM 调用
    mcp = MockMCPServer()
    parsed = ParsedConstraint(dest="东京", days=5, budget_cny=5000, interests=["美食"])
    result = await search_agent(llm, mcp, parsed, attractions_provider=MockAttractionsProvider())
    assert "flights" in result
    assert "hotels" in result
    assert "attractions" in result
    assert len(result["attractions"]) > 0
    assert result["attractions"][0]["name"]


@pytest.mark.asyncio
async def test_flight_search_uses_parsed_origin():
    class RecordingMock(MockMCPServer):
        def __init__(self):
            super().__init__()
            self.flight_args = None

        def search_flights(self, origin, dest, date=None):
            self.flight_args = (origin, dest, date)
            return super().search_flights(origin, dest, date)

    mcp = RecordingMock()
    parsed = ParsedConstraint(
        dest="成都", origin="杭州", days=5, start_date="2026-12-14",
    )
    await search_flights(mcp, parsed)
    assert mcp.flight_args == ("杭州", "成都", "2026-12-14")
