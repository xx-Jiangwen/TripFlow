"""Step 2b acceptance: resolver, topic layering, summaries, and artifact_get."""

from __future__ import annotations

import json
from datetime import date, timedelta

import httpx
import pytest
import pytest_asyncio

from src.agent.builtin_tools import artifact_get
from src.agent.intent import RelatedTopic, TurnIntent
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.resolver import (
    ResolverConfig,
    TurnResolver,
    guard_rewrite,
    parse_date_value,
)
from src.agent.router import get_agent_runner
from src.agent.store import MySQLConversationStore
from src.agent.topics import (
    degraded_index_lines,
    schedule_topic_summary,
    summarize_topic,
    wait_background_summaries,
)
from src.agent.transcript import TurnRecorder, assemble_topic_context
from src.api import app
from src.plugin_host.outcome import Artifact
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, call, parse_sse

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


@pytest_asyncio.fixture
async def api_pool(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides.clear()
    try:
        yield trip_pool
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous


def _resolver_json(kind: str = "continue", *, topic_id=None, rewritten="",
                   confidence: float = 0.9, related=None, needs_history=False) -> str:
    return json.dumps({
        "kind": kind,
        "topic_id": topic_id,
        "rewritten": rewritten,
        "related": related or [],
        "needs_history": needs_history,
        "confidence": confidence,
    }, ensure_ascii=False)


@pytest.mark.asyncio
async def test_model_switch_to_current_topic_is_treated_as_continue(trip_pool):
    from src.agent.store import turn_index_context

    store = MySQLConversationStore(trip_pool)
    user = "switch-current-topic"
    first = await store.begin_turn(user, None, "先聊聊")
    topic = await store.create_topic(
        user, first.conversation_id, turn_index=first.turn_index,
        title="日常", destination=None,
    )
    await store.finish_turn(
        user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "好", "tool_calls": None}],
        topic_id=topic["topic_id"], trip_id=None,
    )
    second = await store.begin_turn(user, first.conversation_id, "算了，改去杭州")
    llm = ScriptedLLM([
        _resolver_json(
            "switch_topic",
            topic_id=topic["topic_id"],
            rewritten="改去杭州",
        ),
    ])

    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, llm).resolve(
            user, first.conversation_id,
            message="算了，改去杭州", turn_index=second.turn_index,
            history=second.history,
        )

    assert resolved.intent.kind == "continue"
    assert resolved.topic["topic_id"] == topic["topic_id"]
    state = (await store.current_context(user, first.conversation_id))["travel_state"]
    assert state["dest"]["value"] == "杭州"


