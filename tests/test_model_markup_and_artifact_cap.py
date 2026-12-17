"""Sanitizer, forced-final plain text, and per-turn artifact read cap."""

from __future__ import annotations

import copy

import pytest

from src.agent import events as ev
from src.agent.loop import AgentConfig, AgentRunner, sanitize_model_text
from src.agent.transcript import TurnRecorder
from src.llm import LLMResponse, ToolCall
from src.plugin_host.outcome import ToolOutcome, ToolStatus
from tests.agent_fakes import ScriptedLLM, call
from tests.test_agent_host import FakeHost


def test_sanitizer_removes_deepseek_tool_markup():
    nested = (
        '<｜DSML｜ calls><｜DSML｜ invoke name="artifact_get">'
        '<｜DSML｜ parameter name="id" string="true">a1</｜DSML｜ parameter>'
        "</｜DSML｜ invoke></｜DSML｜ calls>"
    )
    ascii_markup = (
        '<|DSML| invoke name="artifact_get">'
        "<|DSML| parameter>a1</|DSML| parameter>"
        "</|DSML| invoke>"
    )

    assert sanitize_model_text(f"正常回答{nested}") == "正常回答"
    assert sanitize_model_text(f"前文{nested}后文") == "前文后文"
    assert sanitize_model_text(f"前文{ascii_markup}") == "前文"
    assert sanitize_model_text("前文<｜DSML｜ invoke>没有闭合") == "前文"
    assert sanitize_model_text("价格 <| 1000。") == "价格 <| 1000。"
    assert sanitize_model_text("a<|b") == "a<|b"
    assert sanitize_model_text("<|tool_call>{}</|tool_call>") == ""
    assert sanitize_model_text("<|begin_of_sentence|>") == ""
    assert sanitize_model_text("普通 < 文本") == "普通 < 文本"
    assert sanitize_model_text(
        "需要先确认出发日期。\n\n<system_warning>提示：不得使用默认日期。</system_warning>"
    ) == "需要先确认出发日期。"
    assert sanitize_model_text(
        "前文<SYSTEM_WARNING>提示<system_warning>后续"
    ) == "前文"


@pytest.mark.asyncio
async def test_third_artifact_get_in_turn_returns_ok_note():
    reads: list[str] = []

    async def getter(_user_id: str, _conversation_id: str, artifact_id: str):
        reads.append(artifact_id)
        return {
            "id": artifact_id,
            "renderer": "itinerary",
            "title": "北京行程卡",
            "data": {"markdown": "4天行程"},
            "provenance": {"plugin": "trip_planner"},
            "stale": False,
        }

    llm = ScriptedLLM([
        call("artifact_get", {"id": "card-1"}, "read-1"),
        call("artifact_get", {"id": "card-1"}, "read-2"),
        call("artifact_get", {"id": "card-1"}, "read-3"),
        "完成",
    ])
    runner = AgentRunner(
        llm,
        FakeHost(n_tools=0),
        AgentConfig(max_steps=4),
        artifact_getter=getter,
    )
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "看卡片"}],
            recorder,
            context={
                "user_id": "u",
                "conversation_id": "c",
                "artifact_context": "artifact_id=card-1",
            },
        )
    ]

    assert reads == ["card-1", "card-1"]
    tool_messages = {
        message["tool_call_id"]: message["content"]
        for message in llm.calls[3]["messages"]
        if message.get("role") == "tool"
    }
    assert "4天行程" in tool_messages["read-1"]
    assert "4天行程" in tool_messages["read-2"]
    assert tool_messages["read-3"] == (
        "[OK] 这张卡片本轮已经读取过两次，请直接依据已有内容回答，不要再读取。"
    )
    assert [
        data["status"] for event, data in events if event == ev.TOOL_RESULT
    ] == ["OK", "OK", "OK"]
    assert events[-1] == (ev.DONE, {"reason": "completed"})


