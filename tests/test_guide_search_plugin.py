"""Built-in guide-search plugin integration through the real plugin host."""

from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from src.agent import events as ev
from src.agent.guide_intent import guide_queries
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
POI_TOOL = "poi_search__search_pois"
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
        statuses: dict[str, ToolStatus] | None = None,
        extra_tool: bool = False,
        other_status: ToolStatus = ToolStatus.OK,
        delay: float = 0,
    ):
        self.mounted = mounted
        self.status = status
        self.statuses = statuses or {}
        self.extra_tool = extra_tool
        self.other_status = other_status
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls: list[tuple[str, dict]] = []
        self.entry_obj = SimpleNamespace(
            name=TOOL,
            plugin="guide-search",
            display_name="攻略搜索",
            spec=SimpleNamespace(idempotent=False),
            openai_schema=lambda: {
                "type": "function",
                "function": {
                    "name": TOOL,
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        )
        self.other_entry = SimpleNamespace(
            name=OTHER_TOOL,
            plugin="utility",
            display_name="其他工具",
            spec=SimpleNamespace(idempotent=False),
            openai_schema=lambda: {
                "type": "function",
                "function": {
                    "name": OTHER_TOOL,
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        )

    async def tools_for_async(self, mount, user_id=None):
        if not self.mounted or mount != "research":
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
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        if name == OTHER_TOOL:
            if self.other_status is ToolStatus.EMPTY:
                return failure(ToolStatus.EMPTY, "其他工具没有结果", code="no_results")
            if self.other_status is ToolStatus.ERROR:
                return failure(ToolStatus.ERROR, "其他工具来源失败", code="upstream_error")
            return ToolOutcome(
                ToolStatus.OK,
                "其他工具结果",
                duration_ms=1,
                extra={"summary": "其他工具完成"},
            )
        city = str(args.get("city") or "成都")
        status = self.statuses.get(city, self.status)
        if status is ToolStatus.EMPTY:
            return failure(ToolStatus.EMPTY, f"{city}暂无采集攻略", code="no_results")
        if status is ToolStatus.ERROR:
            return failure(ToolStatus.ERROR, "攻略来源暂不可用", code="search_unavailable")
        artifact_id = kwargs.get("artifact_id") or "guide-artifact"
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] {city}攻略 [artifact:{artifact_id}]",
            artifact=Artifact(
                id=artifact_id,
                renderer="markdown",
                title=f"{city}攻略",
                data={"markdown": f"{city}攻略正文"},
                provenance={"plugin": "guide-search", "tool": "search_guides"},
            ),
            duration_ms=1,
            extra={"summary": f"找到{city}攻略"},
        )


class _ArtifactHost:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.entry_obj = SimpleNamespace(
            name=POI_TOOL,
            plugin="poi-search",
            display_name="景点搜索",
            spec=SimpleNamespace(idempotent=False),
            openai_schema=lambda: {
                "type": "function",
                "function": {
                    "name": POI_TOOL,
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        )

    async def tools_for_async(self, mount, user_id=None):
        return [self.entry_obj] if mount == "research" else []

    def entry(self, name):
        return self.entry_obj if name == POI_TOOL else None

    async def call(self, name, args, **kwargs):
        self.calls.append((name, args))
        return ToolOutcome(
            ToolStatus.OK,
            "[OK] 找到武侯祠 [artifact:poi-card]",
            artifact=Artifact(
                id="poi-card",
                renderer="poi-list",
                title="成都景点",
                data={"pois": [{"name": "武侯祠", "lat": 30.646, "lng": 104.047}]},
                provenance={"plugin": "poi-search", "tool": "search_pois", "demo": False},
            ),
            duration_ms=1,
            extra={"summary": "找到武侯祠"},
        )


async def _run_agent(
    host, llm, text, *, mount="main", agent_name="main", context=None,
    include_user_text=True, message_text=None, include_plan=True, max_steps=1,
):
    runner = AgentRunner(llm, host, AgentConfig(max_steps=max_steps), mount=mount)
    recorder = TurnRecorder()
    run_context = {**({"user_text": text} if include_user_text else {}), **(context or {})}
    if include_plan and "intent" not in run_context:
        run_context["intent"] = {
            "guide_queries": [query.model_dump() for query in guide_queries(text)],
        }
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
async def test_registry_mounts_guide_search_for_research_only():
    registry = await PluginRegistry().load()

    assert registry.load_errors == {}
    assert TOOL not in {tool.name for tool in registry.tools_for("main")}
    assert TOOL in {tool.name for tool in registry.tools_for("research")}
    assert TOOL not in {tool.name for tool in registry.tools_for("transport")}


@pytest.mark.asyncio
@requires_snapshot
async def test_host_returns_markdown_artifact_for_chengdu():
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount="research")

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "markdown"
    assert outcome.artifact.data["markdown"]
    assert len(outcome.artifact.data["guides"]) == 5
    assert outcome.artifact.provenance["demo"] is False


@pytest.mark.asyncio
@requires_snapshot
async def test_host_adds_order_sensitive_content_key_over_returned_notes():
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount="research")

    assert outcome.artifact is not None
    rows = outcome.artifact.data["guides"]
    expected = hashlib.sha256(
        json.dumps(
            [str(row.get("doc_id") or row.get("url") or "") for row in rows],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    assert outcome.artifact.data["content_key"] == expected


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

    outcome = await host.call(TOOL, {"city": "成都"}, mount="research")

    assert outcome.status is ToolStatus.ERROR
    assert outcome.status is not ToolStatus.EMPTY


@pytest.mark.asyncio
@requires_snapshot
@pytest.mark.parametrize("mount", ["main", "transport"])
async def test_host_denies_guide_search_from_unmounted_agents(mount):
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount=mount)

    assert outcome.status is ToolStatus.DENIED


@pytest.mark.asyncio
async def test_main_intent_guide_queries_issue_no_host_guide_call():
    host = _GuideHost()
    llm = ScriptedLLM(["直接回答。"])

    events, recorder = await _run_agent(
        host,
        llm,
        "我没去过成都，介绍一下成都",
        message_text="改写过的问题",
        include_user_text=False,
    )

    assert host.calls == []
    assert len(llm.calls) == 1
    tool_names = {
        tool["function"]["name"] for tool in llm.calls[0]["tools"]
    }
    assert not any(name.startswith("guide_search__") for name in tool_names)
    assert not any(name.startswith("tianyi_travel__") for name in tool_names)
    assert not any(name in {ev.TOOL_CALL, ev.TOOL_RESULT, ev.ARTIFACT} for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    assert [row["role"] for row in recorder.rows] == ["assistant"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "成都到重庆的高铁怎么坐",
    "帮我订成都的酒店",
    "你好",
])
async def test_non_guide_turn_does_not_call_guide_host(text):
    host = _GuideHost()
    llm = ScriptedLLM(["普通回答"])

    events, _ = await _run_agent(host, llm, text)

    assert host.calls == []
    assert not any(name in {ev.TOOL_CALL, ev.TOOL_RESULT, ev.ARTIFACT} for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_unmounted_guide_plugin_completes_without_tool_calls():
    host = _GuideHost(mounted=False)
    llm = ScriptedLLM(["直接回答"])

    events, _ = await _run_agent(
        host, llm, "成都怎么玩", mount="research", agent_name="research",
    )

    assert host.calls == []
    assert not any(name == ev.TOOL_CALL for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mount", "agent_name"),
    [
        ("research", "research"),
        ("main", "main"),
    ],
)
async def test_intent_guide_plan_never_triggers_host_prefetch(mount, agent_name):
    host = _GuideHost()
    llm = ScriptedLLM(["无需预取的回答"])

    events, _ = await _run_agent(
        host,
        llm,
        "成都怎么玩",
        mount=mount,
        agent_name=agent_name,
        include_plan=True,
    )

    assert host.calls == []
    assert not any(name == ev.TOOL_CALL for name, _ in events)
    assert len(llm.calls) == 1
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_research_guide_error_still_continues_to_model_answer():
    host = _GuideHost(status=ToolStatus.ERROR)
    llm = ScriptedLLM([
        call(TOOL, {"city": "成都"}, "guide-error"),
        "结果是成都值得逛逛。",
    ])

    events, _ = await _run_agent(
        host,
        llm,
        "成都怎么玩",
        mount="research",
        agent_name="research",
        include_plan=False,
        max_steps=2,
    )

    assert len(host.calls) == 1
    assert len(llm.calls) == 2
    result = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "guide-error"
    )
    assert result["status"] == str(ToolStatus.ERROR)
    text = "".join(
        data["delta"] for name, data in events if name == ev.TEXT_DELTA
    )
    assert "系统提示" in text and "攻略搜索调用失败" in text
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_research_two_city_guide_calls_run_in_parallel():
    host = _GuideHost(delay=0.05)
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(
                id="guide-chengdu", name=TOOL,
                arguments=json.dumps({"city": "成都"}, ensure_ascii=False),
            ),
            ToolCall(
                id="guide-hangzhou", name=TOOL,
                arguments=json.dumps({"city": "杭州"}, ensure_ascii=False),
            ),
        ]),
        "成都和杭州各有特点。",
    ])

    events, _ = await _run_agent(
        host,
        llm,
        "介绍一下成都和杭州",
        mount="research",
        agent_name="research",
        include_plan=False,
        max_steps=2,
    )

    assert len(llm.calls) == 2
    assert len(host.calls) == 2
    assert host.max_active == 2
    assert {args["city"] for _, args in host.calls} == {"成都", "杭州"}
    artifacts = [data for name, data in events if name == ev.ARTIFACT]
    assert {artifact["title"] for artifact in artifacts} == {"成都攻略", "杭州攻略"}
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_research_mixed_guide_batch_stops_with_partial_report():
    host = _GuideHost(statuses={
        "成都": ToolStatus.OK,
        "东京": ToolStatus.EMPTY,
    })
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(
                id="guide-chengdu", name=TOOL,
                arguments=json.dumps({"city": "成都"}, ensure_ascii=False),
            ),
            ToolCall(
                id="guide-tokyo", name=TOOL,
                arguments=json.dumps({"city": "东京"}, ensure_ascii=False),
            ),
        ]),
        "模型不应被调用",
    ])

    events, recorder = await _run_agent(
        host,
        llm,
        "成都和东京哪个好玩",
        mount="research",
        agent_name="research",
        include_plan=False,
        max_steps=2,
    )

    assert len(llm.calls) == 1
    assert len(host.calls) == 2
    tokyo_row = next(
        row for row in recorder.rows
        if row["role"] == "tool"
        and row["tool_calls"]["args"].get("city") == "东京"
    )
    assert "东京在攻略采集快照中暂无笔记" in tokyo_row["content"]
    assert "更换主题或其他参数也不会有结果" in tokyo_row["content"]
    assert json.loads(recorder.full_text) == {
        "status": "PARTIAL",
        "summary": "攻略搜索没有结果",
        "artifacts": [],
        "issues": [],
    }
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_research_all_empty_guide_batch_stops_without_second_llm():
    host = _GuideHost(statuses={
        "成都": ToolStatus.EMPTY,
        "东京": ToolStatus.EMPTY,
    })
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(
                id="guide-chengdu", name=TOOL,
                arguments=json.dumps({"city": "成都"}, ensure_ascii=False),
            ),
            ToolCall(
                id="guide-tokyo", name=TOOL,
                arguments=json.dumps({"city": "东京"}, ensure_ascii=False),
            ),
        ]),
        "模型不应被调用",
    ])

    events, recorder = await _run_agent(
        host,
        llm,
        "成都和东京哪个好玩",
        mount="research",
        agent_name="research",
        include_plan=False,
        max_steps=2,
    )

    assert len(llm.calls) == 1
    assert len(host.calls) == 2
    assert not any(name == ev.ARTIFACT for name, _ in events)
    assert json.loads(recorder.full_text) == {
        "status": "PARTIAL",
        "summary": "攻略搜索没有结果",
        "artifacts": [],
        "issues": [],
    }
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_research_model_guide_empty_ends_turn_without_second_llm_call():
    host = _GuideHost(status=ToolStatus.EMPTY)
    llm = ScriptedLLM([
        call(TOOL, {"city": "大阪"}, "model-guide-empty"),
        "模型不应被调用",
    ])

    events, recorder = await _run_agent(
        host,
        llm,
        "帮我处理大阪",
        mount="research",
        agent_name="research",
        include_plan=False,
        max_steps=2,
    )

    assert len(llm.calls) == 1
    assert host.calls == [(TOOL, {"city": "大阪"})]
    assert json.loads(recorder.full_text) == {
        "status": "PARTIAL",
        "summary": "攻略搜索没有结果",
        "artifacts": [],
        "issues": [],
    }
    assert not any(name == ev.TEXT_DELTA for name, _ in events)
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_other_tool_in_same_batch_finishes_before_guide_empty_stop():
    host = _GuideHost(extra_tool=True, status=ToolStatus.EMPTY)
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="guide-empty", name=TOOL, arguments='{"city":"大阪"}'),
            ToolCall(id="other-ok", name=OTHER_TOOL, arguments="{}"),
        ]),
        "模型不应被调用",
    ])

    events, recorder = await _run_agent(
        host,
        llm,
        "帮我处理大阪",
        mount="research",
        agent_name="research",
        include_plan=False,
        max_steps=2,
    )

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
async def test_subagent_guide_empty_returns_short_report_without_further_llm():
    host = _GuideHost(status=ToolStatus.EMPTY)
    child = ScriptedLLM([
        call(TOOL, {"city": "大阪"}, "guide-empty-child"),
        "子模型不应被调用",
    ])
    runner = AgentRunner(
        child,
        host,
        AgentConfig(max_steps=2),
        mount="research",
    )
    recorder = TurnRecorder()
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "大阪有什么景点"},
    ]
    events = [
        item async for item in runner.run(
            messages,
            recorder,
            context={"user_text": "大阪有什么景点"},
            agent_name="research",
            emit_done=False,
        )
    ]

    assert len(child.calls) == 1
    assert host.calls == [(TOOL, {"city": "大阪"})]
    assert json.loads(recorder.full_text) == {
        "status": "PARTIAL",
        "summary": "攻略搜索没有结果",
        "artifacts": [],
        "issues": [],
    }
    assert not any(name == ev.TEXT_DELTA for name, _ in events)
    assert events[-1][0] == ev.TOOL_RESULT
    tool_row = next(row for row in recorder.rows if row["role"] == "tool")
    assert "大阪在攻略采集快照中暂无笔记" in tool_row["content"]
    assert "更换主题或其他参数也不会有结果" in tool_row["content"]


