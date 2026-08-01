# tests/test_search_agent.py
import os
import pytest
from src.agents.search_agent import search_agent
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