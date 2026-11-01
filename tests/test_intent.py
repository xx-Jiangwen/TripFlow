"""意图识别架构集成测试

这些测试调用真实 LLM (qwen3.7-plus via DashScope)。
需要 DASHSCOPE_API_KEY 环境变量。
"""
import os
import pytest
from src.llm import LLM, LLMResponse, ToolCall


def _has_api_key() -> bool:
    return bool(os.getenv("DASHSCOPE_API_KEY"))


@pytest.mark.asyncio
async def test_llm_chat_with_tools():
    """测试 LLM 的 chat_with_tools 方法能正常调用"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    llm = LLM()
    tools = [{
        "type": "function",
        "function": {
            "name": "test_tool",
            "description": "测试工具",
            "parameters": {
                "type": "object",
                "properties": {
                    "input": {"type": "string", "description": "输入"},
                },
                "required": ["input"],
            },
        },
    }]
    response = await llm.chat_with_tools("你是一个测试助手", "说你好", tools=tools)
    assert isinstance(response, LLMResponse)
    # 闲聊场景不应该调用工具
    assert response.tool_calls is None or len(response.tool_calls) == 0
    assert response.content is not None


@pytest.mark.asyncio
async def test_param_extract_travel_plan():
    """测试旅游参数提取"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.param_extract import param_extract
    llm = LLM()
    result = await param_extract(llm, "我想去东京玩5天，预算5000")
    assert result.params.get("dest") == "东京"
    assert result.params.get("days") == 5
    assert result.complete is True


@pytest.mark.asyncio
async def test_param_extract_incomplete():
    """测试缺参数场景"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.param_extract import param_extract
    llm = LLM()
    result = await param_extract(llm, "我想去旅游")
    assert result.complete is False


@pytest.mark.asyncio
async def test_param_extract_with_accumulated():
    """测试累积参数合并"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.param_extract import param_extract
    llm = LLM()
    acc = {"dest": "东京"}
    result = await param_extract(llm, "5天，预算4000", accumulated_params=acc)
    assert result.params.get("dest") == "东京"
    assert result.params.get("days") == 5
    assert result.params.get("budget_cny") == 4000
    assert result.complete is True


@pytest.mark.asyncio
async def test_query_rewrite_no_history():
    """测试无历史时不重写"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.query_rewrite import query_rewrite
    llm = LLM()
    result = await query_rewrite(llm, "我想去旅游", history=None)
    assert result.query == "我想去旅游"
    assert result.is_related is False


@pytest.mark.asyncio
async def test_query_rewrite_with_history():
    """测试有历史时重写"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.query_rewrite import query_rewrite
    llm = LLM()
    history = "用户: 我想去旅游\n助手: 好的！您想去哪个城市？\n用户: 东京"
    result = await query_rewrite(llm, "5天，预算4000", history=history)
    assert result.is_related is True
    assert "东京" in result.query
    assert "5天" in result.query


@pytest.mark.asyncio
async def test_query_rewrite_unrelated():
    """测试无关消息不重写"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.query_rewrite import query_rewrite
    llm = LLM()
    history = "用户: 我想去旅游\n用户: 东京"
    result = await query_rewrite(llm, "你好", history=history)
    assert result.is_related is False
    assert result.query == "你好"


@pytest.mark.asyncio
async def test_intent_agent_travel():
    """测试旅游意图识别"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.intent_agent import intent_agent
    from src.models import IntentType
    llm = LLM()
    result = await intent_agent(llm, "我想去东京旅游")
    assert result.intent == IntentType.TRAVEL


@pytest.mark.asyncio
async def test_intent_agent_chitchat():
    """测试闲聊意图识别"""
    if not _has_api_key():
        pytest.skip("DASHSCOPE_API_KEY 未设置，跳过集成测试")
    from src.agents.intent_agent import intent_agent
    from src.models import IntentType
    llm = LLM()
    result = await intent_agent(llm, "你好呀")
    assert result.intent == IntentType.CHITCHAT