@pytest.mark.asyncio
async def test_parent_receives_partial_report_after_subagent_guide_empty():
    host = _GuideHost(status=ToolStatus.EMPTY)
    parent = ScriptedLLM([
        call("delegate_research", {"task": "大阪景点", "context": {}}, "delegate-empty"),
        "大阪这次没有查到可用的攻略。",
    ])
    child = ScriptedLLM([
        call(TOOL, {"city": "大阪", "topic": "景点"}, "child-guide-empty"),
        "子模型不应被调用",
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

    assert len(parent.calls) == 2
    assert len(child.calls) == 1
    assert host.calls == [(TOOL, {"city": "大阪", "topic": "景点"})]
    delegate_result = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "delegate-empty"
    )
    assert delegate_result["status"] == str(ToolStatus.OK)
    assert delegate_result["summary"] == "攻略搜索没有结果"
    assert "大阪这次没有查到可用的攻略。" in "".join(
        data["delta"] for name, data in events if name == ev.TEXT_DELTA
    )
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_other_tool_empty_keeps_existing_retry_behavior():
    host = _GuideHost(extra_tool=True, other_status=ToolStatus.EMPTY)
    llm = ScriptedLLM([
        call(OTHER_TOOL, {"query": "a"}, "other-empty-one"),
        call(OTHER_TOOL, {"query": "b"}, "other-empty-two"),
        "换了参数后继续回答。",
    ])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=3), mount="research")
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
async def test_repeated_research_guide_call_emits_one_card():
    host = _GuideHost()
    llm = ScriptedLLM([
        call(TOOL, {"city": "成都"}, "model-guide-first"),
        call(TOOL, {"city": "成都"}, "model-guide-second"),
        "复用同一份攻略回答。",
    ])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=3), mount="research")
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


