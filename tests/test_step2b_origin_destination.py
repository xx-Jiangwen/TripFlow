"""Regression coverage for separating trip origin from destination."""

from __future__ import annotations

import json

import pytest

from src.agent.resolver import TurnResolver
from src.agent.store import MySQLConversationStore, turn_index_context
from tests.agent_fakes import ScriptedLLM


def _plan(intent: str, *patches: dict) -> str:
    return json.dumps({
        "intent": intent,
        "topic_target": "new" if intent == "new_trip" else "current",
        "topic_id": None,
        "rewritten": "",
        "patches": list(patches),
        "clarification": None,
        "confidence": 0.95,
        "evidence": [],
        "guide_queries": [],
        "related": [],
        "needs_history": False,
    }, ensure_ascii=False)


def _patch(field: str, value, quote: str) -> dict:
    return {
        "target": "travel_state",
        "field": field,
        "operation": "set",
        "value": value,
        "evidence": {"quote": quote, "source": "user"},
    }


async def _seed_chengdu_topic(store: MySQLConversationStore, user: str):
    first = await store.begin_turn(user, None, "我想去成都玩玩")
    topic = await store.create_topic(
        user, first.conversation_id, turn_index=first.turn_index,
        title="成都旅行", destination="成都",
    )
    await store.finish_turn(
        user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "好的", "tool_calls": None}],
        topic_id=topic["topic_id"], trip_id=topic["trip_id"],
    )
    return first.conversation_id, topic


@pytest.mark.asyncio
async def test_origin_followup_keeps_the_existing_destination(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "origin-semantic-followup"
    cid, topic = await _seed_chengdu_topic(store, user)
    turn = await store.begin_turn(user, cid, "从杭州出发")
    model = ScriptedLLM([_plan(
        "update_state", _patch("origin", "杭州", "从杭州出发"),
    )])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="从杭州出发", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.paused is False
    assert resolved.topic_id == topic["topic_id"]
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "成都"
    assert state["origin"]["value"] == "杭州"


@pytest.mark.asyncio
async def test_new_trip_persists_origin_and_destination_from_semantic_patches(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "origin-semantic-new-trip"
    turn = await store.begin_turn(user, None, "从北京出发去成都玩5天")
    model = ScriptedLLM([_plan(
        "new_trip",
        _patch("origin", "北京", "从北京出发"),
        _patch("dest", "成都", "去成都"),
        _patch("days", 5, "玩5天"),
    )])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, turn.conversation_id, message="从北京出发去成都玩5天",
            turn_index=turn.turn_index, history=turn.history,
        )

    assert resolved.paused is False
    assert resolved.topic["title"] == "成都旅行"
    state = (await store.current_context(user, turn.conversation_id))["travel_state"]
    assert state["origin"]["value"] == "北京"
    assert state["dest"]["value"] == "成都"
    assert state["days"]["value"] == 5


@pytest.mark.asyncio
async def test_origin_cannot_be_the_same_as_the_existing_destination(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "origin-semantic-same"
    cid, _ = await _seed_chengdu_topic(store, user)
    turn = await store.begin_turn(user, cid, "从成都出发")
    model = ScriptedLLM([_plan(
        "update_state", _patch("origin", "成都", "从成都出发"),
    )])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="从成都出发", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.paused is True
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "成都"
    assert state.get("origin", {}).get("value") is None
