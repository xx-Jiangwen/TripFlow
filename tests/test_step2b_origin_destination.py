"""Regression coverage for separating trip origin from destination."""

from __future__ import annotations

import json
from datetime import date

import pytest

from src.agent.resolver import (
    ResolverConfig,
    TurnResolver,
    _heuristic_params,
    find_destination,
    find_mentioned_city,
    parse_date_value,
    parse_route,
)
from src.agent.store import MySQLConversationStore
from tests.agent_fakes import ScriptedLLM


def _resolver_reply(*, kind: str = "continue", rewritten: str,
                    confidence: float = 0.95) -> str:
    return json.dumps({
        "kind": kind,
        "topic_id": None,
        "rewritten": rewritten,
        "related": [],
        "needs_history": False,
        "confidence": confidence,
    }, ensure_ascii=False)


async def _seed_chengdu_topic(store: MySQLConversationStore, user: str,
                              *, start_date: str | None = None):
    first = await store.begin_turn(user, None, "我想去成都玩玩")
    topic = await store.create_topic(
        user, first.conversation_id, turn_index=first.turn_index,
        title="成都旅行", destination="成都", start_date=start_date,
    )
    if start_date:
        await store.apply_topic_state(
            user, first.conversation_id, topic["topic_id"],
            params={"days": 3}, turn_index=first.turn_index,
            source="seed",
        )
    await store.finish_turn(
        user, first.conversation_id, first.turn_index,
        [{"role": "assistant", "content": "好的", "tool_calls": None, "summary": None}],
        topic_id=topic["topic_id"], trip_id=topic["trip_id"],
    )
    return first.conversation_id, topic


@pytest.mark.parametrize(
    ("text", "origin", "destination", "explicit"),
    [
        ("从杭州去成都", "杭州", "成都", False),
        ("上海飞东京", "上海", "东京", False),
        ("我也想顺便去杭州", None, "杭州", False),
        ("换成杭州吧", None, "杭州", True),
        ("我在杭州", None, None, False),
        ("杭州出发", "杭州", None, False),
        ("我想玩5天，下周一从杭州出发，预算5k", "杭州", None, False),
    ],
)
def test_route_parser_separates_origin_and_marked_destination(
    text: str, origin: str | None, destination: str | None, explicit: bool,
):
    route = parse_route(text)
    assert route.origin == origin
    assert route.destination == destination
    assert route.explicit_replacement is explicit


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "帮我规划成都 3 天行程，2 个人，住春熙路附近，节奏轻松一点",
            {"dest": "成都", "days": 3, "members": ["成人", "成人"]},
        ),
        ("成都3天行程", {"dest": "成都", "days": 3}),
    ],
)
def test_heuristic_planning_phrase_infers_the_only_non_origin_city(text, expected):
    assert _heuristic_params(text, date(2026, 12, 10)) == expected


@pytest.mark.parametrize(
    "text",
    ["我在杭州", "从杭州出发", "帮我规划成都和重庆3天行程"],
)
def test_heuristic_does_not_guess_destination_without_a_unique_planning_target(text):
    assert "dest" not in _heuristic_params(text, date(2026, 12, 10))