@pytest.mark.asyncio
async def test_resolver_attaches_guide_plan_on_every_path(trip_pool):
    from src.agent.intent import GuideQuery
    from src.agent.store import turn_index_context

    store = MySQLConversationStore(trip_pool)

    async def resolve_plan(user: str, message: str, llm: ScriptedLLM):
        turn = await store.begin_turn(user, None, message)
        with turn_index_context(turn.turn_index):
            resolved = await TurnResolver(store, llm).resolve(
                user,
                turn.conversation_id,
                message=message,
                turn_index=turn.turn_index,
                history=turn.history,
            )
        return resolved

    model_llm = ScriptedLLM([
        _resolver_json("continue", rewritten="介绍一下成都和杭州"),
    ])
    model = await resolve_plan(
        "guide-plan-model", "介绍一下成都和杭州", model_llm,
    )
    assert model.intent.source == "model"
    assert model.intent.guide_queries == [
        GuideQuery(city="成都"), GuideQuery(city="杭州"),
    ]

    fallback_llm = ScriptedLLM([RuntimeError("resolver unavailable")])
    fallback = await resolve_plan(
        "guide-plan-fallback", "介绍一下成都和杭州", fallback_llm,
    )
    assert fallback.intent.source == "fallback"
    assert [query.city for query in fallback.intent.guide_queries] == ["成都", "杭州"]

    pending_user = "guide-plan-pending"
    first = await store.begin_turn(pending_user, None, "问日期")
    await store.finish_turn(
        pending_user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "哪天出发？", "tool_calls": None}],
    )
    await store.set_pending_need_input(
        pending_user,
        first.conversation_id,
        {"slot": "start_date", "question": "哪天出发？", "options": []},
        turn_index=first.turn_index,
    )
    pending_turn = await store.begin_turn(
        pending_user, first.conversation_id, "12月20日介绍一下成都和杭州",
    )
    pending_llm = ScriptedLLM([])
    with turn_index_context(pending_turn.turn_index):
        pending = await TurnResolver(store, pending_llm).resolve(
            pending_user,
            first.conversation_id,
            message="12月20日介绍一下成都和杭州",
            turn_index=pending_turn.turn_index,
            history=pending_turn.history,
        )
    assert pending.intent.kind == "answer_pending"
    assert pending_llm.calls == []
    assert [query.city for query in pending.intent.guide_queries] == ["成都", "杭州"]

    switch_user = "guide-plan-switch"
    switch_store = MySQLConversationStore(trip_pool)
    start = await switch_store.begin_turn(switch_user, None, "成都行程")
    await switch_store.create_topic(
        switch_user, start.conversation_id, turn_index=start.turn_index,
        title="成都行程", destination="成都",
    )
    await switch_store.finish_turn(
        switch_user, start.conversation_id, start.turn_index,
        [{"role": "assistant", "content": "好", "tool_calls": None}],
    )
    second = await switch_store.begin_turn(
        switch_user, start.conversation_id, "大阪行程",
    )
    await switch_store.create_topic(
        switch_user, start.conversation_id, turn_index=second.turn_index,
        title="大阪行程", destination="大阪",
    )
    await switch_store.finish_turn(
        switch_user, start.conversation_id, second.turn_index,
        [{"role": "assistant", "content": "好", "tool_calls": None}],
    )
    switch_turn = await switch_store.begin_turn(
        switch_user, start.conversation_id, "介绍一下杭州和成都",
    )
    switch_llm = ScriptedLLM([])
    with turn_index_context(switch_turn.turn_index):
        switched = await TurnResolver(switch_store, switch_llm).resolve(
            switch_user,
            start.conversation_id,
            message="介绍一下杭州和成都",
            turn_index=switch_turn.turn_index,
            history=switch_turn.history,
        )
    assert switched.intent.kind == "switch_topic"
    assert switch_llm.calls == []
    assert switched.intent.guide_queries == [
        GuideQuery(city="杭州"), GuideQuery(city="成都"),
    ]


@pytest.mark.asyncio
async def test_pending_date_short_answer_is_rule_only_and_template_rewritten(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "resolver-date"
    first = await store.begin_turn(user, None, "我想去成都")
    topic = await store.create_topic(
        user, first.conversation_id, turn_index=first.turn_index,
        title="成都旅行", destination="成都",
    )
    await store.finish_turn(
        user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "多久去？", "tool_calls": None, "summary": None}],
        topic_id=topic["topic_id"], trip_id=topic["trip_id"],
    )
    await store.set_pending_need_input(user, first.conversation_id, {
        "topic_id": topic["topic_id"], "slot": "start_date",
        "question": "多久去", "options": [],
    }, turn_index=first.turn_index)
    conversation_date = (
        await store.resolver_context(user, first.conversation_id)
    ).conversation_date
    expected_date = (conversation_date + timedelta(days=1)).isoformat()
    second = await store.begin_turn(user, first.conversation_id, "明天")
    model = ScriptedLLM([])
    from src.agent.store import turn_index_context

    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, first.conversation_id,
            message="明天", turn_index=second.turn_index, history=second.history,
        )

    assert model.calls == []
    assert resolved.intent.kind == "answer_pending"
    assert resolved.intent.slot_answers == {"start_date": expected_date}
    assert resolved.intent.rewritten == f"我想 {expected_date} 出发去成都"
    context = await store.current_context(user, first.conversation_id)
    state = context["travel_state"]
    assert state["start_date"]["value"] == expected_date
    assert state["start_date"]["status"] == "user_provided"
    assert await store.get_pending_need_input(user, first.conversation_id) is None


