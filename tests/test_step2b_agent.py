"""Step 2b acceptance: resolver, topic layering, summaries, and artifact_get."""

from __future__ import annotations

import json

import pytest

from src.agent.builtin_tools import artifact_get
from src.agent.intent import RelatedTopic, TurnIntent
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.store import MySQLConversationStore
from src.agent.topics import (
    degraded_index_lines,
    schedule_topic_summary,
    summarize_topic,
    wait_background_summaries,
)
from src.agent.transcript import TurnRecorder, assemble_topic_context
from src.plugin_host.outcome import Artifact
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM


def _row(turn: int, seq: int, role: str, content: str, *, topic: str | None = None,
         tool_calls=None) -> dict:
    return {
        "turn_index": turn, "seq": seq, "role": role, "content": content,
        "topic_id": topic, "tool_calls": tool_calls, "summary": None,
    }


def test_context_layer_order_budget_eviction_and_no_raw_artifact_data():
    rows = [
        _row(1, 0, "user", "东京第一轮", topic="tokyo"),
        _row(1, 1, "assistant", "东京回答一", topic="tokyo"),
        _row(2, 0, "user", "签证问题", topic="visa"),
        _row(2, 1, "assistant", "签证回答", topic="visa"),
        _row(3, 0, "user", "东京第三轮", topic="tokyo"),
        _row(3, 1, "assistant", "东京回答三", topic="tokyo"),
        _row(4, 0, "user", "东京第四轮", topic="tokyo",
             tool_calls={"artifact_id": "a1"}),
        _row(4, 1, "assistant", "[artifact:a1 已展示]", topic="tokyo"),
    ]
    intent = TurnIntent(
        kind="continue", topic_id="tokyo", rewritten="东京第四轮，也看艺术馆",
        related=[RelatedTopic(topic_id="visa", why="入境要求")], source="model",
    )
    assembly = assemble_topic_context(
        rows,
        system_prompt="stable-prefix",
        user_message="也看艺术馆",
        intent=intent,
        current_topic={
            "topic_id": "tokyo", "title": "东京旅行", "status": "active",
            "last_turn_index": 4, "trip_id": "t1",
            "travel_state": {"dest": {"value": "东京", "status": "user_provided"}},
            "block": {"topic_id": "tokyo", "title": "东京旅行", "turn_ranges": [[3, 4]],
                      "decisions": ["选了美术馆路线"], "rejected": [],
                      "open_questions": [], "artifacts": []},
        },
        topics=[
            {"topic_id": "tokyo", "title": "东京旅行", "status": "active",
             "last_turn_index": 4, "trip_id": "t1", "block": None},
            {"topic_id": "visa", "title": "签证问题", "status": "active",
             "last_turn_index": 2, "trip_id": None,
             "block": {"topic_id": "visa", "title": "签证问题", "turn_ranges": [[2, 2]],
                       "decisions": ["准备了申请表"], "rejected": [],
                       "open_questions": [], "artifacts": []}},
        ],
        travel_state={"dest": {"value": "东京", "status": "user_provided"}},
        artifact_cards=[{"id": "a1", "title": "东京结果", "renderer": "poi-list"}],
        budget_tokens=90,
    )
    assert assembly.evicted_current_rows
    assert 1 not in assembly.included_turns and 3 in assembly.included_turns
    serialized = json.dumps(assembly.messages, ensure_ascii=False)
    assert "冲突时以状态为准" in serialized
    assert "准备了申请表" in serialized
    assert "- a1 | 东京结果" in serialized
    assert "也看艺术馆" in serialized and "TurnIntent" in serialized
    assert "secret_payload" not in serialized and '"data"' not in serialized
    state_position = next(i for i, m in enumerate(assembly.messages) if "冲突时以状态为准" in m["content"])
    block_position = next(i for i, m in enumerate(assembly.messages) if "准备了申请表" in m["content"])
    raw_position = next(i for i, m in enumerate(assembly.messages) if m["content"] == "东京第三轮")
    assert state_position < block_position < raw_position


@pytest.mark.asyncio
async def test_topic_blocks_merge_ranges_strip_state_and_refuse_stale_write(trip_pool):
    old_rows = [
        _row(3, 0, "user", "东京方案 A"),
        _row(9, 0, "user", "东京方案定稿"),
    ]
    new_rows = [
        _row(15, 0, "user", "再回到东京的路线"),
        _row(16, 0, "assistant", "把东京路线放进第二天"),
    ]
    topic = {
        "topic_id": "topic-summary", "title": "东京旅行", "trip_id": "trip-1",
        "block": {
            "topic_id": "topic-summary", "title": "东京旅行", "trip_id": "trip-1",
            "turn_ranges": [[3, 3], [9, 9]], "decisions": ["选东京路线"],
            "rejected": [], "open_questions": [], "artifacts": [], "summary_version": 0,
        },
        "summary_version": 0,
    }
    llm = ScriptedLLM([json.dumps({
        "decisions": ["东京路线改为第二天", "保留银座购物"],
        "rejected": ["取消大阪购物"],
        "open_questions": [],
    }, ensure_ascii=False)])
    result = await summarize_topic(
        llm, topic=topic, evicted_rows=old_rows + new_rows,
        travel_state={"dest": {"value": "东京", "status": "user_provided"}},
    )
    assert result.block is not None
    assert result.block.turn_ranges == [[3, 3], [9, 9], [15, 16]]
    assert "东京" not in json.dumps(
        {k: getattr(result.block, k) for k in ("decisions", "rejected", "open_questions")},
        ensure_ascii=False,
    )
    store = MySQLConversationStore(trip_pool)
    user = "summary-owner"
    turn = await store.begin_turn(user, None, "东京摘要")
    created = await store.create_topic(
        user, turn.conversation_id, turn_index=turn.turn_index,
        title="东京旅行", destination="东京",
    )
    assert await store.save_topic_block(
        user, turn.conversation_id, created["topic_id"],
        result.block.model_dump(mode="json"), expected_version=0,
        turn_index=turn.turn_index,
    )
    assert not await store.save_topic_block(
        user, turn.conversation_id, created["topic_id"],
        result.block.model_dump(mode="json"), expected_version=0,
        turn_index=turn.turn_index,
    )


