# tests/test_llm.py
import os
from types import SimpleNamespace

import pytest
from src.llm import LLMConfig, LLM


TRIPFLOW_LLM_LIVE_ENV = "TRIPFLOW_LLM_LIVE"
_PLACEHOLDER_API_KEY_VALUES = {
    "test",
    "test-key",
    "dummy",
    "dummy-key",
    "fake",
    "fake-key",
    "placeholder",
    "changeme",
    "change-me",
}
_PLACEHOLDER_API_KEY_PREFIXES = (
    "test-",
    "test_",
    "dummy-",
    "dummy_",
    "fake-",
    "fake_",
    "replace-with-",
    "replace_with_",
    "your-",
    "your_",
    "placeholder-",
    "placeholder_",
)


def _is_placeholder_api_key(value: str | None) -> bool:
    normalized = (value or "").strip().lower()
    return (
        not normalized
        or normalized in _PLACEHOLDER_API_KEY_VALUES
        or normalized.startswith(_PLACEHOLDER_API_KEY_PREFIXES)
        or "dummy" in normalized
        or "replace-with-" in normalized
    )


def test_llm_config_loads():
    api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    if not api_key:
        pytest.skip("未配置 API Key，跳过配置加载测试")
    cfg = LLMConfig("config/models.yaml")
    assert cfg.default_model in ("claude", "qwen", "openai")
    assert cfg.api_key is not None or cfg.api_key_env


@pytest.mark.asyncio
async def test_llm_chat_returns_string():
    """显式开启且默认模型 Key 有效时才访问真实模型。"""
    if os.getenv(TRIPFLOW_LLM_LIVE_ENV) != "1":
        pytest.skip(
            f"live LLM test disabled; set {TRIPFLOW_LLM_LIVE_ENV}=1 "
            "and the default model API key to run it"
        )
    try:
        cfg = LLMConfig("config/models.yaml")
    except ValueError as exc:
        if str(exc).startswith("环境变量 ") and str(exc).endswith("未设置"):
            pytest.skip(str(exc))
        raise
    api_key = (os.getenv(cfg.api_key_env) or "").strip()
    if _is_placeholder_api_key(api_key):
        pytest.skip(
            f"{cfg.api_key_env} is empty or a placeholder; "
            "set a valid key to run the live LLM test"
        )
    llm = LLM("config/models.yaml")
    result = await llm.chat("你是一个助手", "请回复'hello'")
    assert isinstance(result, str)
    assert len(result) > 0

# ---------------------------------------------------------------------------
# 超时：不要再让一次卡住的请求把整条流水线钉死
# ---------------------------------------------------------------------------

def test_llm_config_has_explicit_timeout():
    """超时必须显式配置。

    这是回归测试：修复前三个调用点都写 ``AsyncOpenAI(api_key=..., base_url=...)``，
    于是走 SDK 默认的 ``read=600`` 且 ``max_retries=2``——**单次 chat() 最坏 30
    分钟**才抛错。实测 planner 请求挂过 21 分钟，用户侧只看到"一直在生成"。
    """
    if not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 API Key，跳过配置加载测试")
    cfg = LLMConfig("config/models.yaml")
    assert cfg.timeout > 0
    # 上限要显著低于 SDK 默认的 600，否则等于没设
    assert cfg.timeout <= 600, f"timeout={cfg.timeout} 过大，起不到兜底作用"
    assert cfg.max_retries >= 0


def test_kimi_models_omit_unsupported_temperature():
    if not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 API Key，跳过配置加载测试")
    for model_name in ("qwen", "qwen-fast"):
        cfg = LLMConfig("config/models.yaml", model_name)
        if not cfg.model.startswith("kimi"):
            pytest.skip(f"{model_name} configured model is not Kimi: {cfg.model}")
        assert cfg.temperature is None


def test_openai_client_carries_timeout():
    """client 真的带上了 timeout/retries。

    只断言 config 不够：修复前的 bug 正是 config 根本没这两项、而三个调用点
    各自 new 了一个裸 client。这里直接看 client 属性。
    """
    if not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 API Key，跳过")
    llm = LLM("config/models.yaml")
    client = llm._openai_client()
    assert client.timeout == llm.cfg.timeout
    assert client.max_retries == llm.cfg.max_retries


