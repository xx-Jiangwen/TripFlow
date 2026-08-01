# tests/test_llm.py
import os
import pytest
from src.llm import LLMConfig, LLM


def test_llm_config_loads():
    api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    if not api_key:
        pytest.skip("未配置 API Key，跳过配置加载测试")
    cfg = LLMConfig("config/models.yaml")
    assert cfg.default_model in ("claude", "qwen", "openai")
    assert cfg.api_key is not None or cfg.api_key_env


@pytest.mark.asyncio
async def test_llm_chat_returns_string():
    """集成测试：需要有效的 API Key，若无则跳过"""
    api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    if not api_key or api_key.startswith("sk-ant-dummy"):
        pytest.skip("未配置有效的 API Key，跳过集成测试")
    llm = LLM("config/models.yaml")
    result = await llm.chat("你是一个助手", "请回复'hello'")
    assert isinstance(result, str)
    assert len(result) > 0