@pytest.mark.asyncio
async def test_topic_summary_failure_degrades_to_index_and_does_not_throw(trip_pool):
    result = await summarize_topic(
        ScriptedLLM([RuntimeError("summary down")]),
        topic={"topic_id": "t", "title": "东京", "trip_id": None},
        evicted_rows=[_row(2, 0, "user", "东京第一天探店。")],
        travel_state=None,
    )
    assert result.block is None
    assert result.index_lines == ["第 2 轮：东京第一天探店。"]
    assert degraded_index_lines([_row(2, 0, "user", "东京第一天探店。")]) == result.index_lines

    store = MySQLConversationStore(trip_pool)
    user = "summary-failure"
    turn = await store.begin_turn(user, None, "东京探店")
    created = await store.create_topic(
        user, turn.conversation_id, turn_index=turn.turn_index,
        title="东京旅行", destination="东京",
    )
    from src.agent.store import turn_index_context

    with turn_index_context(turn.turn_index):
        schedule_topic_summary(
            store, ScriptedLLM([RuntimeError("summary down")]),
            user_id=user, conversation_id=turn.conversation_id,
            topic=created,
            evicted_rows=[_row(1, 0, "user", "东京第一天探店。")],
            travel_state={"dest": {"value": "东京", "status": "user_provided"}},
        )
    await wait_background_summaries()
    context = await store.resolver_context(user, turn.conversation_id)
    block = next(topic for topic in context.topics if topic["topic_id"] == created["topic_id"])["block"]
    assert block["degraded_index"] == ["第 1 轮：东京第一天探店。"]


@pytest.mark.asyncio
async def test_fenced_background_summary_is_logged_instead_of_escaping(caplog):
    from src.agent.store import TurnFenced

    class FencedStore:
        async def save_topic_block(self, *_args, **_kwargs):
            raise TurnFenced("new turn began")

        async def save_topic_index(self, *_args, **_kwargs):
            raise TurnFenced("new turn began")

    task = schedule_topic_summary(
        FencedStore(),
        ScriptedLLM([json.dumps({
            "decisions": ["保留东京"],
            "rejected": [],
            "open_questions": [],
        }, ensure_ascii=False)]),
        user_id="fenced-summary",
        conversation_id="conversation",
        topic={"topic_id": "topic", "title": "东京", "trip_id": None},
        evicted_rows=[_row(1, 0, "user", "东京第一天")],
        travel_state=None,
    )
    assert task is not None
    await task
    assert "fenced summary write refused" in caplog.text


@pytest.mark.asyncio
async def test_artifact_get_own_and_foreign_have_no_existence_leak(trip_pool):
    store = MySQLConversationStore(trip_pool)
    owner = "artifact-owner"
    turn = await store.begin_turn(owner, None, "结果卡片")
    artifact = Artifact(
        id="artifact-own", renderer="poi-list", title="东京地点",
        data={"pois": [{"name": "浅草寺", "secret_payload": "x" * 6000}]},
        provenance={"plugin": "poi-search", "tool": "search_pois", "demo": False},
    )
    await store.save_artifact(owner, turn.conversation_id, turn.turn_index, "call", artifact)

    own = await artifact_get(
        artifact.id, user_id=owner, conversation_id=turn.conversation_id,
        getter=store.get_artifact_for_conversation, max_chars=500,
    )
    foreign = await artifact_get(
        artifact.id, user_id="foreign-user", conversation_id=turn.conversation_id,
        getter=store.get_artifact_for_conversation, max_chars=500,
    )
    assert own.status == "OK" and "浅草寺" in own.content
    assert "摘录已截断" in own.content and len(own.content) < 1000
    assert foreign.status == "ERROR"
    assert "不存在" in foreign.content and "浅草寺" not in foreign.content

    from src.plugin_host.outcome import ToolStatus
    from src.llm import LLMResponse, ToolCall
    model = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(
            id="get-1", name="artifact_get",
            arguments=json.dumps({"id": artifact.id}),
        )]),
        "已读取卡片。",
    ])
    recorder = TurnRecorder()
    events = [item async for item in AgentRunner(
        model, PluginHost(await PluginRegistry().load()), AgentConfig(),
        artifact_getter=store.get_artifact_for_conversation,
    ).run(
        [{"role": "user", "content": f"打开卡片 [artifact:{artifact.id} 东京地点]"}],
        recorder,
        context={"user_id": owner, "conversation_id": turn.conversation_id},
    )]
    assert any(name == "tool_result" and data["status"] == ToolStatus.OK
               for name, data in events)
