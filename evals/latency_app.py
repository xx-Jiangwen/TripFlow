"""Test-only ASGI app for the Stage 2B first-token latency measurement.

Main and resolver LLMs are instant deterministic fakes so the only real model
call in the measured turn is the memory parse fallback.  The real chat LLM is
only used when the current model purpose is ``memory_parse``; background
extraction returns an empty list without calling the provider.
"""

from __future__ import annotations

import json
from typing import Any

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import get_agent_runner
from src.observability.trace import get_current_model_purpose
from src.api import app
from src.llm import LLM, LLMResponse


def _message_from_payload(payload: dict[str, Any]) -> str:
    return str(payload.get("message") or "")


class FastHost:
    async def skills_for_async(self, mount: str, user_id: str | None = None):
        return []

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        return []


class FastMain:
    async def chat_messages(self, messages, tools=None, stream=False,
                            disable_thinking=False, on_delta=None,
                            response_format=None, **kwargs):
        if on_delta is not None:
            maybe = on_delta("好的。")
            if hasattr(maybe, "__await__"):
                await maybe
        return LLMResponse(content="好的。")


class FastResolver:
    async def chat_messages(self, messages, **kwargs):
        payload: dict[str, Any] = {}
        try:
            payload = json.loads(messages[-1]["content"])
        except Exception:
            pass
        message = _message_from_payload(payload)
        return LLMResponse(content=json.dumps({
            "kind": "continue", "topic_id": None, "rewritten": message,
            "related": [], "needs_history": False, "confidence": 0.95,
        }, ensure_ascii=False))


class PurposeRoutedMemoryLLM:
    """Only memory_parse may reach the real provider."""

    def __init__(self) -> None:
        self.real = LLM(model_name="qwen-fast")
        self.real.cfg.temperature = 0.0
        self.model = self.real.cfg.model

    async def chat_messages(self, messages, **kwargs):
        if get_current_model_purpose() != "memory_parse":
            return LLMResponse(content='{"memories":[]}')
        return await self.real.chat_messages(messages, **kwargs)


_RUNNER = AgentRunner(
    FastMain(),
    FastHost(),
    AgentConfig(),
    resolver_llm=FastResolver(),
    memory_llm=PurposeRoutedMemoryLLM(),
)
app.dependency_overrides[get_agent_runner] = lambda: _RUNNER
