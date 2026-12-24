"""统一 LLM 调用封装，支持 Claude / Qwen / OpenAI 切换"""

import inspect
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

from src.observability.trace import get_current_model_purpose, get_current_trace
from src.token_estimate import estimate_prompt_breakdown, estimate_prompt_tokens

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
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


def transport_errors() -> tuple[type[BaseException], ...]:
    """各 SDK 的**传输层**异常：超时、连接失败、限流、5xx。

    单独挑出来是因为调用方必须把它们和"模型输出格式不对"区分开。混在一起处理
    会让"请求超时"被当成"JSON 没写对"去重试——重试的是同一个必然超时的请求，
    还会把超时文案追加进 prompt,让下一轮更容易失败。见 plan_agent 的修订循环。

    SDK 是惰性导入的（支持多种 provider），缺哪个就跳过哪个。
    """
    errs: list[type[BaseException]] = []
    for mod_name in ("openai", "anthropic"):
        try:
            mod = __import__(mod_name)
        except ImportError:
            continue
        for attr in ("APITimeoutError", "APIConnectionError", "APIStatusError"):
            exc = getattr(mod, attr, None)
            # 去重：两个 SDK 有各自的同名异常，但 anthropic 的部分异常继承自
            # openai 的（同一个 class 对象）。重复项对 ``except`` 无影响，只是脏。
            if isinstance(exc, type) and issubclass(exc, BaseException) and exc not in errs:
                errs.append(exc)
    return tuple(errs)


TRANSPORT_ERRORS = transport_errors()


class LLMConfig:
    """从 models.yaml 加载的模型配置"""
    def __init__(self, config_path: str = "config/models.yaml", model_name: str | None = None):
        with open(config_path) as f:
            data = yaml.safe_load(f)
        self.default_model = model_name or data["default_model"]
        model_cfg = data["models"][self.default_model]
        self.api_type = model_cfg["api_type"]
        self.model = model_cfg["model"]
        self.api_key_env = model_cfg["api_key_env"]
        self.api_key = os.getenv(self.api_key_env)
        self.max_tokens = model_cfg.get("max_tokens", 4096)
        self.temperature = model_cfg.get("temperature", 0.3)
        self.base_url = model_cfg.get("base_url", None)
        # 超时必须是显式的。openai SDK 的默认值是 ``read=600`` 且 ``max_retries=2``，
        # 即**单次 chat() 最坏 30 分钟**才抛错；不设的话一次卡住的请求会把整条
        # 流水线（乃至整个测试套件）钉在那里，用户侧只看到"一直在生成"、没有任何
        # 失败信息——实测挂过 21 分钟。300s 是留足余量的值：本仓库里 planner 的
        # 一次完整 3 日 JSON 生成实测约 156s，正常调用不该被它打断，但真卡住时
        # 5 分钟内必然报错。
        #
        # 重试只在**这一层**（SDK 级）做，业务层不再对传输错误重试——见
        # ``TRANSPORT_ERRORS`` 与 plan_agent：重试注定超时的请求只是把等待乘以次数。
        self.timeout = float(model_cfg.get("timeout", 300))
        self.max_retries = int(model_cfg.get("max_retries", 1))
        if not self.api_key:
            raise ValueError(f"环境变量 {self.api_key_env} 未设置")


