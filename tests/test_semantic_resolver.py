"""Resolver/reducer integration through the real conversation store."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from src.agent.resolver import TurnResolver
from src.agent.store import MySQLConversationStore, turn_index_context
from src.agent.travel_state import AgentTravelState
from src.state.travel_state import FieldStatus, FieldValue
from tests.agent_fakes import ScriptedLLM


def _plan(
    intent: str = "update_state",
    *,
    patches=None,
    clarification=None,
    confidence: float = 0.95,
    topic_id=None,
    guides=None,
    topic_target="current",
) -> str:
    return json.dumps({
        "intent": intent,
        "topic_target": topic_target,
        "topic_id": topic_id,
        "rewritten": "",
        "patches": patches or [],
        "clarification": clarification,
        "confidence": confidence,
        "evidence": [],
        "guide_queries": guides or [],
        "related": [],
        "needs_history": False,
    }, ensure_ascii=False)


def _patch(field, value, quote, *, target="travel_state", operation="set", explicit=False):
    return {
        "target": target,
        "field": field,
        "operation": operation,
        "value": value,
        "evidence": {"quote": quote, "source": "user"},
        "explicit": explicit,
    }


async def _topic(store, user, *, destination="成都", state_version=1):
    first = await store.begin_turn(user, None, "先记一下成都")
    topic = await store.create_topic(
        user, first.conversation_id, turn_index=first.turn_index,
        title=f"{destination}旅行", destination=destination,
    )
    await store.finish_turn(
        user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "好", "tool_calls": None}],
        topic_id=topic["topic_id"], trip_id=topic["trip_id"],
    )
    return first.conversation_id, topic


@pytest.mark.asyncio
async def test_semantic_resolver_updates_state_with_one_model_call(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-update"
    cid, topic = await _topic(store, user)
    turn = await store.begin_turn(user, cid, "预算改成8000")
    model = ScriptedLLM([_plan(patches=[
        _patch(
            "budget_cny", 8000, "预算改成8000",
            operation="replace", explicit=True,
        ),
    ])])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="预算改成8000", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert len(model.calls) == 1
    assert resolved.intent.kind == "continue"
    assert resolved.intent.source == "model"
    assert resolved.semantic_trace["changed"] is True
    context = await store.current_context(user, cid)
    assert context["travel_state"]["budget_cny"]["value"] == 8000
    assert context["state_version"] == 2
    assert await store.get_pending_need_input(user, cid) is None


@pytest.mark.asyncio
async def test_single_city_preference_does_not_start_route_planning(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-single-city-preferences"
    cid, topic = await _topic(store, user)
    travel_state = AgentTravelState()
    for field, value in {
        "origin": "北京",
        "dest": "成都",
        "start_date": "2027-01-01",
        "days": 4,
    }.items():
        setattr(travel_state, field, FieldValue(
            value=value,
            status=FieldStatus.USER_PROVIDED,
            updated_turn=1,
        ))
    persisted, _ = await store.apply_semantic_state(
        user,
        cid,
        topic["topic_id"],
        expected_version=1,
        travel_state=travel_state.model_dump(mode="json"),
        route_draft=None,
        pending_need_input=None,
    )
    assert persisted is True

    turn = await store.begin_turn(user, cid, "想轻松一点，喜欢博物馆")
    model = ScriptedLLM([_plan(patches=[
        _patch(
            "preferences",
            "轻松慢游、博物馆",
            "想轻松一点，喜欢博物馆",
            target="route_draft",
        ),
    ])])
    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user,
            cid,
            message="想轻松一点，喜欢博物馆",
            turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.route_draft is None
    assert resolved.route_resume is False
    assert resolved.intent.trace["question"] is None
    context = await store.current_context(user, cid)
    assert context["travel_state"]["origin"]["value"] == "北京"
    assert (
        context["travel_state"]["interests"]["value"]
        == "轻松慢游、博物馆"
    )
    assert await store.get_route_draft(user, cid) is None
    assert await store.get_pending_need_input(user, cid) is None


@pytest.mark.asyncio
async def test_model_unavailable_pauses_without_writing_state(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-unavailable"
    cid, _ = await _topic(store, user)
    before = await store.current_context(user, cid)
    turn = await store.begin_turn(user, cid, "改成杭州玩5天")

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, None).resolve(
            user, cid, message="改成杭州玩5天", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.paused is True
    assert resolved.intent.kind == "answer_rejected"
    assert resolved.intent.trace["need_input"]["field"] == "message"
    after = await store.current_context(user, cid)
    assert after["travel_state"] == before["travel_state"]
    assert after["state_version"] == before["state_version"]


@pytest.mark.asyncio
async def test_invalid_patch_is_reasked_and_never_creates_unsupported_state(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-city-boundary"
    cid, _ = await _topic(store, user)
    turn = await store.begin_turn(user, cid, "改去火星")
    model = ScriptedLLM([_plan(patches=[
        _patch(
            "dest", "火星", "改去火星",
            operation="replace", explicit=True,
        ),
    ])])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="改去火星", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.paused is True
    assert resolved.intent.trace["need_input"]["field"] == "dest"
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "成都"
    pending = await store.get_pending_need_input(user, cid)
    assert pending is not None
    assert pending["field"] == "dest"


@pytest.mark.asyncio
async def test_ambiguous_proposal_does_not_apply_any_patch(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-clarify"
    cid, _ = await _topic(store, user)
    before = await store.current_context(user, cid)
    turn = await store.begin_turn(user, cid, "帮我改成下个月")
    model = ScriptedLLM([_plan(clarification={
        "question": "下个月具体哪天出发？",
        "options": [],
        "field": "start_date",
        "input_type": "date",
        "reason": "ambiguous_date",
    })])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="帮我改成下个月", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.paused is True
    assert resolved.intent.trace["need_input"]["question"] == "下个月具体哪天出发？"
    after = await store.current_context(user, cid)
    assert after["travel_state"] == before["travel_state"]
    pending = await store.get_pending_need_input(user, cid)
    assert pending["field"] == "start_date"
    assert pending["input_type"] == "date"
    ctx = await store.resolver_context(user, cid)
    assert pending["min"] == ctx.conversation_date.isoformat()
    assert pending["max"] == (
        ctx.conversation_date + timedelta(days=365)
    ).isoformat()
    assert resolved.intent.trace["need_input"]["min"] == pending["min"]


@pytest.mark.asyncio
async def test_new_trip_and_switch_topic_are_host_owned_actions(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-topics"
    cid, first = await _topic(store, user, destination="成都")
    turn = await store.begin_turn(user, cid, "另开一趟去杭州玩3天")
    created = ScriptedLLM([_plan("new_trip", patches=[
        _patch("dest", "杭州", "去杭州"),
        _patch("days", 3, "玩3天"),
    ])])
    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, created).resolve(
            user, cid, message="另开一趟去杭州玩3天", turn_index=turn.turn_index,
            history=turn.history,
        )
    assert resolved.intent.kind == "new_topic"
    assert resolved.topic_id != first["topic_id"]
    assert (await store.current_context(user, cid))["travel_state"]["dest"]["value"] == "杭州"

    switch_turn = await store.begin_turn(user, cid, "回到刚才成都那趟")
    switched = ScriptedLLM([_plan("switch_topic", topic_id=first["topic_id"])])
    with turn_index_context(switch_turn.turn_index):
        result = await TurnResolver(store, switched).resolve(
            user, cid, message="回到刚才成都那趟",
            turn_index=switch_turn.turn_index, history=switch_turn.history,
        )
    assert result.intent.kind == "switch_topic"
    assert result.topic_id == first["topic_id"]
    assert result.switched is True


@pytest.mark.asyncio
async def test_route_pending_answer_is_reduced_before_route_planner(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-route-pending"
    cid, topic = await _topic(store, user)
    draft = {
        "origin": "北京",
        "destinations": ["成都"],
        "days_total": 5,
        "preferences": "轻松慢游",
        "pending": "start_date",
    }
    await store.set_route_draft(user, cid, draft, turn_index=1)
    await store.set_pending_need_input(user, cid, {
        "topic_id": topic["topic_id"],
        "slot": "route_start_date",
        "field": "route_start_date",
        "question": "哪天出发？",
        "options": [],
        "input_type": "date",
    }, turn_index=1)
    second = await store.begin_turn(user, cid, "2027年1月10日")
    model = ScriptedLLM([_plan("answer", patches=[
        _patch(
            "start_date", "2027-01-10", "2027年1月10日",
            target="route_draft",
        ),
    ])])

    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="2027年1月10日", turn_index=second.turn_index,
            history=second.history, answer_to="route_start_date",
        )

    assert resolved.paused is False
    assert resolved.route_resume is True
    assert resolved.route_draft["start_date"] == "2027-01-10"
    assert resolved.route_draft["pending"] == "days_per_city"
    persisted = await store.get_route_draft(user, cid)
    assert persisted["start_date"] == "2027-01-10"
    pending = await store.get_pending_need_input(user, cid)
    assert pending is not None
    assert pending["field"] == "route_days_per_city"


@pytest.mark.asyncio
async def test_invalid_new_trip_does_not_create_an_empty_topic(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-invalid-new"
    turn = await store.begin_turn(user, None, "另开一趟去火星")
    model = ScriptedLLM([_plan(
        "new_trip",
        topic_target="new",
        patches=[_patch("dest", "火星", "去火星")],
    )])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, turn.conversation_id, message="另开一趟去火星",
            turn_index=turn.turn_index, history=turn.history,
        )

    assert resolved.paused is True
    ctx = await store.resolver_context(user, turn.conversation_id)
    assert ctx.current_topic is None
    assert ctx.topics == []


@pytest.mark.asyncio
async def test_partial_reduction_persists_valid_patch_and_reasks_invalid_one(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-partial-reask"
    cid, _ = await _topic(store, user)
    turn = await store.begin_turn(user, cid, "改去杭州，玩99天")
    model = ScriptedLLM([_plan("update_state", patches=[
        _patch(
            "dest", "杭州", "改去杭州",
            operation="replace", explicit=True,
        ),
        _patch("days", 99, "玩99天"),
    ])])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="改去杭州，玩99天",
            turn_index=turn.turn_index, history=turn.history,
        )

    assert resolved.paused is True
    assert resolved.semantic_trace["changed"] is True
    assert resolved.semantic_trace["invalidated"]
    need = resolved.intent.trace["need_input"]
    assert need["field"] == "days"
    assert "1–30" in need["question"]
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "杭州"
    assert state["days"]["value"] is None


@pytest.mark.asyncio
async def test_resolver_accepts_guide_queries_only_from_the_semantic_plan(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-guide-plan"
    cid, _ = await _topic(store, user)
    turn = await store.begin_turn(user, cid, "介绍一下成都美食")
    model = ScriptedLLM([_plan("continue", guides=[
        {"city": "成都市", "topic": "美食"},
        {"city": "火星", "topic": "交通"},
    ])])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="介绍一下成都美食",
            turn_index=turn.turn_index, history=turn.history,
        )

    assert [(query.city, query.topic) for query in resolved.intent.guide_queries] == [
        ("成都", "美食"),
    ]


@pytest.mark.asyncio
async def test_semantic_pending_leg_action_returns_only_the_reduced_refresh_keys(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-route-retry-answer"
    cid, topic = await _topic(store, user)
    await store.set_route_draft(user, cid, {
        "origin": "成都",
        "destinations": ["北京"],
        "days_total": 2,
        "start_date": "2027-01-01",
        "days_per_city": [2],
        "preferences": "经典",
        "pending": "leg",
        "pending_leg": "成都-北京-2027-01-01",
        "pending_legs": ["成都-北京-2027-01-01"],
    }, turn_index=1)
    await store.set_pending_need_input(user, cid, {
        "topic_id": topic["topic_id"],
        "slot": "route_leg",
        "field": "route_leg",
        "question": "要重试还是改用火车？",
    }, turn_index=1)
    turn = await store.begin_turn(user, cid, "稍后重试")
    model = ScriptedLLM([_plan("answer", patches=[_patch(
        "leg_action", {"action": "retry"}, "稍后重试",
        target="route_draft",
    )])])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="稍后重试", turn_index=turn.turn_index,
            history=turn.history, answer_to="route_leg",
        )

    assert resolved.paused is False
    assert resolved.route_resume is True
    assert resolved.route_refresh_keys == [
        ["flight", "成都", "北京", "2027-01-01"],
    ]
    assert resolved.route_draft["pending"] is None
    assert resolved.route_draft["leg_overrides"] is None


@pytest.mark.asyncio
async def test_cancel_clears_pending_and_supplies_the_host_reply(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-cancel"
    cid, topic = await _topic(store, user)
    await store.set_pending_need_input(user, cid, {
        "topic_id": topic["topic_id"],
        "slot": "days",
        "field": "days",
        "question": "玩几天？",
    }, turn_index=1)
    turn = await store.begin_turn(user, cid, "算了，先不用")
    model = ScriptedLLM([_plan("cancel")])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message="算了，先不用", turn_index=turn.turn_index,
            history=turn.history,
        )

    assert resolved.paused is False
    assert resolved.intent.kind == "answer_rejected"
    assert resolved.intent.trace["reply"] == (
        "已取消当前待回答问题，旅行状态没有新增修改。"
    )
    assert resolved.intent.trace["host_reply"] == resolved.intent.trace["reply"]
    assert await store.get_pending_need_input(user, cid) is None
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "成都"


@pytest.mark.asyncio
async def test_route_date_range_answer_reduces_to_total_days_and_next_question(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "semantic-route-date-range"
    cid, topic = await _topic(store, user)
    await store.set_route_draft(user, cid, {
        "origin": "北京",
        "destinations": ["成都"],
        "preferences": "经典",
        "pending": "date_range",
    }, turn_index=1)
    await store.set_pending_need_input(user, cid, {
        "topic_id": topic["topic_id"],
        "slot": "route_date_range",
        "field": "route_date_range",
        "question": "哪天出发、哪天返程？",
        "input_type": "date_range",
    }, turn_index=1)
    turn = await store.begin_turn(user, cid, "2027年1月10日出发，1月15日返程")
    model = ScriptedLLM([_plan("answer", patches=[
        _patch(
            "start_date", "2027-01-10", "1月10日出发",
            target="route_draft",
        ),
        _patch(
            "end_date", "2027-01-15", "1月15日返程",
            target="route_draft",
        ),
    ])])

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid,
            message="2027年1月10日出发，1月15日返程",
            turn_index=turn.turn_index, history=turn.history,
            answer_to="route_date_range",
        )

    assert resolved.paused is False
    assert resolved.route_resume is True
    assert resolved.route_draft["start_date"] == "2027-01-10"
    assert resolved.route_draft["end_date"] == "2027-01-15"
    assert resolved.route_draft["days_total"] == 6
    assert resolved.route_draft["pending"] == "days_per_city"
    pending = await store.get_pending_need_input(user, cid)
    assert pending["field"] == "route_days_per_city"
