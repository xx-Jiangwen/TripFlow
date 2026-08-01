# tests/test_rag_agent.py
import os
import pytest
from src.agents.rag_agent import rag_agent
from src.rag_store import RAGStore
from src.models import ParsedConstraint


@pytest.mark.skipif(not os.getenv("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY 未配置")
@pytest.mark.asyncio
async def test_rag_agent_returns_knowledge():
    from src.llm import LLM
    llm = LLM("config/models.yaml")
    store = RAGStore(guide_dir="data/guides")
    parsed = ParsedConstraint(dest="东京", days=5, interests=["美食"])
    result = await rag_agent(llm, store, parsed)
    assert len(result) > 0
    assert result[0].content
    assert result[0].src
