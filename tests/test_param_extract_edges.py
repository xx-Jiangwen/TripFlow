"""param_extract 边界行为测试（M0 fail-closed 契约）。

`ToolCall.arguments` 是模型给的原始字符串，不保证是合法 JSON——这些用例
都是真实 LLM 可能产生的输出。

M0 之前这里有两条缺陷并被 `xfail`/现状固化：
  ① `arguments="null"` → `json.loads` 返回 `None`，`{**acc, **None}` 抛未捕获
     `TypeError`，直接打断整个请求。
  ② `arguments=""` / 非法 JSON → 被降级成空 dict，静默沿用旧参数并判定
     `complete=True`，把提取失败伪装成"参数已完整"。

现在两条都按 fail-closed 处理：不可解析一律 `complete=False` +
`extract_error="unparsable_arguments"`，编排器会走追问分支。
"""

import pytest

from src.agents.param_extract import param_extract
from src.llm import LLMResponse, ToolCall


class _StubLLM:
    """返回指定 arguments 字符串的假 LLM。"""

    def __init__(self, arguments: str):
        self._arguments = arguments

    async def chat_with_tools(self, system, user, tools=None):
        return LLMResponse(
            content=None,
            tool_calls=[ToolCall(id="call_0", name="travel_plan", arguments=self._arguments)],
        )

    async def chat(self, system, user):
        return ""


ACC = {"dest": "成都", "days": 4}


@pytest.mark.asyncio
async def test_valid_arguments_are_merged():
    llm = _StubLLM('{"dest": "成都", "days": 5, "budget_cny": 6000}')
    r = await param_extract(llm, "预算6000", accumulated_params=ACC)
    assert r.complete
    assert r.extract_error is None        # 成功路径不留下错误标记
    assert r.params["days"] == 5          # 新值覆盖旧值
    assert r.params["budget_cny"] == 6000


@pytest.mark.asyncio
async def test_new_values_override_accumulated():
    llm = _StubLLM('{"dest": "大阪"}')
    r = await param_extract(llm, "改去大阪", accumulated_params=ACC)
    assert r.params["dest"] == "大阪"
    assert r.params["days"] == 4          # 未提及的字段保留


@pytest.mark.asyncio
async def test_null_arguments_should_not_crash():
    """LLM 返回 arguments='null' 是常见输出，不应让整个请求崩掉。"""
    llm = _StubLLM("null")
    r = await param_extract(llm, "随便", accumulated_params=ACC)
    assert r.complete is False
    assert r.extract_error == "unparsable_arguments"


@pytest.mark.asyncio
async def test_empty_arguments_fails_closed():
    """空 arguments 必须 fail-closed：不得判定 complete=True。"""
    llm = _StubLLM("")
    r = await param_extract(llm, "随便", accumulated_params=ACC)
    assert r.complete is False
    assert r.extract_error == "unparsable_arguments"
    # 累积参数保留作上下文，但不代表本轮提取成功
    assert r.params == ACC


@pytest.mark.asyncio
async def test_whitespace_arguments_fails_closed():
    """只有空白字符同样不可解析。"""
    llm = _StubLLM("   \n ")
    r = await param_extract(llm, "随便", accumulated_params=ACC)
    assert r.complete is False
    assert r.extract_error == "unparsable_arguments"


@pytest.mark.asyncio
async def test_malformed_json_fails_closed():
    """非法 JSON 必须 fail-closed，而不是静默沿用旧参数。"""
    llm = _StubLLM("{not json")
    r = await param_extract(llm, "随便", accumulated_params=ACC)
    assert r.complete is False
    assert r.extract_error == "unparsable_arguments"
    assert r.params == ACC


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", ["null", "[1, 2]", '"成都"', "42", "true"])
async def test_non_object_arguments_fail_closed(arguments):
    """合法 JSON 但不是对象（null/数组/标量）也不能当参数字典用。"""
    llm = _StubLLM(arguments)
    r = await param_extract(llm, "随便", accumulated_params=ACC)
    assert r.complete is False
    assert r.extract_error == "unparsable_arguments"


@pytest.mark.asyncio
async def test_no_tool_call_is_incomplete():
    """模型未调用工具时不得判定为 complete——这是正确的降级路径。"""
    class _NoTool:
        async def chat_with_tools(self, system, user, tools=None):
            return LLMResponse(content="今天天气不错", tool_calls=None)

        async def chat(self, system, user):
            return ""

    r = await param_extract(_NoTool(), "你好", accumulated_params=ACC)
    assert r.complete is False
    assert r.extract_error == "no_tool_call"
    assert r.params == ACC


@pytest.mark.asyncio
async def test_incomplete_when_dest_or_days_missing():
    """缺少 dest 或 days 时不能判定为完整。"""
    llm = _StubLLM('{"budget_cny": 3000}')
    r = await param_extract(llm, "预算3000", accumulated_params={})
    assert r.complete is False
    assert r.extract_error == "missing_required_fields"