class LLM:
    """统一 LLM 接口"""

    def __init__(self, config_path: str = "config/models.yaml", model_name: str | None = None,
                 disable_thinking: bool = False):
        self.cfg = LLMConfig(config_path, model_name)
        self.disable_thinking = disable_thinking
        # Some OpenAI-compatible providers reject stream_options. This flag is
        # per LLM instance and is set only after that provider demonstrates the
        # rejection, so subsequent streams do not pay for the failed attempt.
        self._stream_usage_supported = True

    def _temperature_kwargs(self) -> dict[str, float]:
        """Only send temperature when the provider/model supports it.

        Kimi K3 rejects requests that explicitly set most temperature values.
        An explicit ``null`` in models.yaml therefore means "omit the field",
        not "send null" and not "silently restore the old default".
        """
        if self.cfg.temperature is None:
            return {}
        return {"temperature": float(self.cfg.temperature)}

    def _thinking_disabled(self, value: bool | None) -> bool:
        return bool(getattr(self, "disable_thinking", False)) if value is None else value

    def _thinking_kwargs(self, value: bool | None) -> dict[str, dict]:
        if not self._thinking_disabled(value):
            return {}
        return {"extra_body": {"enable_thinking": False}}

    async def chat_messages(self, messages: list[dict], tools: list[dict] | None = None,
                            stream: bool = False, disable_thinking: bool | None = None,
                            on_delta: Callable[[str], Awaitable[None] | None] | None = None,
                            response_format: dict | None = None) -> LLMResponse:
        """OpenAI-compatible chat completion over a full message list.

        With ``stream=True`` text deltas are forwarded to ``on_delta`` as they
        arrive, and ``tool_calls`` deltas (which the API splits across chunks by
        ``index``: id and name once, arguments in fragments) are aggregated into
        complete ``ToolCall`` objects. ``disable_thinking`` sends
        ``enable_thinking: False`` — thinking tokens otherwise eat the output
        budget on DashScope models (see memory: planner thinking starves output).
        """
        if self.cfg.api_type not in ("openai", "openai_compatible"):
            raise ValueError(f"工具调用暂不支持 api_type: {self.cfg.api_type}")
        client = self._openai_client()
        kwargs = dict(model=self.cfg.model, messages=messages,
                      max_tokens=self.cfg.max_tokens, stream=stream)
        kwargs.update(self._temperature_kwargs())
        if tools:
            kwargs["tools"] = tools
        if self._thinking_disabled(disable_thinking):
            kwargs["extra_body"] = {
                **(kwargs.get("extra_body") or {}),
                "enable_thinking": False,
            }
        if response_format is not None:
            kwargs["response_format"] = response_format
        started = time.perf_counter()
        usage = None
        status = "OK"
        try:
            response = await self._openai_create(client, kwargs, stream=stream)
            if not stream:
                msg = response.choices[0].message
                usage = self._response_usage(response)
                return LLMResponse(
                    content=msg.content,
                    tool_calls=[ToolCall(
                        id=tc.id, name=tc.function.name, arguments=tc.function.arguments)
                        for tc in (msg.tool_calls or [])] or None,
                    **self._usage_kwargs(usage),
                )
            contents: list[str] = []
            calls: dict[int, dict] = {}
            async for chunk in response:
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    usage = chunk_usage
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    contents.append(delta.content)
                    if on_delta is not None:
                        maybe = on_delta(delta.content)
                        if inspect.isawaitable(maybe):
                            await maybe
                for tc in (delta.tool_calls or []):
                    item = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id: item["id"] = tc.id
                    if tc.function:
                        if tc.function.name: item["name"] += tc.function.name
                        if tc.function.arguments: item["arguments"] += tc.function.arguments
            return LLMResponse(
                content="".join(contents) or None,
                tool_calls=[ToolCall(**calls[i]) for i in sorted(calls)] or None,
                **self._usage_kwargs(usage),
            )
        except BaseException:
            status = "ERROR"
            raise
        finally:
            self._record_llm(
                started, usage, status=status, messages=messages, tools=tools,
            )

    def _openai_client(self):
        """构造 OpenAI 兼容 client。

        三个调用点（chat / chat_with_tools / chat_stream）**共用**此处，避免哪一处
        漏传 timeout 就又变回"无限等待"——这正是本次修复前的状态：三处各自
        ``AsyncOpenAI(...)``，没有一处设置超时。
        """
        from openai import AsyncOpenAI
        kwargs = {
            "api_key": self.cfg.api_key,
            "timeout": self.cfg.timeout,
            "max_retries": self.cfg.max_retries,
        }
        if self.cfg.base_url:
            kwargs["base_url"] = self.cfg.base_url
        return AsyncOpenAI(**kwargs)

    async def chat(self, system: str, user: str,
                   disable_thinking: bool | None = None) -> str:
        if self.cfg.api_type == "anthropic":
            return await self._call_anthropic(system, user, disable_thinking=disable_thinking)
        elif self.cfg.api_type in ("openai", "openai_compatible"):
            return await self._call_openai(system, user, disable_thinking=disable_thinking)
        else:
            raise ValueError(f"不支持的 api_type: {self.cfg.api_type}")

    async def chat_json(self, system: str, user: str,
                        disable_thinking: bool | None = None) -> str:
        """要**长文本**（如完整行程 JSON）时用这个，语义上等价于 ``chat``。

        为什么需要它：非流式请求在长生成上会被中途掐断。实测同一 prompt、
        `max_tokens=8192`、`max_retries=0`：

        | 方式 | 成功 | 失败耗时 |
        |---|---|---|
        | 非流式 `chat` | **2/6** | 165–188s（均在成功耗时区间内） |
        | 流式 `chat_stream` | **3/3** | — |

        关键在于**失败与成功的耗时几乎一样**（约 180s）——所以不是超时，
        而是**长时间无字节流动的连接被中途丢弃**。流式让数据持续流动，
        因而稳定。这不是"优化"，是能不能出结果的区别：实测前端因此
        反复拿不到行程。

        因此长生成一律走流式再拼回完整文本；`temperature`/`max_tokens`
        等参数与非流式一致，对调用方来说只是"同样的调用更可靠"。
        """
        if self.cfg.api_type not in ("openai", "openai_compatible"):
            # 其它 provider 没有实测证据说明非流式不可靠，不擅自改变行为。
            if disable_thinking is None:
                return await self.chat(system, user)
            return await self.chat(system, user, disable_thinking=disable_thinking)

        parts: list[str] = []
        stream = (
            self.chat_stream(system, user)
            if disable_thinking is None
            else self.chat_stream(system, user, disable_thinking=disable_thinking)
        )
        async for delta in stream:
            parts.append(delta)
        return "".join(parts)

    async def _call_anthropic(self, system: str, user: str,
                              disable_thinking: bool | None = None) -> str:
        import anthropic
        # 同 openai 分支：不传 timeout 就走 SDK 的 600s 默认值，卡住时无任何反馈。
        client = anthropic.AsyncAnthropic(
            api_key=self.cfg.api_key,
            timeout=self.cfg.timeout,
            max_retries=self.cfg.max_retries,
        )
        kwargs = dict(
            model=self.cfg.model,
            system=system,
            messages=[{"role": "user", "content": user}],
            max_tokens=self.cfg.max_tokens,
        )
        kwargs.update(self._temperature_kwargs())
        started = time.perf_counter()
        usage = None
        status = "OK"
        try:
            response = await client.messages.create(**kwargs)
            usage = getattr(response, "usage", None)
            return response.content[0].text
        except BaseException:
            status = "ERROR"
            raise
        finally:
            self._record_llm(
                started, usage, status=status,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
            )

    async def _call_openai(self, system: str, user: str,
                           disable_thinking: bool | None = None) -> str:
        client = self._openai_client()
        kwargs = dict(
            model=self.cfg.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self.cfg.max_tokens,
        )
        kwargs.update(self._temperature_kwargs())
        kwargs.update(self._thinking_kwargs(disable_thinking))
        started = time.perf_counter()
        usage = None
        status = "OK"
        try:
            response = await client.chat.completions.create(**kwargs)
            usage = self._response_usage(response)
            return response.choices[0].message.content
        except BaseException:
            status = "ERROR"
            raise
        finally:
            self._record_llm(
                started, usage, status=status,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
            )

    async def chat_with_tools(self, system: str, user: str, tools: list[dict] | None = None,
                              disable_thinking: bool | None = None) -> LLMResponse:
        """支持工具调用的对话。返回 LLMResponse，包含 content 或 tool_calls。"""
        # OpenAI 请求参数：tools 会触发原生 JSON 响应
        if self.cfg.api_type not in ("openai", "openai_compatible"):
            raise ValueError(f"工具调用暂不支持 api_type: {self.cfg.api_type}")

        client = self._openai_client()

        create_kwargs = dict(
            model=self.cfg.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self.cfg.max_tokens,
        )
        create_kwargs.update(self._temperature_kwargs())
        create_kwargs.update(self._thinking_kwargs(disable_thinking))
        if tools:
            create_kwargs["tools"] = tools
        started = time.perf_counter()
        usage = None
        status = "OK"
        try:
            response = await client.chat.completions.create(**create_kwargs)
            usage = self._response_usage(response)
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
            return LLMResponse(
                content=msg.content,
                tool_calls=tool_calls,
                **self._usage_kwargs(usage),
            )
        except BaseException:
            status = "ERROR"
            raise
        finally:
            self._record_llm(
                started, usage, status=status,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                tools=tools,
            )

    async def chat_stream(self, system: str, user: str,
                          disable_thinking: bool | None = None) -> AsyncGenerator[str, None]:
        """流式对话，逐块产出文本增量（未开启工具调用）。

        Args:
            system: 系统提示。
            user: 用户消息。

        Yields:
            增量文本片段（content delta）。
        """
        if self.cfg.api_type not in ("openai", "openai_compatible"):
            raise ValueError(f"流式暂不支持 api_type: {self.cfg.api_type}")

        client = self._openai_client()
        kwargs = dict(
            model=self.cfg.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self.cfg.max_tokens,
            stream=True,
        )
        kwargs.update(self._temperature_kwargs())
        kwargs.update(self._thinking_kwargs(disable_thinking))
        started = time.perf_counter()
        usage = None
        status = "OK"
        try:
            stream = await self._openai_create(client, kwargs, stream=True)
            async for chunk in stream:
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    usage = chunk_usage
                delta = chunk.choices[0].delta.content if chunk.choices else None
                if delta:
                    yield delta
        except BaseException:
            status = "ERROR"
            raise
        finally:
            self._record_llm(
                started, usage, status=status,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
            )

    async def _openai_create(self, client: object, kwargs: dict, *, stream: bool):
        """Create an OpenAI request, retrying once only for usage-option rejection."""
        if stream and getattr(self, "_stream_usage_supported", True):
            with_usage = {
                **kwargs,
                "stream_options": {"include_usage": True},
            }
            try:
                return await client.chat.completions.create(**with_usage)
            except Exception as exc:
                if not self._rejects_stream_usage(exc):
                    raise
                self._stream_usage_supported = False
        return await client.chat.completions.create(**kwargs)

    @staticmethod
    def _rejects_stream_usage(exc: BaseException) -> bool:
        status_code = getattr(exc, "status_code", None)
        message = str(exc).casefold()
        marker = any(value in message for value in (
            "stream_options", "include_usage", "unknown parameter",
            "unrecognized parameter", "unsupported parameter", "extra fields",
        ))
        return marker or (
            status_code in (400, 422)
            and any(value in message for value in ("stream", "option", "parameter"))
        )

    def _record_llm(
        self, started: float, usage: object | None, *, status: str = "OK",
        messages: list[dict] | None = None,
        tools: list[dict] | None = None,
    ) -> None:
        trace = get_current_trace()
        if trace is not None:
            breakdown = (
                estimate_prompt_breakdown(messages, tools)
                if messages is not None else None
            )
            trace.record_llm(
                self.cfg.model,
                max(0, int((time.perf_counter() - started) * 1000)),
                usage,
                status,
                purpose=get_current_model_purpose(),
                prompt_breakdown=breakdown,
                estimated_tokens=estimate_prompt_tokens(messages, tools)
                if messages is not None else None,
            )

    @staticmethod
    def _response_usage(response: object) -> object | None:
        return getattr(response, "usage", None)

    @staticmethod
    def _usage_kwargs(usage: object | None) -> dict[str, int | None]:
        if usage is None:
            return {}

        def pick(*names: str):
            for name in names:
                value = (
                    usage.get(name) if isinstance(usage, dict)
                    else getattr(usage, name, None)
                )
                if value is not None:
                    return int(value)
            return None

        prompt = pick("prompt_tokens", "input_tokens")
        completion = pick("completion_tokens", "output_tokens")
        total = pick("total_tokens")
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
        }