@pytest.mark.asyncio
async def test_artifact_get_reads_subagent_card_from_same_turn():
    host = _ArtifactHost()
    parent = ScriptedLLM([
        call(
            "delegate_research",
            {"task": "找成都景点", "context": {}},
            "delegate-artifact-card",
        ),
        LLMResponse(tool_calls=[
            ToolCall(
                id="get-card-valid",
                name="artifact_get",
                arguments='{"id":"poi-card"}',
            ),
            ToolCall(
                id="get-card-missing",
                name="artifact_get",
                arguments='{"id":"missing-card"}',
            ),
        ]),
        "已读取同一轮的卡片。",
    ])
    child = ScriptedLLM([
        call(POI_TOOL, {"city": "成都"}, "child-poi"),
        json.dumps({
            "status": "OK",
            "summary": "找到武侯祠",
            "artifacts": ["poi-card"],
            "issues": [],
        }, ensure_ascii=False),
    ])
    runner = AgentRunner(
        parent,
        host,
        AgentConfig(max_steps=4),
        subagent_llms={"research": child},
    )
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "成都景点"}],
            recorder,
            context={
                "user_id": "artifact-user",
                "conversation_id": "artifact-conversation",
                "artifact_context": "artifact_id=seed-card",
                "user_text": "成都景点",
            },
        )
    ]

    assert len(parent.calls) == 3
    assert len(child.calls) == 2
    assert host.calls == [(POI_TOOL, {"city": "成都"})]
    final_messages = parent.calls[2]["messages"]
    tool_messages = {
        message["tool_call_id"]: message["content"]
        for message in final_messages
        if message["role"] == "tool"
    }
    assert "武侯祠" in tool_messages["get-card-valid"]
    assert "poi-card" in tool_messages["get-card-valid"]
    assert "旧需求" not in tool_messages["get-card-valid"]
    assert "poi-card" in tool_messages["get-card-missing"]
    text = "".join(
        data["delta"] for name, data in events if name == ev.TEXT_DELTA
    )
    assert "系统提示" not in text
    assert "调用失败" not in text
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_subagent_artifact_get_not_found_adds_no_failure_notice():
    host = _ArtifactHost()
    parent = ScriptedLLM([
        call(
            "delegate_research",
            {"task": "读取缺失卡片", "context": {}},
            "delegate-artifact-miss",
        ),
        "最终回答。",
    ])
    child = ScriptedLLM([
        call("artifact_get", {"id": "missing-card"}, "child-artifact-miss"),
        json.dumps({
            "status": "OK",
            "summary": "没有找到该卡片",
            "artifacts": [],
            "issues": [],
        }, ensure_ascii=False),
    ])
    runner = AgentRunner(
        parent,
        host,
        AgentConfig(max_steps=3),
        subagent_llms={"research": child},
    )
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "读取结果"}],
            recorder,
            context={
                "user_id": "artifact-user",
                "conversation_id": "artifact-conversation",
                "artifact_context": "artifact_id=seed-card",
                "user_text": "读取结果",
            },
        )
    ]

    assert len(child.calls) == 2
    assert host.calls == []
    text = "".join(
        data["delta"] for name, data in events if name == ev.TEXT_DELTA
    )
    assert "系统提示" not in text
    assert "调用失败" not in text
    assert "最终回答。" in text
    delegate_result = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "delegate-artifact-miss"
    )
    assert delegate_result["summary"] == "没有找到该卡片"
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_other_tool_error_still_adds_failure_notice():
    host = _GuideHost(extra_tool=True, other_status=ToolStatus.ERROR)
    llm = ScriptedLLM([
        call(OTHER_TOOL, {"query": "x"}, "other-error"),
        "换个方式回答。",
    ])
    runner = AgentRunner(llm, host, AgentConfig(max_steps=2), mount="research")
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "查普通数据"}],
            recorder,
            context={"user_text": "查普通数据"},
        )
    ]

    text = "".join(
        data["delta"] for name, data in events if name == ev.TEXT_DELTA
    )
    assert "系统提示" in text
    assert "其他工具调用失败" in text
    assert host.calls == [(OTHER_TOOL, {"query": "x"})]
