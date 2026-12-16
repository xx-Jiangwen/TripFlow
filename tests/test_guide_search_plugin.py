"""Built-in guide-search plugin integration through the real plugin host."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.agent import events as ev
from src.knowledge.paths import xhs_available
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.transcript import TurnRecorder
from src.llm import LLMResponse, ToolCall
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, call

TOOL = "guide_search__search_guides"
OTHER_TOOL = "utility__lookup"
requires_snapshot = pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)


class _GuideHost:
    def __init__(
        self,
        *,
        mounted: bool = True,
        status: ToolStatus = ToolStatus.OK,
        extra_tool: bool = False,
        other_status: ToolStatus = ToolStatus.OK,
    ):
        self.mounted = mounted
        self.status = status
        self.extra_tool = extra_tool
        self.other_status = other_status
        self.calls: list[tuple[str, dict]] = []
        self.entry_obj = SimpleNamespace(
            name=TOOL,
            plugin="guide-search",
            display_name="攻略搜索",
            spec=SimpleNamespace(idempotent=False),
        )
        self.other_entry = SimpleNamespace(
            name=OTHER_TOOL,
            plugin="utility",
            display_name="其他工具",
            spec=SimpleNamespace(idempotent=False),
        )

    async def tools_for_async(self, mount, user_id=None):
        if not self.mounted or mount not in ("main", "research"):
            return []
        return [self.entry_obj, *([self.other_entry] if self.extra_tool else [])]

    def entry(self, name):
        if name == TOOL:
            return self.entry_obj
        if name == OTHER_TOOL and self.extra_tool:
            return self.other_entry
        return None

    async def call(self, name, args, **kwargs):
        self.calls.append((name, args))
        if name == OTHER_TOOL:
            if self.other_status is ToolStatus.EMPTY:
                return failure(ToolStatus.EMPTY, "其他工具没有结果", code="no_results")
            return ToolOutcome(
                ToolStatus.OK,
                "其他工具结果",
                duration_ms=1,
                extra={"summary": "其他工具完成"},
            )
        if self.status is ToolStatus.EMPTY:
            return failure(ToolStatus.EMPTY, "成都暂无采集攻略", code="no_results")
        if self.status is ToolStatus.ERROR:
            return failure(ToolStatus.ERROR, "攻略来源暂不可用", code="search_unavailable")
        artifact_id = kwargs.get("artifact_id") or "guide-artifact"
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] 成都攻略 [artifact:{artifact_id}]",
            artifact=Artifact(
                id=artifact_id,
                renderer="markdown",
                title="成都攻略",
                data={"markdown": "成都攻略正文"},
                provenance={"plugin": "guide-search", "tool": "search_guides"},
            ),
            duration_ms=1,
            extra={"summary": "找到成都攻略"},
        )


async def _run_agent(
    host, llm, text, *, mount="main", agent_name="main", context=None,
    include_user_text=True, message_text=None,
):
    runner = AgentRunner(llm, host, AgentConfig(max_steps=1), mount=mount)
    recorder = TurnRecorder()
    run_context = {**({"user_text": text} if include_user_text else {}), **(context or {})}
    events = [
        item async for item in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": message_text or text},
            ],
            recorder,
            context=run_context,
            agent_name=agent_name,
        )
    ]
    return events, recorder


@pytest.mark.asyncio
async def test_registry_mounts_guide_search_for_main_and_research_only():
    registry = await PluginRegistry().load()

    assert registry.load_errors == {}
    assert TOOL in {tool.name for tool in registry.tools_for("main")}
    assert TOOL in {tool.name for tool in registry.tools_for("research")}
    assert TOOL not in {tool.name for tool in registry.tools_for("transport")}


@pytest.mark.asyncio
@requires_snapshot
async def test_host_returns_markdown_artifact_for_chengdu():
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount="main")

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "markdown"
    assert outcome.artifact.data["markdown"]
    assert len(outcome.artifact.data["guides"]) == 5
    assert outcome.artifact.provenance["demo"] is False


@pytest.mark.asyncio
@requires_snapshot
@pytest.mark.parametrize("city", ["东京", "火星"])
async def test_host_reports_empty_for_no_notes_or_unknown_city(city):
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": city}, mount="research")

    assert outcome.status is ToolStatus.EMPTY
    assert outcome.artifact is None


@pytest.mark.asyncio
async def test_missing_snapshot_is_error_not_empty(monkeypatch, tmp_path):
    host = PluginHost(await PluginRegistry().load())
    monkeypatch.setenv("TRIPFLOW_XHS_DIR", str(tmp_path / "missing"))

    outcome = await host.call(TOOL, {"city": "成都"}, mount="main")

    assert outcome.status is ToolStatus.ERROR
    assert outcome.status is not ToolStatus.EMPTY


@pytest.mark.asyncio
@requires_snapshot
async def test_host_denies_guide_search_from_transport_mount():
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount="transport")

    assert outcome.status is ToolStatus.DENIED


@pytest.mark.asyncio
async def test_guide_prefetch_runs_before_a_tool_free_model_answer():
    host = _GuideHost()
    llm = ScriptedLLM(["根据成都攻略回答。"])

    events, recorder = await _run_agent(
        host, llm, "我没去过成都，介绍一下成都", message_text="改写过的问题",
    )

    assert host.calls == [(TOOL, {"city": "成都"})]
    assert len(llm.calls) == 1
    tool_call = next(data for name, data in events if name == ev.TOOL_CALL)
    assert tool_call["tool"] == TOOL
    assert tool_call["call_id"].startswith("host_guide_")
    assert [data["id"] for name, data in events if name == ev.ARTIFACT]
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    assert [row["role"] for row in recorder.rows] == ["assistant", "tool", "assistant"]

    sent = llm.calls[0]["messages"]
    assistant = next(
        message for message in reversed(sent)
        if message["role"] == "assistant" and message.get("tool_calls")
    )
    assert assistant["tool_calls"][0]["function"]["name"] == TOOL
    tool_message = sent[-1]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == tool_call["call_id"]
    assert "成都攻略" in tool_message["content"]
    assert "宿主已针对本轮问题预先调用过攻略搜索" in tool_message["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "成都到重庆的高铁怎么坐",
    "帮我订成都的酒店",
    "你好",
])
async def test_non_guide_turn_does_not_prefetch(text):
    host = _GuideHost()
    llm = ScriptedLLM(["普通回答"])

    events, _ = await _run_agent(host, llm, text)

    assert host.calls == []
    assert not any(name in {ev.TOOL_CALL, ev.TOOL_RESULT, ev.ARTIFACT} for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_unmounted_guide_plugin_completes_without_prefetch():
    host = _GuideHost(mounted=False)
    llm = ScriptedLLM(["直接回答"])

    events, _ = await _run_agent(host, llm, "成都怎么玩")

    assert host.calls == []
    assert not any(name == ev.TOOL_CALL for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mount", "agent_name", "include_user_text"),
    [
        ("research", "research", True),
        ("main", "main", False),
    ],
)
async def test_prefetch_is_limited_to_main_turns_with_original_user_text(
    mount, agent_name, include_user_text,
):
    host = _GuideHost()
    llm = ScriptedLLM(["无需预取的回答"])

    events, _ = await _run_agent(
        host,
        llm,
        "成都怎么玩",
        mount=mount,
        agent_name=agent_name,
        include_user_text=include_user_text,
    )

    assert host.calls == []
    assert not any(name == ev.TOOL_CALL for name, _ in events)
    assert len(llm.calls) == 1
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_error_prefetch_still_continues_to_model_answer():
    host = _GuideHost(status=ToolStatus.ERROR)
    llm = ScriptedLLM(["根据攻略结果回答。"])

    events, _ = await _run_agent(host, llm, "成都怎么玩")

    assert len(host.calls) == 1
    assert len(llm.calls) == 1
    result = next(data for name, data in events if name == ev.TOOL_RESULT)
    assert result["status"] == str(ToolStatus.ERROR)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_empty_prefetch_ends_main_turn_without_calling_model():
    host = _GuideHost(status=ToolStatus.EMPTY)
    llm = ScriptedLLM(["模型不应被调用"])

    events, recorder = await _run_agent(host, llm, "介绍一下大阪")

    assert host.calls == [(TOOL, {"city": "大阪"})]
    assert llm.calls == []
    assert [
        data for name, data in events if name == ev.TEXT_DELTA
    ] == [{"agent": "main", "delta": "暂无相关数据"}]
    assert [
        row["content"] for row in recorder.rows
        if row["role"] == "assistant" and row["content"]
    ] == ["暂无相关数据"]
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_model_guide_empty_ends_turn_without_second_llm_call():
    host = _GuideHost(status=ToolStatus.EMPTY)
    llm = ScriptedLLM([
        call(TOOL, {"city": "大阪"}, "model-guide-empty"),
        "模型不应被调用",
    ])

    events, recorder = await _run_agent(host, llm, "帮我处理大阪")

    assert len(llm.calls) == 1
    assert host.calls == [(TOOL, {"city": "大阪"})]
    assert [
        data for name, data in events if name == ev.TEXT_DELTA
    ] == [{"agent": "main", "delta": "暂无相关数据"}]
    assert [
        row["content"] for row in recorder.rows
        if row["role"] == "assistant" and row["content"]
    ] == ["暂无相关数据"]
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_other_tool_in_same_batch_finishes_before_guide_empty_answer():
    host = _GuideHost(extra_tool=True, status=ToolStatus.EMPTY)
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="guide-empty", name=TOOL, arguments='{"city":"大阪"}'),
            ToolCall(id="other-ok", name=OTHER_TOOL, arguments="{}"),
        ]),
        "模型不应被调用",
    ])

    events, recorder = await _run_agent(host, llm, "帮我处理大阪")

    assert len(llm.calls) == 1
    assert {name for name, _ in host.calls} == {TOOL, OTHER_TOOL}
    assert {data["call_id"] for name, data in events if name == ev.TOOL_RESULT} == {
        "guide-empty", "other-ok",
    }
    assert {
        row["tool_calls"]["call_id"] for row in recorder.rows if row["role"] == "tool"
    } == {"guide-empty", "other-ok"}
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_subagent_refuses_different_guide_arguments_after_empty():
    host = _GuideHost(extra_tool=True, status=ToolStatus.EMPTY)
    parent = ScriptedLLM([
        call("delegate_research", {"task": "大阪介绍", "context": {}}, "delegate-guide"),
        "主模型不应被调用",
    ])
    child = ScriptedLLM([
        call(TOOL, {"city": "大阪", "topic": "美食"}, "guide-first"),
        LLMResponse(tool_calls=[
            ToolCall(
                id="guide-again",
                name=TOOL,
                arguments='{"city":"大阪","topic":"景点","top_k":8}',
            ),
            ToolCall(id="other-tool", name=OTHER_TOOL, arguments="{}"),
        ]),
        json.dumps({
            "status": "OK", "summary": "已查询其他工具", "artifacts": [], "issues": [],
        }, ensure_ascii=False),
    ])
    runner = AgentRunner(
        parent,
        host,
        AgentConfig(max_steps=2),
        subagent_llms={"research": child},
    )
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "帮我处理大阪"}],
            recorder,
            context={"user_text": "帮我处理大阪"},
        )
    ]

    assert len(parent.calls) == 1
    assert len(child.calls) == 3
    assert host.calls == [
        (TOOL, {"city": "大阪", "topic": "美食"}),
        (OTHER_TOOL, {}),
    ]
    refused = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "delegate-guide:guide-again"
    )
    assert refused["status"] == str(ToolStatus.EMPTY)
    assert refused["error_code"] == "not_retried"
    assert refused["summary"] == "本轮攻略搜索已确认没有结果，不要再试"
    other = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "delegate-guide:other-tool"
    )
    assert other["status"] == str(ToolStatus.OK)
    child_messages = child.calls[1]["messages"]
    first_empty = next(
        message for message in reversed(child_messages)
        if message["role"] == "tool" and message["tool_call_id"] == "guide-first"
    )
    assert "该城市暂无笔记" in first_empty["content"]
    assert "更换主题或其他参数也不会有结果" in first_empty["content"]
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_other_tool_empty_keeps_existing_retry_behavior():
    host = _GuideHost(extra_tool=True, other_status=ToolStatus.EMPTY)
    llm = ScriptedLLM([
        call(OTHER_TOOL, {"query": "a"}, "other-empty-one"),
        call(OTHER_TOOL, {"query": "b"}, "other-empty-two"),
        "换了参数后继续回答。",
    ])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=3))
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "查普通数据"}],
            recorder,
            context={"user_text": "查普通数据"},
        )
    ]

    assert llm.calls and len(llm.calls) == 3
    assert host.calls == [
        (OTHER_TOOL, {"query": "a"}),
        (OTHER_TOOL, {"query": "b"}),
    ]
    assert all(
        data["status"] == str(ToolStatus.EMPTY)
        for name, data in events if name == ev.TOOL_RESULT
    )
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_repeated_model_guide_call_reuses_prefetch_without_second_card():
    host = _GuideHost()
    llm = ScriptedLLM([
        call(TOOL, {"city": "成都"}, "model-guide-repeat"),
        "复用同一份攻略回答。",
    ])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=2))
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "成都怎么玩"}],
            recorder,
            context={"user_text": "成都怎么玩"},
        )
    ]

    assert host.calls == [(TOOL, {"city": "成都"})]
    assert len([name for name, _ in events if name == ev.ARTIFACT]) == 1
    assert len([name for name, _ in events if name == ev.TOOL_CALL]) == 2
    assert events[-1] == (ev.DONE, {"reason": "completed"})