async def _seed_pending_question(
    trip_pool,
    user: str,
    pending: dict,
):
    store = MySQLConversationStore(trip_pool)
    first = await store.begin_turn(user, None, "先帮我记一下")
    topic = await store.create_topic(
        user, first.conversation_id, turn_index=first.turn_index,
        title="旅行准备", destination="成都",
    )
    await store.finish_turn(
        user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "请补充信息", "tool_calls": None}],
        topic_id=topic["topic_id"], trip_id=topic["trip_id"],
    )
    await store.set_pending_need_input(
        user, first.conversation_id, pending, turn_index=first.turn_index,
    )
    return store, first.conversation_id


@pytest.mark.asyncio
async def test_generic_answer_rejected_keeps_pending_and_supplies_date_bounds(
    trip_pool,
):
    user = "resolver-reject-date-range"
    pending = {
        "slot": "date_range",
        "question": "哪段时间出发？",
        "options": [],
        "input_type": "date",
    }
    store, cid = await _seed_pending_question(trip_pool, user, pending)
    message = "32号"
    second = await store.begin_turn(user, cid, message)
    model = ScriptedLLM([])
    from src.agent.store import turn_index_context

    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message=message, turn_index=second.turn_index,
            history=second.history, answer_to="date_range",
        )

    context = await store.resolver_context(user, cid)
    assert resolved.intent.kind == "answer_rejected"
    assert model.calls == []
    assert resolved.intent.trace["reply"] == "「32号」不是有效日期，请重新输入。"
    from src.agent import events as ev

    assert ev.normalize_need_input(
        resolved.intent.trace["need_input"],
    ) == resolved.intent.trace["need_input"]
    assert resolved.intent.trace["need_input"] == {
        "question": "哪段时间出发？",
        "options": [],
        "field": "date_range",
        "input_type": "date_range",
        "min": context.conversation_date.isoformat(),
        "max": (context.conversation_date + timedelta(days=365)).isoformat(),
    }
    assert await store.get_pending_need_input(user, cid) == pending


@pytest.mark.asyncio
async def test_generic_answer_rejected_distinguishes_past_date_from_unrecognized(
    trip_pool,
):
    user = "resolver-reject-past-date"
    store, cid = await _seed_pending_question(trip_pool, user, {
        "slot": "start_date",
        "question": "哪天出发？",
        "options": [],
        "input_type": "date",
    })
    message = "2020-01-01"
    second = await store.begin_turn(user, cid, message)
    model = ScriptedLLM([])
    from src.agent.store import turn_index_context

    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message=message, turn_index=second.turn_index,
            history=second.history, answer_to="start_date",
        )

    assert resolved.intent.kind == "answer_rejected"
    assert resolved.intent.trace["reply"] == "这个日期已经过了，请换一个今天之后的日期。"
    assert await store.get_pending_need_input(user, cid) is not None


@pytest.mark.asyncio
async def test_generic_answer_rejected_text_slot_has_no_date_bounds(trip_pool):
    user = "resolver-reject-members"
    store, cid = await _seed_pending_question(trip_pool, user, {
        "slot": "members",
        "question": "几个人同行？",
        "options": [],
        "input_type": "text",
    })
    message = "很多人"
    second = await store.begin_turn(user, cid, message)
    model = ScriptedLLM([])
    from src.agent.store import turn_index_context

    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, model).resolve(
            user, cid, message=message, turn_index=second.turn_index,
            history=second.history, answer_to="members",
        )

    assert resolved.intent.kind == "answer_rejected"
    assert resolved.intent.trace["reply"] == (
        "没看懂这个回答，请按「几个人同行？」再答一次。"
    )
    assert resolved.intent.trace["need_input"] == {
        "question": "几个人同行？",
        "options": [],
        "field": "members",
        "input_type": "text",
    }
    assert await store.get_pending_need_input(user, cid) is not None


