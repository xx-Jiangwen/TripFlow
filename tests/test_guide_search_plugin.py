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
        return [self.entry_obj] if mount in ("main", "research") else []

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
        host,
        llm,
        "我没去过成都，介绍一下成都",
        message_text="改写过的问题",
        include_user_text=False,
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
    assert "宿主已按本轮问题为每个城市各搜索过一次攻略" in tool_message["content"]
    assert recorder.rows[1]["content"] == tool_message["content"]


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
    ("mount", "agent_name", "include_user_text", "include_plan"),
    [
        ("research", "research", True, True),
        ("main", "main", True, False),
    ],
)
async def test_prefetch_requires_main_turn_and_intent_plan(
    mount, agent_name, include_user_text, include_plan,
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
        include_plan=include_plan,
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
async def test_two_city_plan_runs_in_parallel_and_emits_one_card_per_city():
    host = _GuideHost(delay=0.05)
    llm = ScriptedLLM(["成都和杭州各有特点。"])

    events, _ = await _run_agent(host, llm, "介绍一下成都和杭州")

    assert len(llm.calls) == 1
    assert len(host.calls) == 2
    assert host.max_active == 2
    assert {args["city"] for _, args in host.calls} == {"成都", "杭州"}
    artifacts = [data for name, data in events if name == ev.ARTIFACT]
    assert {artifact["title"] for artifact in artifacts} == {"成都攻略", "杭州攻略"}
    sent = llm.calls[0]["messages"]
    assistant = next(
        message for message in reversed(sent)
        if message["role"] == "assistant" and message.get("tool_calls")
    )
    assert [
        json.loads(call["function"]["arguments"])["city"]
        for call in assistant["tool_calls"]
    ] == ["成都", "杭州"]
    by_id = {
        call["id"]: json.loads(call["function"]["arguments"])["city"]
        for call in assistant["tool_calls"]
    }
    tool_messages = {
        by_id[message["tool_call_id"]]: message["content"]
        for message in sent
        if message["role"] == "tool" and message["tool_call_id"] in by_id
    }
    for content in tool_messages.values():
        assert "宿主已按本轮问题为每个城市各搜索过一次攻略" in content
        assert "只根据这些攻略结果回答" in content
        assert "城市气质、必去景点、美食、适合人群、节奏" in content
        assert "不得用自身知识补全" in content
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_one_empty_city_and_one_ok_city_continues_with_known_gap():
    host = _GuideHost(statuses={
        "成都": ToolStatus.OK,
        "东京": ToolStatus.EMPTY,
    })
    llm = ScriptedLLM(["成都值得逛，东京暂无相关数据。"])

    events, _ = await _run_agent(host, llm, "成都和东京哪个好玩")

    assert len(llm.calls) == 1
    assert len(host.calls) == 2
    artifacts = [data for name, data in events if name == ev.ARTIFACT]
    assert [artifact["title"] for artifact in artifacts] == ["成都攻略"]
    sent = llm.calls[0]["messages"]
    assistant = next(
        message for message in reversed(sent)
        if message["role"] == "assistant" and message.get("tool_calls")
    )
    by_id = {
        call["id"]: json.loads(call["function"]["arguments"])["city"]
        for call in assistant["tool_calls"]
    }
    tool_messages = {
        by_id[message["tool_call_id"]]: message["content"]
        for message in sent
        if message["role"] == "tool" and message["tool_call_id"] in by_id
    }
    assert "成都攻略" in tool_messages["成都"]
    assert "东京在攻略采集快照中暂无笔记" in tool_messages["东京"]
    assert "回答时必须明确说明东京没有相关数据" in tool_messages["东京"]
    assert "城市气质、必去景点、美食、适合人群、节奏" in tool_messages["东京"]
    assert events[-1] == (ev.DONE, {"reason": "completed"})
    assert not any(
        data.get("delta") == "暂无相关数据"
        for name, data in events
        if name == ev.TEXT_DELTA
    )


@pytest.mark.asyncio
async def test_all_empty_city_plan_ends_without_model_call():
    host = _GuideHost(statuses={
        "成都": ToolStatus.EMPTY,
        "东京": ToolStatus.EMPTY,
    })
    llm = ScriptedLLM(["模型不应被调用"])

    events, recorder = await _run_agent(host, llm, "成都和东京哪个好玩")

    assert llm.calls == []
    assert len(host.calls) == 2
    assert not any(name == ev.ARTIFACT for name, _ in events)
    assert [
        data for name, data in events if name == ev.TEXT_DELTA
    ] == [{"agent": "main", "delta": "暂无相关数据"}]
    assert [
        row["content"] for row in recorder.rows
        if row["role"] == "assistant" and row["content"]
    ] == ["暂无相关数据"]
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_later_batch_guide_call_is_refused_after_empty_in_plan():
    host = _GuideHost(statuses={
        "成都": ToolStatus.OK,
        "大阪": ToolStatus.EMPTY,
    })
    llm = ScriptedLLM([
        call(TOOL, {"city": "杭州"}, "later-guide"),
        "根据已有成都攻略回答。",
    ])

    events, _ = await _run_agent(
        host, llm, "介绍一下成都和大阪", max_steps=2,
    )

    assert len(llm.calls) == 2
    assert [args["city"] for _, args in host.calls] == ["成都", "大阪"]
    refused = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "later-guide"
    )
    assert refused["status"] == str(ToolStatus.EMPTY)
    assert refused["error_code"] == "not_retried"
    assert refused["summary"] == "本轮攻略搜索已确认没有结果，不要再试"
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
async def test_parent_ends_with_no_data_after_subagent_guide_empty():
    host = _GuideHost(status=ToolStatus.EMPTY)
    parent = ScriptedLLM([
        call("delegate_research", {"task": "大阪景点", "context": {}}, "delegate-empty"),
        "主模型不应被调用",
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

    assert len(parent.calls) == 1
    assert len(child.calls) == 1
    assert host.calls == [(TOOL, {"city": "大阪", "topic": "景点"})]
    delegate_result = next(
        data for name, data in events
        if name == ev.TOOL_RESULT and data.get("call_id") == "delegate-empty"
    )
    assert delegate_result["status"] == str(ToolStatus.OK)
    assert delegate_result["summary"] == "攻略搜索没有结果"
    assert [
        data for name, data in events if name == ev.TEXT_DELTA
    ] == [{"agent": "main", "delta": "暂无相关数据"}]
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
            context={
                "user_text": "成都怎么玩",
                "intent": {"guide_queries": [{"city": "成都", "topic": None}]},
            },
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
    runner = AgentRunner(llm, host, AgentConfig(max_steps=2))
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
