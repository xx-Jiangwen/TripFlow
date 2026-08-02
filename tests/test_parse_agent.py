# tests/test_parse_agent.py
import os
import pytest
from src.agents.parse_agent import parse_agent, SYSTEM_PROMPT
from src.llm import LLM
from src.models import ParsedConstraint


def test_system_prompt_contains_required_elements():
    assert "ReAct" in SYSTEM_PROMPT
    assert "ParsedConstraint" not in SYSTEM_PROMPT  # 应该用自然语言描述 Schema
    assert "白名单" in SYSTEM_PROMPT


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or os.getenv("OPENAI_API_KEY")),
    reason="未配置 API Key，跳过集成测试",
)
async def test_parse_agent_returns_parsed_constraint():
    """集成测试：需要有效的 API Key"""
    llm = LLM("config/models.yaml")
    result = await parse_agent(llm, "东京玩5天预算4000喜欢美食")
    assert isinstance(result, ParsedConstraint)
    assert result.dest == "东京"
    assert result.days == 5
    assert result.budget_cny == 4000
    assert "美食" in result.interests