@pytest.mark.asyncio
async def test_parseable_or_mismatched_answer_to_uses_existing_resolver_path(trip_pool):
    user = "resolver-reject-controls"
    store, cid = await _seed_pending_question(trip_pool, user, {
        "slot": "start_date",
        "question": "哪天出发？",
        "options": [],
        "input_type": "date",
    })
    second = await store.begin_turn(user, cid, "明天")
    from src.agent.store import turn_index_context

    with turn_index_context(second.turn_index):
        accepted = await TurnResolver(store, ScriptedLLM([])).resolve(
            user, cid, message="明天", turn_index=second.turn_index,
            history=second.history, answer_to="start_date",
        )
    assert accepted.intent.kind == "answer_pending"
    assert await store.get_pending_need_input(user, cid) is None

    other_user = "resolver-reject-mismatch"
    other_store, other_cid = await _seed_pending_question(trip_pool, other_user, {
        "slot": "start_date",
        "question": "哪天出发？",
        "options": [],
        "input_type": "date",
    })
    third = await other_store.begin_turn(other_user, other_cid, "32号")
    model = ScriptedLLM([_resolver_json("continue", rewritten="32号")])
    with turn_index_context(third.turn_index):
        mismatched = await TurnResolver(other_store, model).resolve(
            other_user, other_cid, message="32号", turn_index=third.turn_index,
            history=third.history, answer_to="members",
        )
    assert mismatched.intent.kind != "answer_rejected"
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_multi_topic_ambiguity_pauses_and_choice_keeps_tokyo_state(api_pool):
    trip_pool = api_pool
    for route in list(app.router.routes):
        if getattr(route, "path", None) == "/api/agent/chat":
            break
    registry = await PluginRegistry().load()
    scripts = [
        (_resolver_json("new_topic", rewritten="我想下周六去东京玩5天"), "东京五日计划已记下。"),
        (_resolver_json("continue"), "第一天去浅草。"),
        (_resolver_json("continue"), "第二天去上野。"),
        (_resolver_json("continue"), "第三天去银座。"),
        (_resolver_json("continue"), "第四天去台场。"),
        (_resolver_json("new_topic"), "签证通常需要几个工作日。"),
        (_resolver_json("continue"), "还需要申请表和照片。"),
        (None, "已回到东京行程。"),
        (_resolver_json("new_topic"), ""),
        (None, "已另开杭州行程。"),
    ]
    resolver_models: list[ScriptedLLM] = []
    main_models: list[ScriptedLLM] = []

    def runner():
        resolver_reply, main_reply = scripts.pop(0)
        resolver_model = ScriptedLLM([] if resolver_reply is None else [resolver_reply])
        main_model = ScriptedLLM([] if not main_reply else [main_reply])
        resolver_models.append(resolver_model)
        main_models.append(main_model)
        return AgentRunner(
            main_model, PluginHost(registry), AgentConfig(),
            resolver_llm=resolver_model,
        )

    app.dependency_overrides[get_agent_runner] = runner
    user = "multi-topic"
    headers = {**HEADERS, "X-User-Id": user}
    messages = [
        "我想下周六去东京玩5天", "第一天浅草", "第二天上野", "第三天银座", "第四天台场",
        "日本签证要多久", "还需要什么材料", "回到东京那趟",
        "也想顺便去杭州", "另开",
    ]
    responses = []
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            sid = None
            for message in messages:
                body = {"message": message}
                if sid:
                    body["session_id"] = sid
                response = await client.post("/api/agent/chat", headers=headers, json=body)
                assert response.status_code == 200, response.text
                events = parse_sse(response.text)
                responses.append(events)
                sid = sid or dict(events)["session"]["session_id"]
    finally:
        app.dependency_overrides.clear()

    assert resolver_models[7].calls == []
    assert main_models[8].calls == []
    ambiguity = responses[8]
    assert [name for name, _ in ambiguity] == ["session", "intent", "need_input", "done"]
    assert dict(ambiguity)["need_input"] == {
        "question": "换成杭州，还是另开一趟？",
        "options": ["替换", "另开"],
        "field": "topic_mode",
        "input_type": "text",
    }
    assert dict(ambiguity)["done"] == {"reason": "need_input"}

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT turn_index, topic_id, trip_id, role, intent FROM conversation_messages "
                "WHERE conversation_id=%s ORDER BY turn_index, seq", (sid,),
            )
            rows = list(await cur.fetchall())
            await cur.execute(
                "SELECT topic_id, title, trip_id FROM conversation_topics "
                "WHERE conversation_id=%s ORDER BY created_at", (sid,),
            )
            topics = list(await cur.fetchall())
            await cur.execute(
                "SELECT trip_id, travel_state FROM trips WHERE trip_id IN "
                "(SELECT trip_id FROM conversation_topics WHERE conversation_id=%s)", (sid,),
            )
            trips = list(await cur.fetchall())
        await conn.commit()
    assert all(row["topic_id"] for row in rows)
    user_rows = [row for row in rows if row["role"] == "user"]
    assert all(row["intent"] for row in user_rows)
    tokyo = next(topic for topic in topics if topic["title"].startswith("东京"))
    visa = next(topic for topic in topics if topic["title"] == "签证问题")
    hangzhou = next(topic for topic in topics if topic["title"].startswith("杭州"))
    assert {row["topic_id"] for row in rows if 1 <= row["turn_index"] <= 5} == {tokyo["topic_id"]}
    assert {row["topic_id"] for row in rows if 6 <= row["turn_index"] <= 7} == {visa["topic_id"]}
    assert {row["topic_id"] for row in rows if 8 <= row["turn_index"] <= 9} == {tokyo["topic_id"]}
    assert {row["topic_id"] for row in rows if row["turn_index"] == 10} == {hangzhou["topic_id"]}
    assert hangzhou["trip_id"] and hangzhou["trip_id"] != tokyo["trip_id"]
    by_trip = {
        row["trip_id"]: (
            json.loads(row["travel_state"]) if isinstance(row["travel_state"], str)
            else row["travel_state"]
        ) for row in trips
    }
    tokyo_state = by_trip[tokyo["trip_id"]]
    context = await MySQLConversationStore(trip_pool).resolver_context(user, sid)
    next_saturday = parse_date_value("下周六", context.conversation_date)
    assert next_saturday is not None
    assert tokyo_state["dest"]["value"] == "东京"
    assert tokyo_state["start_date"]["value"] == next_saturday.isoformat()
    assert by_trip[hangzhou["trip_id"]]["dest"]["value"] == "杭州"

    # Rule 4 never writes the new destination into the current trip.
    assert sum(
        1 for state in by_trip.values()
        for key in ("dest", "start_date", "members")
        if state.get(key, {}).get("status") == "user_confirmed"
        and state[key].get("updated_turn") in (9, 10)
    ) == 0