class _ChunkedMarkupModel:
    def __init__(self, chunks: list[str]):
        self.chunks = chunks
        self.calls: list[dict] = []

    async def chat_messages(
        self, messages, tools=None, stream=False, disable_thinking=False,
        on_delta=None, response_format=None,
    ):
        self.calls.append({
            "messages": copy.deepcopy(messages),
            "tools": tools,
        })
        if len(self.calls) == 1:
            return LLMResponse(tool_calls=[
                ToolCall(id="c1", name="p__t0", arguments="{}"),
            ])
        for chunk in self.chunks:
            if on_delta is not None:
                await on_delta(chunk)
        return LLMResponse(content="".join(self.chunks))


@pytest.mark.asyncio
async def test_forced_final_markup_is_removed_before_streaming_and_recording():
    model = _ChunkedMarkupModel([
        "先给你结论。",
        "<",
        '｜DSML｜ calls> <｜DSML｜ invoke name="artifact_get">',
        ' <｜DSML｜ parameter name="id" string="true">a1</｜DSML｜ parameter>',
        " </｜DSML｜ invoke> </｜DSML｜ calls>",
    ])
    host = FakeHost({
        "p__t0": ToolOutcome(
            ToolStatus.OK, "[OK] 结果", extra={"summary": "结果"},
        ),
    }, n_tools=1)
    recorder = TurnRecorder()
    events = [
        item async for item in AgentRunner(
            model, host, AgentConfig(max_steps=1),
        ).run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "排行程"}],
            recorder,
        )
    ]

    assert model.calls[1]["tools"] is None
    forced_prompt = "本轮已不能再调用工具。请直接用自然语言回答用户，不要输出任何工具调用标记。"
    assert model.calls[1]["messages"][-1] == {
        "role": "system", "content": forced_prompt,
    }
    assert all(
        forced_prompt not in str(message.get("content") or "")
        for message in model.calls[0]["messages"]
    )
    deltas = "".join(
        data["delta"] for event, data in events if event == ev.TEXT_DELTA
    )
    assert deltas == "先给你结论。"
    assert "DSML" not in deltas and "<｜" not in deltas and "<|" not in deltas
    assert recorder.rows[-1]["content"] == "先给你结论。"
    assert all(
        "DSML" not in str(row.get("content") or "")
        and forced_prompt not in str(row.get("content") or "")
        for row in recorder.rows
    )
    assert events[-1] == (ev.DONE, {"reason": "max_steps"})


@pytest.mark.asyncio
async def test_empty_sanitized_forced_final_uses_fallback_text():
    model = _ChunkedMarkupModel([
        "<｜DSML｜ calls>",
        "<｜DSML｜ invoke>",
        "a1</｜DSML｜ invoke></｜DSML｜ calls>",
    ])
    host = FakeHost({
        "p__t0": ToolOutcome(
            ToolStatus.OK, "[OK] 结果", extra={"summary": "结果"},
        ),
    }, n_tools=1)
    recorder = TurnRecorder()
    events = [
        item async for item in AgentRunner(
            model, host, AgentConfig(max_steps=1),
        ).run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "排行程"}],
            recorder,
        )
    ]

    fallback = "本轮已达到步骤上限，未能整理出完整回答。"
    deltas = "".join(
        data["delta"] for event, data in events if event == ev.TEXT_DELTA
    )
    assert deltas == fallback
    assert recorder.rows[-1]["content"] == fallback
    assert events[-1] == (ev.DONE, {"reason": "max_steps"})


@pytest.mark.asyncio
async def test_ordinary_ascii_pipe_text_keeps_streaming():
    model = _ChunkedMarkupModel([
        "价格 <|",
        " 1000。",
        " a<|b",
    ])
    host = FakeHost({
        "p__t0": ToolOutcome(
            ToolStatus.OK, "[OK] 结果", extra={"summary": "结果"},
        ),
    }, n_tools=1)
    recorder = TurnRecorder()
    events = [
        item async for item in AgentRunner(
            model, host, AgentConfig(max_steps=1),
        ).run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "价格"}],
            recorder,
        )
    ]

    expected = "价格 <| 1000。 a<|b"
    deltas = "".join(
        data["delta"] for event, data in events if event == ev.TEXT_DELTA
    )
    assert deltas == expected
    assert recorder.rows[-1]["content"] == expected
    assert events[-1] == (ev.DONE, {"reason": "max_steps"})