@pytest.mark.asyncio
async def test_every_openai_call_path_omits_temperature_when_null():
    """Kimi K3 compatibility must hold for every request path.

    The original failure came from the main agent's streaming
    ``chat_messages`` call. The resolver and legacy planner use other methods,
    so checking only one call site would let the same HTTP 400 return later.
    """
    if not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 API Key，跳过")

    llm = LLM("config/models.yaml")
    calls = []

    class _Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("stream"):
                async def stream():
                    yield SimpleNamespace(choices=[SimpleNamespace(
                        delta=SimpleNamespace(content="ok", tool_calls=None),
                    )])
                return stream()
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content="ok", tool_calls=None,
            ))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    llm._openai_client = lambda: client

    await llm.chat("system", "user")
    await llm.chat_with_tools("system", "user")
    await llm.chat_messages([{"role": "user", "content": "user"}])
    assert "".join([part async for part in llm.chat_stream("system", "user")]) == "ok"

    assert len(calls) == 4
    assert all("temperature" not in call for call in calls)


def test_transport_errors_cover_both_sdks():
    """传输层异常白名单要真的包含超时/连接错，且两个 SDK 都覆盖到。"""
    from src.llm import TRANSPORT_ERRORS
    names = {e.__name__ for e in TRANSPORT_ERRORS}
    assert "APITimeoutError" in names, "超时异常必须被识别，否则又会被当成 JSON 格式错误去重试"
    assert "APIConnectionError" in names
    assert len(TRANSPORT_ERRORS) == len(set(TRANSPORT_ERRORS)), "不应有重复项"
    # 至少覆盖 openai（本仓库的 openai_compatible 路径）
    assert any(e.__module__.startswith("openai") for e in TRANSPORT_ERRORS)


@pytest.mark.asyncio
async def test_chat_json_concatenates_stream_deltas(monkeypatch):
    """`chat_json` 必须走流式并把增量拼成完整文本。

    为什么这个行为重要：非流式长生成会被中途掐断。同 prompt、max_tokens=8192、
    max_retries=0 实测**非流式 2/6 成功、流式 3/3 成功**，且失败与成功耗时几乎
    相同（约 180s）——不是超时，是"长时间无字节流动的连接被丢弃"。planner 是
    全流程唯一的长文本生成点，必须走流式。
    """
    if not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 API Key，跳过")

    from src.llm import LLM

    llm = LLM("config/models.yaml")
    used_stream = {"n": 0}

    async def _fake_stream(system, user):
        used_stream["n"] += 1
        for part in ("{'a': ", "1, 'b': ", "'二'}"):
            yield part

    async def _fake_chat(system, user):
        raise AssertionError("chat_json 不应回退到非流式（长生成会被掐断）")

    monkeypatch.setattr(llm, "chat_stream", _fake_stream)
    monkeypatch.setattr(llm, "chat", _fake_chat)

    out = await llm.chat_json("sys", "user")
    assert out == "{'a': 1, 'b': '二'}", f"增量未正确拼接: {out!r}"
    assert used_stream["n"] == 1


@pytest.mark.asyncio
async def test_planner_prefers_chat_json(monkeypatch):
    """plan_agent 必须**优先**调用 `chat_json`（流式）。

    锁住"长生成走流式"这个决定：若有人改回只用 `llm.chat`，长行程又会随机失败。
    """
    from src.agent.planner import plan_agent as mod
    from src.models import ParsedConstraint

    called = {"json": 0, "plain": 0}

    class _LLM:
        async def chat_json(self, system, user):
            called["json"] += 1
            return '{"title":"T","total_cost_estimate":0,"days":[]}'

        async def chat(self, system, user):
            called["plain"] += 1
            return '{"title":"T","total_cost_estimate":0,"days":[]}'

    parsed = ParsedConstraint(dest="东京", days=3, budget_cny=5000, interests=[])
    await mod.plan_agent(_LLM(), parsed, {}, [])
    assert called["json"] == 1, "planner 没有走 chat_json"
    assert called["plain"] == 0, "planner 回退到了非流式 chat"


@pytest.mark.asyncio
async def test_planner_falls_back_when_chat_json_absent(monkeypatch):
    """实现方没有 `chat_json` 时，planner 必须退回 `chat` 而不是崩掉。

    `llm` 是协议而非具体类：评估框架的计时包装（`evals/harness/runner.py` 的
    `_TimedLLM`）与测试替身只实现 `chat`。加这个兜底是因为**首次改动真的把它们
    全打挂了**（17 项测试失败，报 `'_TimedLLM' object has no attribute
    'chat_json'`）——接口新增能力时不能要求所有既有实现方同时升级。
    """
    from src.agent.planner import plan_agent as mod
    from src.models import ParsedConstraint

    used = {"plain": 0}

    class _LegacyLLM:
        """只实现 chat —— 代表评估框架与测试替身。"""
        async def chat(self, system, user):
            used["plain"] += 1
            return '{"title":"T","total_cost_estimate":0,"days":[]}'

    parsed = ParsedConstraint(dest="东京", days=3, budget_cny=5000, interests=[])
    itin = await mod.plan_agent(_LegacyLLM(), parsed, {}, [])
    assert used["plain"] == 1, "没有回退到 chat"
    assert itin.title == "T"