@pytest.mark.asyncio
async def test_low_confidence_and_invalid_json_fall_back_and_still_stream(api_pool):
    trip_pool = api_pool
    store = MySQLConversationStore(trip_pool)
    registry = await PluginRegistry().load()
    cases = [
        _resolver_json("new_topic", rewritten="伪造大阪", confidence=0.2),
        "{not json",
    ]
    for index, resolver_output in enumerate(cases):
        turn = await store.begin_turn(f"fallback-{index}", None, "先聊聊")
        resolved = await TurnResolver(
            store, ScriptedLLM([resolver_output]),
            ResolverConfig(confidence_threshold=0.5),
        ).resolve(
            f"fallback-{index}", turn.conversation_id,
            message="先聊聊", turn_index=turn.turn_index, history=turn.history,
        )
        assert resolved.intent.kind == "continue"
        assert resolved.intent.source == "fallback"

    def runner():
        return AgentRunner(
            ScriptedLLM(["仍然可以正常回复。"]), PluginHost(registry), AgentConfig(),
            resolver_llm=ScriptedLLM([_resolver_json("new_topic", confidence=0.1)]),
        )

    app.dependency_overrides[get_agent_runner] = runner
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/agent/chat",
                headers={**HEADERS, "X-User-Id": "fallback-api"},
                json={"message": "先聊聊"},
            )
    finally:
        app.dependency_overrides.clear()
    names = [name for name, _ in parse_sse(response.text)]
    assert "text_delta" in names and names[-1] == "done"


def test_rewrite_guard_rejects_entity_not_in_context(caplog):
    rewritten, rejected = guard_rewrite(
        "那大阪那趟也帮我看看", "那趟呢", [], [], date(2026, 12, 9),
    )
    assert rewritten == "那趟呢"
    assert "大阪" in rejected
    assert "rewrite_rejected" in caplog.text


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
        [{"role": "user", "content": "打开卡片"}],
        recorder,
        context={"user_id": owner, "conversation_id": turn.conversation_id},
    )]
    assert any(name == "tool_result" and data["status"] == ToolStatus.OK
               for name, data in events)
