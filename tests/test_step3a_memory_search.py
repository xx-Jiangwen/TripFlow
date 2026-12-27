"""Step 3a acceptance: memory tiers, corrections, outbox, history, isolation."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent.builtin_tools import history_search
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import get_agent_runner
from src.agent.store import MySQLConversationStore
from src.agent.transcript import assemble_topic_context
from src.api import app
from src.memory.rules import default_scope
from src.memory.extraction import extract_after_reply, wait_background_extractions
from src.memory.search import (
    ElasticSearchIndex,
    OutboxWorker,
    document_for,
)
from src.memory.store import MemoryStore
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from scripts.reindex_from_mysql import reindex
from tests.agent_fakes import ScriptedLLM, parse_sse

HEADERS = {"X-Requested-With": "XMLHttpRequest", "X-User-Id": "step3a"}


class _FakeIndices:
    def __init__(self, es: "_FakeES"):
        self.es = es

    async def exists(self, *, index: str) -> bool:
        return index in self.es.data

    async def create(self, *, index: str, **_: Any) -> None:
        self.es.created.append(index)
        self.es.data.setdefault(index, {})

    async def delete(self, *, index: str) -> None:
        self.es.data.pop(index, None)

    async def refresh(self, *, index: str) -> None:
        return None


class _FakeES:
    def __init__(self):
        self.data: dict[str, dict[str, dict[str, Any]]] = {}
        self.created: list[str] = []
        self.queries: list[dict[str, Any]] = []
        self.indices = _FakeIndices(self)

    async def index(self, *, index: str, id: str, document: dict[str, Any],
                    refresh: bool = False) -> None:
        self.data.setdefault(index, {})[id] = copy.deepcopy(document)

    async def delete(self, *, index: str, id: str, refresh: bool = False) -> None:
        from elasticsearch import NotFoundError

        if self.data.get(index, {}).pop(id, None) is None:
            raise NotFoundError("missing", meta=None, body=None)

    async def search(self, *, index: str, query: dict[str, Any], size: int,
                     **_: Any) -> dict[str, Any]:
        self.queries.append({"index": index, "query": copy.deepcopy(query), "size": size})
        bool_query = query.get("bool") or {}
        hits = []
        for doc_id, document in self.data.get(index, {}).items():
            filters = bool_query.get("filter") or (
                bool_query.get("filter") if isinstance(bool_query.get("filter"), list) else []
            )
            if isinstance(filters, dict):
                filters = [filters]
            if not all(
                document.get(next(iter(item["term"]))) == next(iter(item["term"].values()))
                for item in filters if isinstance(item, dict) and "term" in item
            ):
                continue
            must = bool_query.get("must") or []
            if isinstance(must, dict):
                must = [must]
            terms = [
                str(next(iter(item["match"].values())).get("query", ""))
                for item in must if isinstance(item, dict) and "match" in item
            ]
            content = str(document.get("content") or "")
            if any(term and term not in content for term in terms):
                continue
            hits.append({"_id": doc_id, "_source": copy.deepcopy(document)})
        hits.sort(
            key=lambda hit: (
                hit["_source"].get("turn_index", 0),
                hit["_source"].get("updated_at") or "",
            ),
            reverse=True,
        )
        return {"hits": {"hits": hits[:size]}}


class _BrokenES(_FakeES):
    async def search(self, **_: Any) -> dict[str, Any]:
        raise ConnectionError("down")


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


@pytest.mark.asyncio
async def test_write_tiers_scope_sensitive_proposal_and_correction(trip_pool):
    store = MemoryStore(trip_pool)
    conversation = MySQLConversationStore(trip_pool)
    turn = await conversation.begin_turn("memory-owner", None, "我不吃海鲜")
    topic = await conversation.create_topic(
        "memory-owner", turn.conversation_id, turn_index=turn.turn_index,
        title="东京", destination="东京",
    )

    diet = await store.apply_semantic_preferences(
        "memory-owner",
        [{
            "category": "diet",
            "value": {"restriction": "海鲜"},
            "evidence": {"quote": "我不吃海鲜", "source": "user"},
            "confidence": 0.95,
            "explicit": True,
            "correction": False,
        }],
        user_text="我不吃海鲜",
        conversation_id=turn.conversation_id, turn_index=turn.turn_index,
        trip_id=topic["trip_id"],
    )
    pace = await store.apply_semantic_preferences(
        "memory-owner",
        [{
            "category": "pace",
            "value": {"preference": "慢"},
            "evidence": {"quote": "这次不想太累", "source": "user"},
            "confidence": 0.95,
            "explicit": True,
            "correction": False,
        }],
        user_text="这次不想太累",
        conversation_id=turn.conversation_id, turn_index=turn.turn_index,
        trip_id=topic["trip_id"],
    )
    await store.apply_semantic_preferences(
        "memory-owner",
        [{
            "category": "interest",
            "value": {"description": "寺庙"},
            "evidence": {"quote": "总选寺庙", "source": "user"},
            "confidence": 0.7,
            "explicit": False,
            "correction": False,
        }],
        user_text="帮我安排东京，总选寺庙",
        conversation_id=turn.conversation_id, turn_index=turn.turn_index,
        trip_id=topic["trip_id"],
    )
    inferred = next(
        (item for item in await store.list_items("memory-owner", status="proposed")
         if item.category == "interest"),
        None,
    )
    rejected_sensitive = await store.apply_semantic_preferences(
        "memory-owner",
        [{
            "category": "mobility",
            "value": {"wheelchair": True},
            "evidence": {"quote": "可能需要轮椅", "source": "user"},
            "confidence": 0.95,
            "explicit": True,
            "correction": False,
        }],
        user_text="可能需要轮椅",
        conversation_id=turn.conversation_id, turn_index=turn.turn_index,
        trip_id=topic["trip_id"],
    )
    accepted_sensitive = await store.apply_semantic_preferences(
        "memory-owner",
        [{
            "category": "mobility",
            "value": {"limitation": "走不了太久"},
            "evidence": {"quote": "我走不了太久", "source": "user"},
            "confidence": 0.9,
            "explicit": False,
            "correction": False,
        }],
        user_text="我走不了太久",
        conversation_id=turn.conversation_id, turn_index=turn.turn_index,
        trip_id=topic["trip_id"],
    )

    assert diet.applied[0].scope == "global"
    assert diet.applied[0].status == "active"
    assert diet.applied[0].source == "user_explicit"
    assert pace.applied[0].scope == "trip"
    assert pace.applied[0].trip_id == topic["trip_id"]
    assert inferred is not None and inferred.status == "proposed"
    assert rejected_sensitive.applied == []
    assert rejected_sensitive.trace[0]["reason"] == "typed_preference_validation_failed"
    proposed = await store.list_items("memory-owner", status="proposed")
    accepted = next(item for item in proposed if item.category == "mobility")
    assert accepted.value == {"limitation": "走太久"}
    assert accepted.source == "inferred"
    assert accepted_sensitive.applied == []
    assert default_scope("unknown-date") == "trip"

    active = await store.active_for_context(
        "memory-owner", trip_id=topic["trip_id"],
        query="东京行程", search=None,
    )
    active_ids = {item.id for item in active}
    assert diet.applied[0].id in active_ids and pace.applied[0].id in active_ids
    assert inferred.id not in active_ids and accepted.id not in active_ids

    corrected = await store.apply_semantic_preferences(
        "memory-owner",
        [{
            "category": "diet",
            "value": {"accepts": "海鲜"},
            "evidence": {"quote": "我其实能吃海鲜了", "source": "user"},
            "confidence": 0.95,
            "explicit": True,
            "correction": True,
        }],
        user_text="我其实能吃海鲜了",
        conversation_id=turn.conversation_id, turn_index=turn.turn_index + 1,
        trip_id=topic["trip_id"],
    )
    old = await store.get("memory-owner", diet.applied[0].id)
    assert old.status == "archived"
    assert any(
        item.value.get("accepts") == "海鲜" for item in corrected.applied
    )


@pytest.mark.asyncio
async def test_api_explicit_memory_is_active_injected_and_acknowledged(api_pool):
    registry = await PluginRegistry().load()
    resolver = ScriptedLLM([json.dumps({
        "intent": "new_trip", "topic_target": "new", "topic_id": None,
        "rewritten": "我不吃海鲜，帮我安排东京",
        "patches": [], "clarification": None, "confidence": 0.95,
        "evidence": [], "guide_queries": [], "related": [],
        "needs_history": False,
        "preference_candidates": [{
            "category": "diet",
            "value": {"restriction": "海鲜"},
            "evidence": {"quote": "我不吃海鲜", "source": "user"},
            "confidence": 0.95,
            "explicit": True,
            "correction": False,
        }],
    }, ensure_ascii=False)])
    main = ScriptedLLM(["好的，会避开你过敏的食物。"])
    extractor = ScriptedLLM([])
    runner = AgentRunner(
        main, PluginHost(registry), AgentConfig(),
        resolver_llm=resolver, memory_llm=extractor,
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": "api-memory"},
            json={"message": "我不吃海鲜，帮我安排东京"},
        )
    assert response.status_code == 200
    events = parse_sse(response.text)
    text = "".join(data.get("delta", "") for name, data in events if name == "text_delta")
    assert "已记住" in text and "海鲜" in text
    serialized_messages = json.dumps(main.calls[0]["messages"], ensure_ascii=False)
    assert "用户长期记忆" in serialized_messages
    assert "海鲜" in serialized_messages
    items = await MemoryStore(api_pool).list_items("api-memory", status="active")
    item = next(item for item in items if item.category == "diet")
    assert item.scope == "global" and item.source == "user_explicit"
    await wait_background_extractions()
    assert extractor.calls == []


@pytest.mark.asyncio
async def test_async_extraction_only_proposes_and_failure_is_non_throw(trip_pool):
    store = MemoryStore(trip_pool)
    model = ScriptedLLM([json.dumps({
        "memories": [{
            "category": "interest",
            "value": {"name": "寺庙"},
            "evidence": "总选寺庙",
        }],
    }, ensure_ascii=False)])
    result = await extract_after_reply(
        store, model, user_id="extract-owner", user_text="都可以，你安排",
        assistant_text="我注意到你总选寺庙，会作为排序参考。",
        conversation_id="conversation", turn_index=2, trip_id="trip",
    )
    assert result.error == "disabled"
    assert result.proposals == []
    assert model.calls == []
    assert await store.list_items("extract-owner", status="proposed") == []

    failed = await extract_after_reply(
        store, ScriptedLLM([RuntimeError("fast model down")]),
        user_id="extract-owner", user_text="我住上海",
        assistant_text="好的", conversation_id="conversation",
        turn_index=3, trip_id="trip",
    )
    assert failed.error == "disabled"
    assert failed.proposals == []


@pytest.mark.asyncio
async def test_host_tools_are_main_only_and_never_plugin_entries():
    registry = await PluginRegistry().load()
    runner = AgentRunner(ScriptedLLM([]), PluginHost(registry), AgentConfig())
    main_tools = {
        item["function"]["name"] if isinstance(item, dict) else item.name
        for item in await runner._tools_for("main")
    }
    child_tools = {
        item["function"]["name"] if isinstance(item, dict) else item.name
        for item in await runner._tools_for("research")
    }
    assert "history_search" in main_tools
    assert "history_search" not in child_tools
    assert "memory_propose" not in main_tools
    assert "memory_propose" not in child_tools
    assert "history_search" not in registry.entries
    assert "memory_propose" not in registry.entries


@pytest.mark.asyncio
async def test_outbox_rollback_worker_es_and_idempotent_reindex(trip_pool, monkeypatch):
    conversation = MySQLConversationStore(trip_pool)
    turn = await conversation.begin_turn("outbox-owner", None, "旧菜单")
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM outbox")
        await conn.commit()

    async def broken_enqueue(*_: Any, **__: Any) -> None:
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr(MemoryStore, "enqueue", staticmethod(broken_enqueue))
    with pytest.raises(RuntimeError):
        await conversation.finish_turn(
            "outbox-owner", turn.conversation_id, turn.turn_index,
            [{"role": "assistant", "content": "不该落库"}],
        )
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT COUNT(*) AS n FROM conversation_messages "
                "WHERE conversation_id=%s AND role='assistant'",
                (turn.conversation_id,),
            )
            assert (await cur.fetchone())["n"] == 0
            await cur.execute("SELECT COUNT(*) AS n FROM outbox")
            assert (await cur.fetchone())["n"] == 0
        await conn.commit()
    monkeypatch.undo()

    await conversation.finish_turn(
        "outbox-owner", turn.conversation_id, turn.turn_index,
        [{"role": "assistant", "content": "上次说的那家店在银座"}],
    )
    fake = _FakeES()
    index = ElasticSearchIndex(fake)
    worker = OutboxWorker(trip_pool, index, batch_size=20)
    await worker.wait_until_idle()
    await index.refresh()
    hits = await index.history_search(
        "outbox-owner", "那家店", limit=10,
    )
    assert len(hits) == 1 and hits[0]["turn_index"] == 1
    assert fake.queries[-1]["query"]["bool"]["filter"][0] == {
        "term": {"user_id": "outbox-owner"},
    }

    first = await reindex(pool=trip_pool, index=index)
    before = copy.deepcopy(fake.data)
    second = await reindex(pool=trip_pool, index=index)
    assert first == second
    assert fake.data == before


@pytest.mark.asyncio
async def test_real_es_test_prefix_round_trip(trip_pool, monkeypatch):
    pytest.importorskip("elasticsearch")
    from elasticsearch import NotFoundError

    prefix = "tripflow_test_step3a_"
    monkeypatch.setenv("TRIPFLOW_ES_INDEX_PREFIX", prefix)
    index = ElasticSearchIndex()
    try:
        try:
            for name in index.names.values():
                if await index.es.indices.exists(index=name):
                    await index.es.indices.delete(index=name)
            await index.ensure_indices()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"ES unavailable: {exc}")
        conversation = MySQLConversationStore(trip_pool)
        turn = await conversation.begin_turn("real-es-owner", None, "想找银座那家面馆")
        await conversation.create_topic(
            "real-es-owner", turn.conversation_id, turn_index=turn.turn_index,
            title="银座美食", destination="东京",
        )
        await MemoryStore(trip_pool).create(
            "real-es-owner", category="pace", value={"preference": "慢节奏"},
            source="user_explicit", status="active", scope="global",
            evidence={"quote": "慢慢逛"},
        )
        await conversation.finish_turn(
            "real-es-owner", turn.conversation_id, turn.turn_index,
            [{"role": "assistant", "content": "银座面馆在四丁目"}],
        )
        worker = OutboxWorker(trip_pool, index, batch_size=50)
        await worker.wait_until_idle()
        await index.refresh()
        hits = await index.history_search("real-es-owner", "银座面馆")
        assert len(hits) == 2
        other = await index.history_search("another-user", "银座面馆")
        assert other == []
        counts = await reindex(pool=trip_pool, index=index)
        assert counts["conv_messages"] == 2
        assert counts["conv_topics"] == 1
        assert counts["memory_items"] == 1
    finally:
        try:
            for name in index.names.values():
                try:
                    await index.es.indices.delete(index=name)
                except NotFoundError:
                    pass
        finally:
            await index.close()


def test_history_search_isolated_and_error_instead_of_empty():
    fake = _FakeES()
    index = ElasticSearchIndex(fake)
    fake.data[index.names["conv_messages"]] = {
        "1": document_for("conv_messages", {
            "id": 1, "user_id": "u1", "conversation_id": "c1",
            "topic_id": "t1", "trip_id": None, "turn_index": 2,
            "seq": 0, "role": "user", "content": "私藏面馆",
            "created_at": "2026-12-09T00:00:00",
        }),
        "2": document_for("conv_messages", {
            "id": 2, "user_id": "u2", "conversation_id": "c2",
            "topic_id": "t2", "trip_id": None, "turn_index": 3,
            "seq": 0, "role": "user", "content": "私藏面馆",
            "created_at": "2026-12-09T00:00:00",
        }),
    }
    hits = __import__("asyncio").run(index.history_search("u1", "面馆"))
    assert len(hits) == 1 and hits[0]["user_id"] == "u1"
    assert fake.queries[-1]["query"]["bool"]["filter"] == [
        {"term": {"user_id": "u1"}},
    ]

    async def run_tool():
        broken = ElasticSearchIndex(_BrokenES())
        return await history_search(
            "面馆", user_id="u1", topic_id=None, searcher=broken,
        )

    outcome = __import__("asyncio").run(run_tool())
    assert outcome.status == "ERROR"
    assert "ERROR" in outcome.content and "没有找到" not in outcome.content


@pytest.mark.asyncio
async def test_needs_history_pre_retrieval_fills_context_layer(api_pool):
    pool = api_pool
    registry = await PluginRegistry().load()
    resolver = ScriptedLLM([json.dumps({
        "intent": "continue", "topic_target": "current", "topic_id": None,
        "rewritten": "上次说的那家面馆叫什么",
        "patches": [], "clarification": None, "confidence": 0.95,
        "evidence": [], "guide_queries": [], "related": [],
        "needs_history": True,
    }, ensure_ascii=False)])
    main = ScriptedLLM(["它在银座。"])

    class Searcher:
        def __init__(self):
            self.calls = []

        async def history_text(self, user_id, query, topic_id=None, limit=10):
            self.calls.append((user_id, query, topic_id))
            return "[第 4 轮 · 用户] 那家面馆在银座"

    searcher = Searcher()
    runner = AgentRunner(
        main, PluginHost(registry), AgentConfig(),
        resolver_llm=resolver, history_searcher=searcher,
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers=HEADERS,
            json={"message": "上次说的那家店呢"},
        )
    assert response.status_code == 200
    assert [call[1] for call in searcher.calls] == ["上次说的那家面馆叫什么"]
    assembled = json.dumps(main.calls[0]["messages"], ensure_ascii=False)
    assert "检索片段" in assembled and "[第 4 轮 · 用户] 那家面馆在银座" in assembled
    assert assembled.index("检索片段") < assembled.index("上次说的那家店呢")
    assert [name for name, _ in parse_sse(response.text)][-1] == "done"


@pytest.mark.asyncio
async def test_privacy_filter_removes_memory_from_tianyi_arguments(trip_pool):
    memory = MemoryStore(trip_pool)
    await memory.apply_explicit("privacy-owner", "我不吃海鲜")
    registry = await PluginRegistry().load()
    outgoing = []
    sentinel = SimpleNamespace(
        is_error=False,
        content=[SimpleNamespace(text='{"result":"ok"}')],
    )

    async def spy(server, tool, args):
        outgoing.append((tool, copy.deepcopy(args)))
        return sentinel

    class Auth:
        async def is_enabled(self, user_id, plugin):
            return True

        async def get_credentials(self, user_id, plugin):
            return {"API_KEY": "not-logged"}

    host = PluginHost(
        registry, call_fn=spy, auth_store=Auth(),
        argument_filter=memory.redact_plugin_arguments,
    )
    await host.call(
        "tianyi_travel__check_flight",
        {
            "ori_cityname": '{"restriction":"海鲜"} 上海',
            "des_cityname": "东京",
            "date": "2026-12-19",
        },
        mount="transport", user_id="privacy-owner",
    )
    serialized = json.dumps(outgoing, ensure_ascii=False)
    assert '"restriction":"海鲜"' not in serialized
    assert "海鲜" not in serialized
    assert "已省略个人偏好" in serialized


@pytest.mark.asyncio
async def test_memory_endpoints_candidates(api_pool):
    store = MemoryStore(api_pool)
    created = []
    for index in range(3):
        created.append(await store.create(
            "step3a", category="pace", value={"preference": "慢节奏"},
            source="user_explicit", status="active", scope="trip",
            trip_id=f"trip-{index}", evidence={"quote": "不想太累"},
        ))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        listing = await client.get("/api/memory", headers=HEADERS)
        candidates = await client.get("/api/memory/candidates", headers=HEADERS)
        assert listing.status_code == 200 and len(listing.json()["items"]) >= 3
        assert candidates.status_code == 200
        candidate = candidates.json()["candidates"][0]
        assert candidate["trip_count"] == 3
        confirmed = await client.post(
            "/api/memory/candidates/confirm", headers=HEADERS,
            json={"candidate_ids": [candidate["id"]]},
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["items"][0]["scope"] == "global"
        patched = await client.patch(
            f"/api/memory/{created[0].id}", headers=HEADERS,
            json={"value": {"preference": "非常慢"}, "expected_version": 1},
        )
        assert patched.status_code == 200
        assert patched.json()["version"] == 2
        archived = await client.delete(
            f"/api/memory/{created[0].id}", headers=HEADERS,
        )
        assert archived.status_code == 200
        assert archived.json()["item"]["status"] == "archived"
        exported = await client.get("/api/memory/export", headers=HEADERS)
        assert exported.status_code == 200
        assert "attachment" in exported.headers["content-disposition"]


def test_context_memory_instruction_and_retrieved_layer_order():
    assembly = assemble_topic_context(
        [],
        system_prompt="base",
        user_message="继续",
        intent=__import__("src.agent.intent", fromlist=["TurnIntent"]).TurnIntent(
            kind="continue", rewritten="继续看东京",
        ),
        current_topic=None,
        memory_context="已生效记忆：不吃海鲜。用到时说明依据。",
        retrieved_snippets="[第 2 轮 · 用户] 银座面馆",
    )
    messages = assembly.messages
    assert messages[0]["content"] == "base"
    assert messages[1]["content"].startswith("已生效记忆")
    retrieved = next(
        index for index, message in enumerate(messages)
        if message["content"].startswith("检索片段")
    )
    assert retrieved < messages.index(
        next(message for message in messages if message["content"] == "继续")
    )
    assert messages[-1]["content"].startswith("TurnIntent：")
