"""W2 unified typed preference path: strict shapes, evidence and decisions."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from src.memory.preferences import PreferenceCandidate, canonicalize_preference
from src.memory.store import MemoryStore


def _candidate(
    category: str,
    value: Any,
    quote: str,
    *,
    explicit: bool = True,
    confidence: float = 0.95,
    correction: bool = False,
) -> dict[str, Any]:
    return {
        "category": category,
        "value": value,
        "evidence": {"quote": quote, "source": "user"},
        "explicit": explicit,
        "confidence": confidence,
        "correction": correction,
    }


@pytest.mark.parametrize(
    ("category", "value"),
    [
        ("companion", {"description": "老人"}),
        ("diet", "海鲜"),
        ("diet", {"restriction": "海鲜", "unexpected": True}),
        ("mobility", {"wheelchair": True}),
        ("pace", {"preference": "非常快"}),
        ("home", {"name": "上海"}),
        ("note", {"text": "你好", "count": 1}),
    ],
)
def test_candidate_schema_rejects_trip_parameters_arbitrary_strings_and_objects(
    category, value,
):
    with pytest.raises(ValidationError):
        PreferenceCandidate.model_validate(_candidate(category, value, "原话"))


def test_interest_list_expands_to_canonical_preferences():
    values = canonicalize_preference("interest", ["博物馆", "摄影"])
    assert [item.value for item in values] == [
        {"description": "博物馆"}, {"description": "摄影"},
    ]
    assert [item.scope for item in values] == ["trip", "trip"]


@pytest.mark.asyncio
async def test_semantic_write_explicit_active_inferred_proposed_and_evidence_gate(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    outcome = await store.apply_semantic_preferences(
        "typed-owner",
        [
            _candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜"),
            _candidate(
                "interest", {"description": "摄影"}, "可能比较喜欢摄影",
                explicit=False, confidence=0.5,
            ),
            _candidate("home", {"description": "上海"}, "助手说住在上海"),
        ],
        user_text="我不吃海鲜，可能比较喜欢摄影",
        conversation_id="typed-conversation",
        turn_index=1,
    )
    active = await store.list_items("typed-owner", status="active")
    proposed = await store.list_items("typed-owner", status="proposed")
    assert [(item.category, item.value) for item in active] == [
        ("diet", {"restriction": "海鲜"}),
    ]
    assert [(item.category, item.value) for item in proposed] == [
        ("interest", {"description": "摄影"}),
    ]
    assert active[0].source == "user_explicit"
    assert active[0].evidence["quote"] == "我不吃海鲜"
    assert any(
        note.get("reason") == "evidence_not_from_user_message"
        for note in outcome.trace
    )


@pytest.mark.asyncio
async def test_same_round_and_cross_round_duplicates_do_not_insert_rows(trip_pool):
    store = MemoryStore(trip_pool)
    candidate = _candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜")
    first = await store.apply_semantic_preferences(
        "dedupe-owner", [candidate, candidate], user_text="我不吃海鲜",
    )
    second = await store.apply_semantic_preferences(
        "dedupe-owner", [candidate], user_text="我不吃海鲜",
    )
    active = await store.list_items("dedupe-owner", status="active")
    assert len(active) == 1
    assert active[0].id in {item.id for item in first.applied}
    assert active[0].id in {item.id for item in second.applied}
    assert len(active[0].evidence["quotes"]) == 2


@pytest.mark.asyncio
async def test_explicit_conflict_is_never_a_silent_overwrite_and_correction_archives(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    await store.apply_semantic_preferences(
        "conflict-pref", [_candidate("home", {"description": "上海"}, "我住在上海")],
        user_text="我住在上海",
    )
    await store.apply_semantic_preferences(
        "conflict-pref", [_candidate("home", {"description": "杭州"}, "我住在杭州")],
        user_text="我住在杭州",
    )
    active = await store.list_items("conflict-pref", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州"}

    await store.apply_semantic_preferences(
        "correction-pref",
        [_candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜")],
        user_text="我不吃海鲜",
    )
    old = (await store.list_items("correction-pref", status="active"))[0]
    corrected = await store.apply_semantic_preferences(
        "correction-pref",
        [_candidate(
            "diet", {"accepts": "海鲜"}, "记错了，我能吃海鲜",
            correction=True,
        )],
        user_text="记错了，我能吃海鲜",
    )
    active_after = await store.list_items("correction-pref", status="active")
    archived = await store.list_items("correction-pref", status="archived")
    assert old.id in corrected.archived
    assert {canonicalize_preference("diet", item.value)[0].key for item in active_after} == {
        "吃 海鲜",
    }
    assert {item.id for item in archived} == {old.id}


@pytest.mark.asyncio
async def test_suppressed_category_and_low_confidence_are_not_activated(trip_pool):
    store = MemoryStore(trip_pool)
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", ("suppressed-pref",))
            await cur.execute(
                "INSERT INTO memory_suppressions (user_id, category) VALUES (%s,%s)",
                ("suppressed-pref", "interest"),
            )
        await conn.commit()
    outcome = await store.apply_semantic_preferences(
        "suppressed-pref",
        [
            _candidate("interest", {"description": "博物馆"}, "我喜欢博物馆"),
            _candidate(
                "diet", {"restriction": "牛肉"}, "我不吃牛肉",
                explicit=True, confidence=0.5,
            ),
        ],
        user_text="我喜欢博物馆，我不吃牛肉",
    )
    assert await store.list_items("suppressed-pref", status="active") == []
    proposed = await store.list_items("suppressed-pref", status="proposed")
    assert [item.category for item in proposed] == ["diet"]
    assert outcome.suppressed_categories == ["interest"]
