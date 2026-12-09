# tests/test_orchestrator.py
import os
import pytest
from src.orchestrator import Orchestrator


@pytest.mark.skipif(
    not os.getenv("ANTHROPIC_API_KEY") and not os.getenv("DASHSCOPE_API_KEY") and not os.getenv("OPENAI_API_KEY"),
    reason="需要 LLM API key 才能运行端到端测试",
)
@pytest.mark.asyncio
async def test_orchestrator_full_pipeline():
    """端到端测试：完整流程"""
    orch = Orchestrator()
    result = await orch.run("东京玩3天预算5000喜欢美食")
    assert result.itinerary is not None
    assert len(result.itinerary.days) > 0
    assert result.itinerary.status in ("ok", "partial")


@pytest.mark.skipif(
    not os.getenv("ANTHROPIC_API_KEY") and not os.getenv("DASHSCOPE_API_KEY") and not os.getenv("OPENAI_API_KEY"),
    reason="需要 LLM API key 才能运行端到端测试",
)
@pytest.mark.asyncio
async def test_orchestrator_handles_invalid_dest():
    """测试无效目的地降级"""
    orch = Orchestrator()
    result = await orch.run("火星玩3天")
    # 解析失败时，itinerary 应该为 error 状态
    assert result.itinerary is None or result.itinerary.status == "error"
