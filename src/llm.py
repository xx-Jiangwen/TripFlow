"""统一 LLM 调用封装，支持 Claude / Qwen / OpenAI 切换"""

import os
from collections.abc import AsyncGenerator
import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()


class ToolCall(BaseModel):
    """工具调用，兼容 OpenAI tool_calls 格式"""
    id: str | None = None
    name: str
    arguments: str  # JSON 字符串


class LLMResponse(BaseModel):
    """LLM 调用返回，支持纯文本回复和工具调用"""
    content: str | None = None
    tool_calls: list[ToolCall] | None = None


class LLMConfig:
    """从 models.yaml 加载的模型配置"""
    def __init__(self, config_path: str = "config/models.yaml"):
        with open(config_path) as f:
            data = yaml.safe_load(f)
        self.default_model = data["default_model"]
        model_cfg = data["models"][self.default_model]
        self.api_type = model_cfg["api_type"]
        self.model = model_cfg["model"]
        self.api_key_env = model_cfg["api_key_env"]
        self.api_key = os.getenv(self.api_key_env)
        self.max_tokens = model_cfg.get("max_tokens", 4096)
        self.temperature = model_cfg.get("temperature", 0.3)
        self.base_url = model_cfg.get("base_url", None)
        if not self.api_key:
            raise ValueError(f"环境变量 {self.api_key_env} 未设置")


class LLM:
    """统一 LLM 接口"""

    def __init__(self, config_path: str = "config/models.yaml"):
        self.cfg = LLMConfig(config_path)

    async def chat(self, system: str, user: str) -> str:
        if self.cfg.api_type == "anthropic":
            return await self._call_anthropic(system, user)
        elif self.cfg.api_type in ("openai", "openai_compatible"):
            return await self._call_openai(system, user)
        else:
            raise ValueError(f"不支持的 api_type: {self.cfg.api_type}")

    async def _call_anthropic(self, system: str, user: str) -> str:
        import anthropic
        client = anthropic.AsyncAnthropic(api_key=self.cfg.api_key)
        response = await client.messages.create(
            model=self.cfg.model,
            system=system,
            messages=[{"role": "user", "content": user}],
            max_tokens=self.cfg.max_tokens,
            temperature=self.cfg.temperature,
        )
        return response.content[0].text

    async def _call_openai(self, system: str, user: str) -> str:
        from openai import AsyncOpenAI
        kwargs = {"api_key": self.cfg.api_key}
        if self.cfg.base_url:
            kwargs["base_url"] = self.cfg.base_url
        client = AsyncOpenAI(**kwargs)
        response = await client.chat.completions.create(
            model=self.cfg.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self.cfg.max_tokens,
            temperature=self.cfg.temperature,
        )
        return response.choices[0].message.content

    async def chat_with_tools(self, system: str, user: str, tools: list[dict] | None = None) -> LLMResponse:
        """支持工具调用的对话。返回 LLMResponse，包含 content 或 tool_calls。"""
        # OpenAI 请求参数：tools 会触发原生 JSON 响应
        if self.cfg.api_type not in ("openai", "openai_compatible"):
            raise ValueError(f"工具调用暂不支持 api_type: {self.cfg.api_type}")

        from openai import AsyncOpenAI
        client = AsyncOpenAI(api_key=self.cfg.api_key, base_url=self.cfg.base_url)

        create_kwargs = dict(
            model=self.cfg.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self.cfg.max_tokens,
            temperature=self.cfg.temperature,
        )
        if tools:
            create_kwargs["tools"] = tools
        response = await client.chat.completions.create(**create_kwargs)
        msg = response.choices[0].message

        tool_calls = None
        if msg.tool_calls:
            tool_calls = [
                ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=tc.function.arguments,
                )
                for tc in msg.tool_calls
            ]
        return LLMResponse(content=msg.content, tool_calls=tool_calls)

    async def chat_stream(self, system: str, user: str) -> AsyncGenerator[str, None]:
        """流式对话，逐块产出文本增量（未开启工具调用）。

        Args:
            system: 系统提示。
            user: 用户消息。

        Yields:
            增量文本片段（content delta）。
        """
        if self.cfg.api_type not in ("openai", "openai_compatible"):
            raise ValueError(f"流式暂不支持 api_type: {self.cfg.api_type}")

        from openai import AsyncOpenAI
        client = AsyncOpenAI(api_key=self.cfg.api_key, base_url=self.cfg.base_url)
        stream = await client.chat.completions.create(
            model=self.cfg.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self.cfg.max_tokens,
            temperature=self.cfg.temperature,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                yield delta