@pytest.mark.asyncio
async def test_origin_followup_continues_chengdu_and_persists_all_answers(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "origin-followup"
    cid, topic = await _seed_chengdu_topic(store, user)
    turn = await store.begin_turn(
        user, cid,
        "我想玩5天吧，下周一出发从杭州出发，我想都尝试一下 预算5k",
    )
    context = await store.resolver_context(user, cid)
    next_monday = parse_date_value("下周一", context.conversation_date)
    assert next_monday is not None
    model = ScriptedLLM([_resolver_reply(
        rewritten="成都行程玩5天，下周一从杭州出发，预算5000元，都尝试一下",
    )])
    resolved = await TurnResolver(store, model).resolve(
        user, cid,
        message="我想玩5天吧，下周一出发从杭州出发，我想都尝试一下 预算5k",
        turn_index=turn.turn_index,
        history=turn.history,
    )

    assert resolved.paused is False
    assert resolved.intent.kind == "continue"
    assert resolved.topic_id == topic["topic_id"]
    assert len(model.calls) == 1
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "成都"
    assert state["origin"]["value"] == "杭州"
    assert state["days"]["value"] == 5
    assert state["start_date"]["value"] == next_monday.isoformat()
    assert state["budget_cny"]["value"] == 5000
    assert await store.get_pending_need_input(user, cid) is None


@pytest.mark.asyncio
async def test_ambiguous_destination_still_asks_but_bare_location_does_not(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "origin-ambiguity"
    cid, _ = await _seed_chengdu_topic(store, user)
    turn = await store.begin_turn(user, cid, "也想顺便去杭州")
    from src.agent.store import turn_index_context

    with turn_index_context(turn.turn_index):
        resolved = await TurnResolver(
            store,
            ScriptedLLM([_resolver_reply(
                rewritten="继续成都行程，也想顺便去杭州",
            )]),
        ).resolve(
            user, cid, message="也想顺便去杭州",
            turn_index=turn.turn_index, history=turn.history,
        )
    assert resolved.paused is True
    assert resolved.intent.ambiguity is not None
    assert resolved.intent.ambiguity.options == ["替换", "另开"]

    await store.clear_pending_need_input(user, cid, turn_index=turn.turn_index)
    bare_turn = await store.begin_turn(user, cid, "我在杭州")
    with turn_index_context(bare_turn.turn_index):
        bare = await TurnResolver(
            store,
            ScriptedLLM([_resolver_reply(kind="new_topic", rewritten="杭州")]),
        ).resolve(
            user, cid, message="我在杭州",
            turn_index=bare_turn.turn_index, history=bare_turn.history,
        )
    assert bare.paused is False
    assert bare.intent.kind == "continue"
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "成都"
    assert state["origin"]["status"] == "unknown"


@pytest.mark.asyncio
async def test_explicit_replacement_updates_current_topic_without_pause(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "explicit-replace"
    cid, topic = await _seed_chengdu_topic(store, user, start_date="2026-12-21")
    turn = await store.begin_turn(user, cid, "换成杭州吧")
    resolved = await TurnResolver(
        store,
        ScriptedLLM([_resolver_reply(rewritten="成都行程改成杭州")]),
    ).resolve(
        user, cid, message="换成杭州吧",
        turn_index=turn.turn_index, history=turn.history,
    )
    assert resolved.paused is False
    assert resolved.topic_id == topic["topic_id"]
    assert resolved.intent.trace["deterministic_replacement"] == "杭州"
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "杭州"
    assert state["start_date"]["value"] == "2026-12-21"


@pytest.mark.asyncio
async def test_non_overlapping_destination_creates_new_topic_without_pause(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "non-overlap"
    cid, old_topic = await _seed_chengdu_topic(store, user, start_date="2026-12-21")
    turn = await store.begin_turn(user, cid, "12月28日去杭州")
    resolved = await TurnResolver(
        store,
        ScriptedLLM([_resolver_reply(kind="new_topic", rewritten="12月28日去杭州")]),
    ).resolve(
        user, cid, message="12月28日去杭州",
        turn_index=turn.turn_index, history=turn.history,
    )
    assert resolved.paused is False
    assert resolved.topic_id != old_topic["topic_id"]
    state = (await store.current_context(user, cid))["travel_state"]
    assert state["dest"]["value"] == "杭州"
    assert state["start_date"]["value"] == "2026-12-28"


@pytest.mark.asyncio
async def test_new_planning_topic_persists_heuristic_destination(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "planning-new-topic"
    message = "帮我规划成都 3 天行程，2 个人，住春熙路附近，节奏轻松一点"
    turn = await store.begin_turn(user, None, message)
    resolved = await TurnResolver(
        store,
        ScriptedLLM([_resolver_reply(kind="new_topic", rewritten=message)]),
    ).resolve(
        user,
        turn.conversation_id,
        message=message,
        turn_index=turn.turn_index,
        history=turn.history,
    )

    assert resolved.paused is False
    assert resolved.intent.kind == "new_topic"
    assert resolved.topic is not None
    assert resolved.topic["title"] == "成都旅行"
    context = await store.current_context(user, turn.conversation_id)
    assert context["trip_destinations"] == ["成都"]
    state = context["travel_state"]
    assert state["dest"]["value"] == "成都"
    assert state["days"]["value"] == 3
    resolver_ctx = await store.resolver_context(user, turn.conversation_id)
    assert resolver_ctx.current_topic is not None
    assert resolver_ctx.current_topic["destinations"] == ["成都"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2027年12月30日", date(2027, 12, 30)),
        ("2028年1月1日", date(2028, 1, 1)),
        ("2027年1月10日", date(2027, 1, 10)),
        ("2027-12-30", date(2027, 12, 30)),
    ],
)
def test_parse_date_value_honors_explicit_chinese_year(text, expected):
    """明确写了年份就必须用该年份，不能把 2027年 当成今天年份推算。"""
    assert parse_date_value(text, date(2026, 12, 23)) == expected


def test_parse_date_value_rejects_invalid_explicit_chinese_year():
    assert parse_date_value("2027年2月30日", date(2026, 12, 23)) is None


def test_parse_route_flags_conflicting_province_city_mentions():
    route = parse_route("从北京出发，去浙江省上海市和成都玩5天")
    assert route.origin == "北京"
    assert "上海" not in route.mentioned
    assert route.invalid_mentions == ("浙江省上海市",)
    assert find_destination("去浙江省上海市") is None
    assert find_mentioned_city("浙江省上海市") is None

    valid = parse_route("从北京去广东省广州市和成都")
    assert "广州" in valid.mentioned
    assert valid.invalid_mentions == ()

    # 并列城市不能被误判成省名+城市冲突
    adjacent = parse_route("10天假期想去北京上海广州，成都出发")
    assert set(adjacent.mentioned) == {"北京", "上海", "广州", "成都"}
    assert adjacent.invalid_mentions == ()

def test_heuristic_followup_never_infers_origin_as_destination():
    params = _heuristic_params(
        "我想玩5天吧，下周一出发从杭州出发，我想都尝试一下 预算5k",
        date(2026, 12, 10),
    )
    assert "dest" not in params
    assert params == {
        "origin": "杭州",
        "start_date": "2026-12-14",
        "days": 5,
        "budget_cny": 5000,
    }
