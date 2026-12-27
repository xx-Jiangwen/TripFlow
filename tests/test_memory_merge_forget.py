"""Slices 5-6: semantic merge questions and the forget command (fakes only)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import get_agent_runner
from src.api import app
from src.llm import LLMResponse
from src.memory.expiry import utcnow
from src.memory.maintenance import run_maintenance
from src.memory.merge import (
    MERGE_CONFLICT_OPTIONS,
    MERGE_SAME_OPTIONS,
    find_merge_candidates,
    insert_merge_question,
)
from src.memory.rules import (
    ExplicitMemory,
    forget_requests,
    unsuppress_categories,
)
from src.memory.search import ElasticSearchIndex
from src.memory.semantic_llm import parse_memories_with_llm
from src.memory.store import MemoryStore
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, parse_sse

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


async def _sql(pool, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(sql, args)
                try:
                    rows = [dict(row) for row in await cur.fetchall()]
                except Exception:
                    rows = []
            await conn.commit()
            return rows
        finally:
            await conn.rollback()


class FakeMergeSearch:
    def __init__(self, hits: dict[str, list[tuple[str, float]]]):
        self.hits = hits
        self.calls: list[dict[str, Any]] = []

    async def find_similar_memory(
        self, user_id: str, text: str, *, category: str, scope: str,
        trip_id: str | None, k: int = 3,
    ) -> list[tuple[str, float]]:
        self.calls.append({
            "user_id": user_id, "text": text, "category": category,
            "scope": scope, "trip_id": trip_id, "k": k,
        })
        return list(self.hits.get(text, []))[:k]


class FakeRelationLLM:
    def __init__(self, relation: Any = "same", *, fail: bool = False,
                 raw: Any = None):
        self.relation = relation
        self.fail = fail
        self.raw = raw
        self.calls: list[dict[str, Any]] = []

    async def chat_messages(self, messages, **kwargs):
        payload = json.loads(messages[1]["content"])
        self.calls.append(payload)
        if self.fail:
            raise RuntimeError("relation down")
        if self.raw is not None:
            return LLMResponse(content=self.raw if isinstance(self.raw, str)
                               else json.dumps(self.raw, ensure_ascii=False))
        existing = payload.get("existing") or []
        if callable(self.relation):
            relation = self.relation(payload)
        else:
            relation = self.relation
        return LLMResponse(content=json.dumps({
            "relations": [
                {
                    "id": item["id"],
                    "relation": relation,
                    "reason": "按语义和极性判断。",
                }
                for item in existing
            ],
        }, ensure_ascii=False))


async def _seed_item(pool, user_id: str, category: str, value: Any, *,
                     source: str = "user_explicit", status: str = "active",
                     scope: str = "global", trip_id: str | None = None,
                     evidence: dict[str, Any] | None = None,
                     updated_at: datetime | None = None):
    store = MemoryStore(pool)
    item = await store.create(
        user_id, category=category, value=value, source=source,
        status=status, scope=scope, trip_id=trip_id,
        evidence=evidence or {"quote": "q"},
    )
    if updated_at is not None:
        await _sql(
            pool, "UPDATE memory_items SET updated_at=%s WHERE id=%s",
            (updated_at, item.id),
        )
        item = await store.get(user_id, item.id)
    return item


async def _pair(pool, user_id: str, *, category: str = "diet",
                value_a: Any = None, value_b: Any = None,
                scope: str = "global", trip_id: str | None = None):
    now = utcnow()
    value_a = value_a if value_a is not None else {"restriction": "海鲜"}
    value_b = value_b if value_b is not None else {"restriction": "虾"}
    a = await _seed_item(
        pool, user_id, category, value_a, scope=scope, trip_id=trip_id,
        evidence={"quote": "old quote", "quotes": ["old quote"]},
        updated_at=now - timedelta(days=2),
    )
    b = await _seed_item(
        pool, user_id, category, value_b, scope=scope, trip_id=trip_id,
        evidence={"quote": "new quote", "quotes": ["new quote"]},
        updated_at=now - timedelta(days=1),
    )
    return a, b


async def _insert_open_question(pool, user_id: str, kind: str, a, b):
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                row = await insert_merge_question(
                    cur, user_id, kind, a, b, now=utcnow(),
                )
            await conn.commit()
            return row
        except BaseException:
            await conn.rollback()
            raise


def _semantic(**overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "near": 0.40,
        "same": 0.86,
        "llm_parse": False,
        "llm_relation": True,
        "merge_pairs_per_run": 5,
    }
    cfg.update(overrides)
    return cfg


# ---------------------------------------------------------------------------
# Slice 5: candidates, classification, questions, answers, stale/cooldown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_merge_candidates_dry_run_pair_finding_cap_and_no_model_call(trip_pool):
    user_id = "merge-dry-owner"
    now = utcnow()
    a = await _seed_item(
        trip_pool, user_id, "diet", {"restriction": "海鲜"},
        updated_at=now - timedelta(days=3),
    )
    b = await _seed_item(
        trip_pool, user_id, "diet", {"restriction": "虾"},
        updated_at=now - timedelta(days=2),
    )
    c = await _seed_item(
        trip_pool, user_id, "diet", {"restriction": "牛肉"},
        updated_at=now - timedelta(days=1),
    )
    # Unknown canonical keys are never candidates.
    await _seed_item(trip_pool, user_id, "interest", {"name": "寺庙"})
    search = FakeMergeSearch({
        "饮食 不吃 海鲜": [(b.id, 0.90), (c.id, 0.70)],
        "饮食 不吃 虾": [(a.id, 0.90), (c.id, 0.80)],
        "饮食 不吃 牛肉": [(a.id, 0.70), (b.id, 0.80)],
    })
    llm = FakeRelationLLM("same")
    result = await run_maintenance(
        trip_pool, dry_run=True, user_id=user_id, search=search, llm=llm,
        semantic=_semantic(merge_pairs_per_run=2), now=now,
    )
    assert result["dry_run"] is True
    assert result["merge_candidates"] == 2
    assert len(result["candidate_pairs"]) == 2
    assert {pair["category"] for pair in result["candidate_pairs"]} == {"diet"}
    assert all(pair["similarity"] >= 0.40 for pair in result["candidate_pairs"])
    assert llm.calls == []
    rows = await _sql(
        trip_pool, "SELECT id FROM memory_merge_questions WHERE user_id=%s",
        (user_id,),
    )
    assert rows == []

    # Trip-scoped items only pair within the same trip_id.
    trip_a, _ = await _pair(
        trip_pool, "merge-cross-trip", value_a={"description": "温泉"},
        value_b={"description": "滑雪"}, category="interest",
        scope="trip", trip_id="trip-a",
    )
    trip_b = await _seed_item(
        trip_pool, "merge-cross-trip", "interest", {"description": "温泉"},
        scope="trip", trip_id="trip-b",
    )
    crossed = await find_merge_candidates(
        "merge-cross-trip", [trip_a, trip_b],
        search=FakeMergeSearch({
            "兴趣 喜欢 温泉": [(trip_b.id, 0.99)],
        }),
        near=0.40,
    )
    assert crossed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phrase_count", "expected_embed_calls"),
    [(10, 1), (11, 2), (21, 3)],
)
async def test_merge_candidates_batch_embeddings_in_chunks_of_ten(
    phrase_count, expected_embed_calls,
):
    class _Provider:
        model = "fake-embedding"
        dimensions = 3

        def __init__(self):
            self.calls: list[list[str]] = []

        async def embed(self, texts):
            self.calls.append(list(texts))
            return [[1.0, 0.0, 0.0] for _ in texts]

    class _ES:
        def __init__(self):
            self.calls: list[dict[str, Any]] = []

        async def search(self, **kwargs):
            self.calls.append(kwargs)
            return {"hits": {"hits": []}}

    provider = _Provider()
    es = _ES()
    index = ElasticSearchIndex(
        es, names={"memory_items": "test_memory_items"},
        embedding_dimensions=3, embedding_provider=provider,
    )
    index._initialized = True
    items = [
        {
            "id": f"interest-{number}",
            "category": "interest",
            "value": {"description": f"主题{number}"},
            "status": "active",
            "scope": "global",
        }
        for number in range(phrase_count)
    ]

    candidates = await find_merge_candidates(
        "merge-batch-owner", items, search=index, near=0.40,
    )

    assert candidates == []
    assert len(provider.calls) == expected_embed_calls
    assert [len(call) for call in provider.calls] == (
        [10] * (phrase_count // 10)
        + ([phrase_count % 10] if phrase_count % 10 else [])
    )
    assert sum(len(call) for call in provider.calls) == phrase_count
    assert len(es.calls) == phrase_count


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("relation", "expected_kind", "expected_options", "expected_questions"),
    [
        ("same", "same", list(MERGE_SAME_OPTIONS), 1),
        ("compatible", None, None, 0),
        ("conflict", "conflict", list(MERGE_CONFLICT_OPTIONS), 1),
    ],
)
async def test_merge_classification_maps_same_compatible_conflict(
    trip_pool, relation, expected_kind, expected_options, expected_questions,
):
    user_id = f"merge-class-{relation}"
    a, b = await _pair(trip_pool, user_id)
    search = FakeMergeSearch({
        "饮食 不吃 海鲜": [(b.id, 0.90)],
        "饮食 不吃 虾": [(a.id, 0.90)],
    })
    llm = FakeRelationLLM(relation)
    result = await run_maintenance(
        trip_pool, user_id=user_id, search=search, llm=llm,
        semantic=_semantic(merge_pairs_per_run=1), now=utcnow(),
    )
    assert result["merge_candidates"] == 1
    assert result["merge_questions"] == expected_questions
    rows = await _sql(
        trip_pool,
        "SELECT id,kind,item_a,item_b,question,options,status FROM memory_merge_questions "
        "WHERE user_id=%s",
        (user_id,),
    )
    if expected_kind is None:
        assert rows == []
        return
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == expected_kind
    assert row["item_a"] == a.id and row["item_b"] == b.id
    assert row["status"] == "open"
    options = json.loads(row["options"]) if isinstance(row["options"], str) else row["options"]
    assert options == expected_options
    if expected_kind == "same":
        assert row["question"] == (
            "你之前记的是『不吃海鲜』，还记了『不吃虾』。这两条是同一个意思吗？"
        )
    else:
        assert row["question"] == (
            "你之前记的是『不吃海鲜』，还记了『不吃虾』。哪一条对？"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raise", "invalid"])
async def test_merge_classification_failure_or_invalid_output_skips_pair(
    trip_pool, failure,
):
    user_id = f"merge-fail-{failure}"
    a, b = await _pair(trip_pool, user_id)
    search = FakeMergeSearch({
        "饮食 不吃 海鲜": [(b.id, 0.90)],
        "饮食 不吃 虾": [(a.id, 0.90)],
    })
    llm = (
        FakeRelationLLM(fail=True) if failure == "raise"
        else FakeRelationLLM(raw='{"relations":[]}')
    )
    result = await run_maintenance(
        trip_pool, user_id=user_id, search=search, llm=llm,
        semantic=_semantic(merge_pairs_per_run=1), now=utcnow(),
    )
    assert result["merge_questions"] == 0
    rows = await _sql(
        trip_pool, "SELECT id FROM memory_merge_questions WHERE user_id=%s",
        (user_id,),
    )
    assert rows == []


@pytest.mark.asyncio
async def test_merge_question_asked_once_with_30_day_cooldown_and_same_answer(
    trip_pool,
):
    user_id = "merge-asked-owner"
    a, b = await _pair(trip_pool, user_id)
    question = await _insert_open_question(trip_pool, user_id, "same", a, b)
    store = MemoryStore(trip_pool)
    first = await store.claim_open_merge_question(user_id)
    assert first is not None
    assert first["question_id"] == question["id"]
    assert first["relation"] == "merge_same"
    assert first["existing_id"] == a.id and first["new_id"] == b.id
    assert first["options"] == list(MERGE_SAME_OPTIONS)
    assert first["existing_text"] == "不吃海鲜"
    assert first["new_text"] == "不吃虾"
    assert await store.claim_open_merge_question(user_id) is None
    row = await _sql(
        trip_pool,
        "SELECT status,asked_at FROM memory_merge_questions WHERE id=%s",
        (question["id"],),
    )
    assert row[0]["status"] == "asked"
    asked_at = row[0]["asked_at"]
    assert asked_at is not None

    # A second maintenance run must not ask/create the pair again.
    search = FakeMergeSearch({
        "饮食 不吃 海鲜": [(b.id, 0.90)],
        "饮食 不吃 虾": [(a.id, 0.90)],
    })
    llm = FakeRelationLLM("same")
    again = await run_maintenance(
        trip_pool, user_id=user_id, search=search, llm=llm,
        semantic=_semantic(), now=utcnow(),
    )
    assert again["merge_questions"] == 0
    assert llm.calls == []
    count = await _sql(
        trip_pool,
        "SELECT COUNT(*) AS n FROM memory_merge_questions WHERE user_id=%s",
        (user_id,),
    )
    assert count[0]["n"] == 1

    # After 30 days the asked row becomes eligible again and asked_at advances.
    old = utcnow() - timedelta(days=31)
    await _sql(
        trip_pool,
        "UPDATE memory_merge_questions SET asked_at=%s WHERE id=%s",
        (old, question["id"]),
    )
    reasked = await store.claim_open_merge_question(user_id)
    assert reasked is not None and reasked["question_id"] == question["id"]
    newer = await _sql(
        trip_pool,
        "SELECT asked_at FROM memory_merge_questions WHERE id=%s",
        (question["id"],),
    )
    assert newer[0]["asked_at"] > old

    answered = await store.resolve_memory_choice(user_id, reasked, "同一个意思")
    assert answered.answered is True
    assert answered.archived == [b.id]
    assert (await store.get(user_id, b.id)).status == "archived"
    b_after = await store.get(user_id, b.id)
    assert b_after.evidence["merged_into"] == a.id
    a_after = await store.get(user_id, a.id)
    assert a_after.status == "active"
    assert a_after.evidence["quotes"] == ["old quote", "new quote"]
    q_after = await _sql(
        trip_pool, "SELECT status FROM memory_merge_questions WHERE id=%s",
        (question["id"],),
    )
    assert q_after[0]["status"] == "resolved"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "choice", "archived_side"),
    [
        ("same", "两条都留", None),
        ("conflict", "保留旧的", "b"),
        ("conflict", "保留新的", "a"),
        ("conflict", "两条都留", None),
    ],
)
async def test_merge_answers_update_rows_and_question_status(
    trip_pool, kind, choice, archived_side,
):
    user_id = f"merge-answer-{kind}-{choice}"
    a, b = await _pair(trip_pool, user_id)
    question = await _insert_open_question(trip_pool, user_id, kind, a, b)
    store = MemoryStore(trip_pool)
    pending = await store.claim_open_merge_question(user_id)
    assert pending is not None
    result = await store.resolve_memory_choice(user_id, pending, choice)
    assert result.answered is True
    if archived_side == "b":
        assert (await store.get(user_id, b.id)).status == "archived"
        assert (await store.get(user_id, a.id)).status == "active"
        expected_status = "resolved"
    elif archived_side == "a":
        assert (await store.get(user_id, a.id)).status == "archived"
        assert (await store.get(user_id, b.id)).status == "active"
        expected_status = "resolved"
    else:
        assert (await store.get(user_id, a.id)).status == "active"
        assert (await store.get(user_id, b.id)).status == "active"
        expected_status = "dismissed"
    q = await _sql(
        trip_pool, "SELECT status FROM memory_merge_questions WHERE id=%s",
        (question["id"],),
    )
    assert q[0]["status"] == expected_status


@pytest.mark.asyncio
async def test_merge_question_marked_stale_when_item_no_longer_active(trip_pool):
    user_id = "merge-stale-owner"
    a, b = await _pair(trip_pool, user_id)
    question = await _insert_open_question(trip_pool, user_id, "same", a, b)
    store = MemoryStore(trip_pool)
    await store.archive(user_id, b.id)
    result = await run_maintenance(trip_pool, user_id=user_id, now=utcnow())
    assert result["merge_question_stale"] == 1
    rows = await _sql(
        trip_pool,
        "SELECT status FROM memory_merge_questions WHERE id=%s",
        (question["id"],),
    )
    assert rows[0]["status"] == "stale"
    assert await store.claim_open_merge_question(user_id) is None


@pytest.mark.asyncio
async def test_semantic_merge_flags_off_or_no_llm_produces_no_questions(trip_pool):
    user_id = "merge-flags-off-owner"
    a, b = await _pair(trip_pool, user_id)
    search = FakeMergeSearch({
        "饮食 不吃 海鲜": [(b.id, 0.90)],
        "饮食 不吃 虾": [(a.id, 0.90)],
    })
    llm = FakeRelationLLM("same")
    off = await run_maintenance(
        trip_pool, user_id=user_id, search=search, llm=llm,
        semantic=_semantic(llm_relation=False), now=utcnow(),
    )
    assert off["merge_candidates"] == 0
    assert off["merge_questions"] == 0
    assert search.calls == [] and llm.calls == []
    no_llm = await run_maintenance(
        trip_pool, user_id=user_id, search=search, llm=None,
        semantic=_semantic(), now=utcnow(),
    )
    assert no_llm["merge_questions"] == 0
    assert search.calls == [] and llm.calls == []
    rows = await _sql(
        trip_pool, "SELECT id FROM memory_merge_questions WHERE user_id=%s",
        (user_id,),
    )
    assert rows == []


# ---------------------------------------------------------------------------
# Slice 6: forget command, suppression and unsuppress
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("忘掉我的饮食", ("forget", ("diet",))),
        ("删掉忌口", ("forget", ("diet",))),
        ("删除过敏", ("forget", ("diet",))),
        ("忘掉饮食", ("forget", ("diet",))),
        ("清除我的过敏信息", ("forget", ("diet",))),
        ("删除关于饮食的信息", ("forget", ("diet",))),
        ("删掉我的行动能力", ("forget", ("mobility",))),
        ("忘掉我的腿脚", ("forget", ("mobility",))),
        ("清除常住地", ("forget", ("home",))),
        ("删掉我的住址", ("forget", ("home",))),
        ("删掉同行", ("forget", ("companion",))),
        ("忘掉同伴", ("forget", ("companion",))),
        ("清除节奏", ("forget", ("pace",))),
        ("删掉快慢", ("forget", ("pace",))),
        ("忘掉兴趣", ("forget", ("interest",))),
        ("删掉爱好", ("forget", ("interest",))),
        ("别再记我的饮食", ("never", ("diet",))),
        ("别再记我的兴趣", ("never", ("interest",))),
        ("不要再记我的行动能力", ("never", ("mobility",))),
        ("以后别记我的住址", ("never", ("home",))),
        ("别再记录我的住址", ("never", ("home",))),
        (
            "忘掉所有记忆",
            ("forget", ("diet", "mobility", "home", "companion", "pace", "interest")),
        ),
        (
            "删掉我的所有记忆",
            ("forget", ("diet", "mobility", "home", "companion", "pace", "interest")),
        ),
        (
            "删掉所有记忆",
            ("forget", ("diet", "mobility", "home", "companion", "pace", "interest")),
        ),
        (
            "删除全部",
            ("forget", ("diet", "mobility", "home", "companion", "pace", "interest")),
        ),
    ],
)
def test_forget_request_phrase_table(text, expected):
    requests = forget_requests(text)
    assert len(requests) == 1
    assert (requests[0].intent, requests[0].categories) == expected


@pytest.mark.parametrize(
    "text",
    [
        "怎么删掉记忆？",
        "如何删除我的饮食？",
        "我朋友不吃辣",
        "我朋友的饮食",
        "他忘掉我的饮食",
        "删除我的饮食吗？",
        "帮我删掉不喜欢的景点",
        "删除我喜欢的餐厅",
        "删掉这个城市",
        "把我不喜欢的那家店删掉",
        "清除我吃的东西",
        "删除走路",
        "忘掉住哪",
        "清除我的城市",
        "删除和谁",
        "清除喜欢",
    ],
)
def test_forget_requests_ignore_questions_and_third_persons(text):
    assert forget_requests(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("可以记我的饮食了", ("diet",)),
        ("恢复记录我的饮食", ("diet",)),
        ("可以记我的兴趣了", ("interest",)),
        ("恢复记录我的兴趣", ("interest",)),
        ("恢复记录我的所有记忆", ("diet", "mobility", "home", "companion", "pace", "interest")),
        ("怎么可以记我的饮食了？", ()),
    ],
)
def test_unsuppress_phrases(text, expected):
    assert unsuppress_categories(text) == expected


@pytest.mark.asyncio
async def test_forget_archives_active_and_proposed_with_counts_and_note(trip_pool):
    user_id = "forget-store-owner"
    store = MemoryStore(trip_pool)
    active_diet = await store.create(
        user_id, category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active",
    )
    proposal_diet = await store.propose(
        user_id, category="diet", value={"restriction": "牛肉"},
        evidence="我不吃牛肉", user_text="我不吃牛肉",
    )
    active_mobility = await store.create(
        user_id, category="mobility", value={"limitation": "走太久"},
        source="user_explicit", status="active",
    )
    outcome = await store.apply_forget_requests(user_id, "别再记我的饮食")
    assert outcome.archived_count == 2
    assert set(outcome.archived_ids) == {active_diet.id, proposal_diet.id}
    assert outcome.categories == ("diet",)
    assert outcome.never_categories == ("diet",)
    assert outcome.notes == [
        '已按你的要求不再记录 饮食，共归档 2 条。可以在"我的偏好"的已归档里恢复或彻底删除。'
    ]
    for memory_id in (active_diet.id, proposal_diet.id):
        row = await store.get(user_id, memory_id)
        assert row.status == "archived"
        assert row.evidence["forgotten"]["reason"] == "user_requested"
    assert (await store.get(user_id, active_mobility.id)).status == "active"
    assert await store.suppressed_categories(user_id) == {"diet"}

    forget_only = await store.apply_forget_requests(user_id, "忘掉我的行动能力")
    assert forget_only.archived_count == 1
    assert forget_only.notes == [
        '已归档 1 条 行动能力 记忆。可以在"我的偏好"的已归档里恢复或彻底删除。'
    ]
    assert await store.suppressed_categories(user_id) == {"diet"}


@pytest.mark.asyncio
async def test_suppression_blocks_rules_parse_and_propose_and_unsuppress_paths(
    trip_pool,
):
    user_id = "suppression-owner"
    store = MemoryStore(trip_pool)
    await store.apply_forget_requests(user_id, "别再记我的饮食")
    assert await store.suppressed_categories(user_id) == {"diet"}

    outcome = await store.apply_explicit_detailed(user_id, "我不吃牛肉")
    assert outcome.applied == []
    assert outcome.suppressed_categories == ["diet"]
    assert any(note["relation"] == "suppressed" for note in outcome.trace)

    parsed_memory = ExplicitMemory(
        category="diet", value={"restriction": "牛肉"}, evidence="我不吃牛肉",
    )
    outcome_parsed = await store.apply_explicit_detailed(
        user_id, "我不吃牛肉", parsed_statements=[parsed_memory],
    )
    assert outcome_parsed.applied == []
    assert outcome_parsed.suppressed_categories == ["diet"]

    assert await store.propose(
        user_id, category="diet", value={"restriction": "牛肉"},
        evidence="我不吃牛肉", user_text="我不吃牛肉",
    ) is None

    parse_llm = FakeParseLLM({
        "memories": [{
            "category": "diet", "value": "牛肉", "polarity": "positive",
            "evidence": "牛肉我可以吃",
        }],
    })
    assert await parse_memories_with_llm(
        parse_llm, "牛肉我可以吃", excluded_categories={"diet"},
    ) == []
    assert parse_llm.calls == 1

    unsuppressed = await store.apply_forget_requests(user_id, "可以记我的饮食了")
    assert unsuppressed.unsuppressed_categories == ("diet",)
    assert await store.suppressed_categories(user_id) == set()
    written = await store.apply_explicit_detailed(user_id, "我不吃牛肉")
    assert len(written.applied) == 1
    assert written.applied[0].status == "active"

    # Same-turn forget blocks the statement once, but only `never` suppresses
    # future turns.
    same_turn_user = "forget-same-turn-owner"
    await store.apply_forget_requests(same_turn_user, "忘掉我的兴趣")
    forget = await store.apply_forget_requests(
        same_turn_user, "忘掉我的兴趣，我喜欢登山",
    )
    blocked = await store.apply_explicit_detailed(
        same_turn_user, "忘掉我的兴趣，我喜欢登山",
        blocked_categories=set(forget.categories),
    )
    assert blocked.applied == []
    assert blocked.blocked_categories == ["interest"]
    # A later turn may record the explicit interest again because forget is
    # not a suppression.
    later = await store.apply_explicit_detailed(same_turn_user, "我喜欢登山")
    assert len(later.applied) == 1 and later.applied[0].category == "interest"


class FakeParseLLM:
    def __init__(self, raw: Any):
        self.raw = raw
        self.calls = 0

    async def chat_messages(self, messages, **kwargs):
        self.calls += 1
        return LLMResponse(content=json.dumps(self.raw, ensure_ascii=False))


@pytest_asyncio.fixture
async def api_pool(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    previous_index = getattr(app.state, "search_index", None)
    app.state.trip_pool = trip_pool
    app.state.search_index = None
    app.dependency_overrides.clear()
    try:
        yield trip_pool
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous
        app.state.search_index = previous_index


async def _install_runner(*, main_script: list[Any], resolver_script: list[Any],
                          memory_llm: Any = None):
    registry = await PluginRegistry().load()
    resolver = ScriptedLLM(list(resolver_script))
    main = ScriptedLLM(list(main_script))
    runner = AgentRunner(
        main, PluginHost(registry), AgentConfig(),
        resolver_llm=resolver,
        memory_llm=memory_llm or ScriptedLLM([json.dumps({"memories": []})] * 10),
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    return runner, resolver, main


def _intent(
    message: str, preference_candidates: list[dict[str, Any]] | None = None,
) -> str:
    return json.dumps({
        "intent": "continue", "topic_target": "current", "topic_id": None,
        "rewritten": message, "patches": [], "clarification": None,
        "confidence": 0.95, "evidence": [], "guide_queries": [], "related": [],
        "needs_history": False,
        "preference_candidates": preference_candidates or [],
    }, ensure_ascii=False)


async def _post(message: str, user: str, session_id: str | None = None):
    payload: dict[str, Any] = {"message": message}
    if session_id:
        payload["session_id"] = session_id
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json=payload,
        )
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def _event(events, name):
    return [data for name_, data in events if name_ == name]


@pytest.mark.asyncio
async def test_merge_question_emitted_at_turn_and_answer_is_host_only(api_pool):
    user_id = "merge-api-owner"
    a, b = await _pair(api_pool, user_id)
    await _insert_open_question(api_pool, user_id, "conflict", a, b)
    runner, resolver, main = await _install_runner(
        main_script=["好的。"],
        resolver_script=[_intent("你好")],
    )
    first = await _post("你好", user_id)
    assert _event(first, "need_input") == [{
        "question": "你之前记的是『不吃海鲜』，还记了『不吃虾』。哪一条对？",
        "options": ["保留旧的", "保留新的", "两条都留"],
        "field": "memory",
            "input_type": "text",
    }]
    cid = _event(first, "session")[0]["session_id"]
    assert len(main.calls) == 1 and len(resolver.calls) == 1
    assert await MemoryStore(api_pool).claim_open_merge_question(user_id) is None

    second = await _post("保留旧的", user_id, cid)
    assert _event(second, "done") == [{"reason": "completed"}]
    assert len(main.calls) == 1 and len(resolver.calls) == 1
    confirmation = "".join(
        data.get("delta", "") for data in _event(second, "text_delta")
    )
    assert "已保留旧的记忆" in confirmation
    store = MemoryStore(api_pool)
    assert (await store.get(user_id, a.id)).status == "active"
    assert (await store.get(user_id, b.id)).status == "archived"


@pytest.mark.asyncio
async def test_forget_chat_note_same_turn_block_and_unsuppress_over_api(api_pool):
    user_id = "forget-api-owner"
    store = MemoryStore(api_pool)
    existing = await store.create(
        user_id, category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active",
    )
    runner, resolver, main = await _install_runner(
        main_script=["好的。", "好的。", "好的。"],
        resolver_script=[
            _intent("别再记我的饮食，我不吃牛肉", [{
                "category": "diet",
                "value": {"restriction": "牛肉"},
                "evidence": {"quote": "我不吃牛肉", "source": "user"},
                "confidence": 0.95,
                "explicit": True,
                "correction": False,
            }]),
            _intent("可以记我的饮食了"),
            _intent("我不吃牛肉", [{
                "category": "diet",
                "value": {"restriction": "牛肉"},
                "evidence": {"quote": "我不吃牛肉", "source": "user"},
                "confidence": 0.95,
                "explicit": True,
                "correction": False,
            }]),
        ],
    )
    events = await _post("别再记我的饮食，我不吃牛肉", user_id)
    text = "".join(data.get("delta", "") for data in _event(events, "text_delta"))
    assert "已按你的要求不再记录" not in text
    assert '可以在"我的偏好"的已归档里' not in text
    session_id = _event(events, "session")[0]["session_id"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        detail = await client.get(
            f"/api/agent/conversations/{session_id}",
            headers={**HEADERS, "X-User-Id": user_id},
        )
    assert detail.status_code == 200, detail.text
    assistant_text = "\n".join(
        str(message.get("text") or "")
        for message in detail.json()["messages"]
        if message.get("role") == "assistant"
    )
    assert "已按你的要求不再记录" not in assistant_text
    assert '可以在"我的偏好"的已归档里' not in assistant_text
    active = await store.list_items(user_id, status="active")
    assert all(item.category != "diet" for item in active)
    assert await store.suppressed_categories(user_id) == {"diet"}
    assert (await store.get(user_id, existing.id)).status == "archived"

    second = await _post("可以记我的饮食了", user_id)
    assert _event(second, "done") == [{"reason": "completed"}]
    assert await store.suppressed_categories(user_id) == set()
    third = await _post("我不吃牛肉", user_id)
    assert _event(third, "done") == [{"reason": "completed"}]
    active = await store.list_items(user_id, status="active")
    assert any(
        item.category == "diet" and item.value == {"restriction": "牛肉"}
        for item in active
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        headers = {**HEADERS, "X-User-Id": user_id}
        lists = await client.get("/api/memory/suppressions", headers=headers)
        assert lists.json() == {"suppressions": []}
        await store.apply_forget_requests(user_id, "别再记我的兴趣")
        listed = await client.get("/api/memory/suppressions", headers=headers)
        assert listed.json()["suppressions"][0]["category"] == "interest"
        restored = await client.delete(
            "/api/memory/suppressions/interest", headers=headers,
        )
        assert restored.json() == {"restored": True, "category": "interest"}
        assert await store.suppressed_categories(user_id) == set()
