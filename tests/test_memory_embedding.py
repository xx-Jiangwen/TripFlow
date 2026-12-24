"""Stage 1 embedding provider, mapping, indexing, recall, and trace tests."""

from __future__ import annotations

import copy
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from src.observability.trace import TurnTrace, use_trace
from src.memory.embedding import (
    DashScopeEmbeddingProvider,
    EmbeddingUnavailable,
    embed_with_trace,
    embedding_config,
    get_embedding_provider,
)
from src.memory.search import (
    ElasticSearchIndex,
    OutboxWorker,
    document_for,
    mapping_for,
)
from src.memory.store import MemoryStore
from scripts.reindex_from_mysql import reindex


class _FakeEmbeddingEndpoint:
    def __init__(self, *, mode: str = "ok"):
        self.mode = mode
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(copy.deepcopy(kwargs))
        if self.mode == "timeout":
            raise TimeoutError("upstream timed out")
        count = len(kwargs["input"])
        if self.mode == "short":
            count -= 1
        dimensions = int(kwargs["dimensions"])
        if self.mode == "dimension":
            dimensions -= 1
        return SimpleNamespace(data=[
            SimpleNamespace(index=index, embedding=[float(index + 1)] * dimensions)
            for index in range(count)
        ])


class _FakeProvider:
    def __init__(
        self,
        *,
        model: str = "fake-embedding",
        dimensions: int = 3,
        vector: list[float] | None = None,
        down: bool = False,
    ):
        self.model = model
        self.dimensions = dimensions
        self.vector = vector or [1.0, 0.0, 0.0]
        self.down = down
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.down:
            raise EmbeddingUnavailable("provider down")
        return [list(self.vector) for _ in texts]


class _FakeIndices:
    def __init__(self, es: "_FakeES"):
        self.es = es
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.put_mappings: list[tuple[str, dict[str, Any]]] = []
        self.deleted: list[str] = []

    async def exists(self, *, index: str) -> bool:
        return index in self.es.mappings

    async def create(self, *, index: str, **kwargs: Any) -> None:
        self.created.append((index, copy.deepcopy(kwargs)))
        self.es.mappings[index] = copy.deepcopy(kwargs.get("mappings") or {})
        self.es.data.setdefault(index, {})

    async def get_mapping(self, *, index: str) -> dict[str, Any]:
        return {
            index: {
                "mappings": copy.deepcopy(self.es.mappings.get(index) or {}),
            },
        }

    async def put_mapping(
        self,
        *,
        index: str,
        properties: dict[str, Any],
    ) -> None:
        self.put_mappings.append((index, copy.deepcopy(properties)))
        self.es.mappings.setdefault(index, {}).setdefault(
            "properties", {},
        ).update(copy.deepcopy(properties))

    async def refresh(self, *, index: str) -> None:
        return None

    async def delete(self, *, index: str) -> None:
        self.deleted.append(index)
        self.es.mappings.pop(index, None)
        self.es.data.pop(index, None)


class _FakeES:
    def __init__(self, mappings: dict[str, Any] | None = None):
        self.mappings: dict[str, Any] = copy.deepcopy(mappings or {})
        self.data: dict[str, dict[str, dict[str, Any]]] = {}
        self.indices = _FakeIndices(self)
        self.search_calls: list[dict[str, Any]] = []

    async def index(
        self,
        *,
        index: str,
        id: str,
        document: dict[str, Any],
        refresh: bool = False,
    ) -> None:
        self.data.setdefault(index, {})[id] = copy.deepcopy(document)

    async def delete(self, *, index: str, id: str, refresh: bool = False) -> None:
        self.data.get(index, {}).pop(id, None)

    async def search(self, **kwargs: Any) -> dict[str, Any]:
        self.search_calls.append(copy.deepcopy(kwargs))
        return {"hits": {"hits": []}}

    async def ping(self) -> bool:
        return True


def _hits(ids: list[str]) -> dict[str, Any]:
    return {
        "hits": {
            "hits": [
                {"_id": item_id, "_source": {"memory_id": item_id}}
                for item_id in ids
            ],
        },
    }


@pytest.fixture(autouse=True)
def _disable_real_embedding_provider(monkeypatch):
    monkeypatch.setenv("TRIPFLOW_EMBEDDING_PROVIDER", "none")


def test_embedding_config_exposes_stage1_keys_and_environment_overrides(
    monkeypatch,
):
    for name in (
        "TRIPFLOW_EMBEDDING_PROVIDER",
        "TRIPFLOW_EMBEDDING_MODEL",
        "TRIPFLOW_EMBEDDING_DIMENSIONS",
        "TRIPFLOW_EMBEDDING_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = embedding_config()
    assert cfg == {
        "provider": "dashscope",
        "model": "text-embedding-v4",
        "dimensions": 1024,
        "timeout_s": 5.0,
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key_env": "DASHSCOPE_API_KEY",
    }

    monkeypatch.setenv("TRIPFLOW_EMBEDDING_PROVIDER", "none")
    monkeypatch.setenv("TRIPFLOW_EMBEDDING_MODEL", "override-model")
    monkeypatch.setenv("TRIPFLOW_EMBEDDING_DIMENSIONS", "64")
    monkeypatch.setenv("TRIPFLOW_EMBEDDING_BASE_URL", "http://embedding.test/v1")
    overridden = embedding_config()
    assert overridden["provider"] == "none"
    assert overridden["model"] == "override-model"
    assert overridden["dimensions"] == 64
    assert overridden["base_url"] == "http://embedding.test/v1"


def test_get_provider_returns_none_with_one_warning_when_disabled_or_key_missing(
    monkeypatch, caplog,
):
    with caplog.at_level(logging.WARNING, logger="tripflow"):
        assert get_embedding_provider({"provider": "none"}) is None
    disabled = [r for r in caplog.records if "provider=none" in r.getMessage()]
    assert len(disabled) == 1

    caplog.clear()
    monkeypatch.delenv("MISSING_EMBEDDING_KEY", raising=False)
    config = {
        "provider": "dashscope",
        "model": "text-embedding-v4",
        "dimensions": 3,
        "timeout_s": 5,
        "base_url": "http://embedding.test/v1",
        "api_key_env": "MISSING_EMBEDDING_KEY",
    }
    with caplog.at_level(logging.WARNING, logger="tripflow"):
        assert get_embedding_provider(config) is None
    missing = [r for r in caplog.records if "MISSING_EMBEDDING_KEY" in r.getMessage()]
    assert len(missing) == 1
    assert "MISSING_EMBEDDING_KEY is not set" in missing[0].getMessage()


@pytest.mark.asyncio
async def test_dashscope_provider_batches_at_most_ten_and_validates_vectors(
    monkeypatch,
):
    monkeypatch.setenv("UNIT_EMBEDDING_KEY", "unit-test-only")
    endpoint = _FakeEmbeddingEndpoint()
    client = SimpleNamespace(embeddings=endpoint)
    config = {
        "provider": "dashscope",
        "model": "text-embedding-v4",
        "dimensions": 4,
        "timeout_s": 5,
        "base_url": "http://embedding.test/v1",
        "api_key_env": "UNIT_EMBEDDING_KEY",
    }
    provider = DashScopeEmbeddingProvider(config, client=client)
    texts = [f"memory-{index}" for index in range(23)]
    vectors = await provider.embed(texts)
    assert [len(call["input"]) for call in endpoint.calls] == [10, 10, 3]
    assert all(call["model"] == "text-embedding-v4" for call in endpoint.calls)
    assert all(call["dimensions"] == 4 for call in endpoint.calls)
    assert len(vectors) == 23 and all(len(vector) == 4 for vector in vectors)

    endpoint.mode = "timeout"
    with pytest.raises(EmbeddingUnavailable):
        await provider.embed(["hello"])
    endpoint.mode = "short"
    with pytest.raises(EmbeddingUnavailable, match="wrong vector count"):
        await provider.embed(["one", "two"])
    endpoint.mode = "dimension"
    with pytest.raises(EmbeddingUnavailable, match="wrong vector dimension"):
        await provider.embed(["one"])

    monkeypatch.delenv("UNIT_EMBEDDING_KEY", raising=False)
    with pytest.raises(EmbeddingUnavailable, match="not set"):
        DashScopeEmbeddingProvider(config, client=client)


@pytest.mark.asyncio
async def test_embedding_trace_is_model_only_span_and_error_status():
    trace = TurnTrace("embedding-user", "message")
    provider = _FakeProvider(model="text-embedding-v4", dimensions=3)
    with use_trace(trace):
        vectors = await embed_with_trace(provider, ["海鲜"])
    summary = trace.summarize()
    assert vectors == [[1.0, 0.0, 0.0]]
    assert summary["llm_calls"] == 0
    assert summary["tool_calls"] == 0
    assert summary["models"] == {}
    assert len(summary["spans"]) == 1
    span = summary["spans"][0]
    assert span["kind"] == "embedding"
    assert span["model"] == "text-embedding-v4"
    assert span["status"] == "OK"
    assert span["duration_ms"] >= 0

    failing = TurnTrace("embedding-user", "message")
    provider.down = True
    with pytest.raises(EmbeddingUnavailable):
        with use_trace(failing):
            await embed_with_trace(provider, ["海鲜"])
    failed_span = failing.summarize()["spans"][0]
    assert failed_span["kind"] == "embedding"
    assert failed_span["status"] == "ERROR"


def test_mapping_adds_dense_vector_field_to_new_memory_index():
    mapping = mapping_for("memory_items", embedding_dimensions=1024)
    assert mapping["mappings"]["properties"]["embedding"] == {
        "type": "dense_vector",
        "dims": 1024,
        "index": True,
        "similarity": "cosine",
    }


@pytest.mark.asyncio
async def test_existing_index_gets_embedding_mapping_without_recreation():
    name = "test_memory_items"
    fake = _FakeES(mappings={
        name: {
            "dynamic": "strict",
            "properties": {"content": {"type": "text"}},
        },
    })
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": name},
        embedding_dimensions=5,
    )
    await index.ensure_indices()
    assert fake.indices.created == []
    assert fake.indices.deleted == []
    assert fake.indices.put_mappings == [(
        name,
        {
            "embedding": {
                "type": "dense_vector",
                "dims": 5,
                "index": True,
                "similarity": "cosine",
            },
        },
    )]


@pytest.mark.asyncio
async def test_embedding_dimension_mismatch_tells_operator_to_reindex():
    name = "test_memory_items"
    fake = _FakeES(mappings={
        name: {
            "properties": {
                "embedding": {
                    "type": "dense_vector",
                    "dims": 4,
                    "index": True,
                    "similarity": "cosine",
                },
            },
        },
    })
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": name},
        embedding_dimensions=8,
    )
    with pytest.raises(RuntimeError, match="reindex"):
        await index.ensure_indices()
    assert fake.indices.created == []
    assert fake.indices.deleted == []
    assert fake.indices.put_mappings == []


async def _create_memory(pool: Any, user_id: str, value: int) -> str:
    item = await MemoryStore(pool).create(
        user_id,
        category="diet",
        value={"restriction": f"食物{value}"},
        source="user_explicit",
        status="active",
        scope="global",
        evidence={"quote": "test"},
    )
    return item.id


@pytest.mark.asyncio
async def test_worker_indexes_memory_with_vector(trip_pool):
    name = "test_memory_items"
    fake = _FakeES()
    provider = _FakeProvider(dimensions=3, vector=[0.2, 0.3, 0.4])
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": name},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    item_id = await _create_memory(trip_pool, "vector-worker", 1)
    worker = OutboxWorker(
        trip_pool, index, batch_size=50, embedding_provider=provider,
    )
    await worker.wait_until_idle()
    document = fake.data[name][item_id]
    assert document["embedding"] == [0.2, 0.3, 0.4]
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_worker_falls_back_without_vector_and_warns_one_per_embedding_outage(
    trip_pool, caplog,
):
    name = "test_memory_items"
    fake = _FakeES()
    provider = _FakeProvider(dimensions=3, down=True)
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": name},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    worker = OutboxWorker(
        trip_pool, index, batch_size=50, embedding_provider=provider,
    )
    first = await _create_memory(trip_pool, "fallback-worker", 1)
    second = await _create_memory(trip_pool, "fallback-worker", 2)

    with caplog.at_level(logging.WARNING, logger="tripflow"):
        await worker.wait_until_idle()
    assert first in fake.data[name] and second in fake.data[name]
    assert "embedding" not in fake.data[name][first]
    assert "embedding" not in fake.data[name][second]
    assert worker.healthy is True and worker.last_error is None
    warnings = [
        record for record in caplog.records
        if "indexing memory without vectors" in record.getMessage()
    ]
    assert len(warnings) == 1

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT processed_at, attempts FROM outbox WHERE aggregate_id IN (%s, %s)",
                (first, second),
            )
            rows = await cur.fetchall()
        await conn.commit()
    assert all(row["processed_at"] is not None and row["attempts"] == 1 for row in rows)

    provider.down = False
    third = await _create_memory(trip_pool, "fallback-worker", 3)
    await worker.wait_until_idle()
    assert fake.data[name][third]["embedding"] == [1.0, 0.0, 0.0]

    provider.down = True
    fourth = await _create_memory(trip_pool, "fallback-worker", 4)
    with caplog.at_level(logging.WARNING, logger="tripflow"):
        await worker.wait_until_idle()
    assert "embedding" not in fake.data[name][fourth]
    warnings = [
        record for record in caplog.records
        if "indexing memory without vectors" in record.getMessage()
    ]
    assert len(warnings) == 2


@pytest.mark.asyncio
async def test_reindex_embeds_memory_and_uses_same_fallback(trip_pool, caplog):
    name = "test_memory_items"
    fake = _FakeES()
    provider = _FakeProvider(dimensions=3, vector=[0.5, 0.5, 0.0])
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": name},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    item_id = await _create_memory(trip_pool, "reindex-embedding", 1)
    counts = await reindex(
        pool=trip_pool, index=index, embedding_provider=provider,
    )
    assert counts["memory_items"] == 1
    assert fake.data[name][item_id]["embedding"] == [0.5, 0.5, 0.0]

    provider.down = True
    with caplog.at_level(logging.WARNING, logger="tripflow"):
        await reindex(pool=trip_pool, index=index, embedding_provider=provider)
    assert "embedding" not in fake.data[name][item_id]
    warnings = [
        record for record in caplog.records
        if "indexing memory without vectors" in record.getMessage()
    ]
    assert len(warnings) == 1


@pytest.mark.asyncio
async def test_hybrid_recall_uses_rrf_when_supported():
    class _RRFES(_FakeES):
        async def search(self, **kwargs: Any) -> dict[str, Any]:
            self.search_calls.append(copy.deepcopy(kwargs))
            return _hits(["m-rrf", "m-other"])

    fake = _RRFES()
    provider = _FakeProvider(dimensions=3, vector=[0.25, 0.5, 0.75])
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": "test_memory_items"},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    ids = await index.relevant_memory_ids("hybrid-user", "海鲜", limit=2)
    assert ids == ["m-rrf", "m-other"]
    assert index.rrf_supported is True
    assert index.last_recall_mode == "rrf"
    assert len(fake.search_calls) == 1
    request = fake.search_calls[0]
    rrf = request["retriever"]["rrf"]
    assert rrf["rank_constant"] == 60
    bm25, knn = rrf["retrievers"]
    expected_filters = [
        {"term": {"user_id": "hybrid-user"}},
        {"term": {"status": "active"}},
    ]
    assert bm25["standard"]["query"]["bool"]["filter"] == expected_filters
    assert knn["knn"]["filter"]["bool"]["filter"] == expected_filters
    assert knn["knn"]["query_vector"] == [0.25, 0.5, 0.75]


@pytest.mark.asyncio
async def test_hybrid_recall_falls_back_to_client_rrf_when_rrf_is_rejected():
    class _NoRRFES(_FakeES):
        async def search(self, **kwargs: Any) -> dict[str, Any]:
            self.search_calls.append(copy.deepcopy(kwargs))
            if "retriever" in kwargs:
                raise RuntimeError("rrf not supported")
            if "knn" in kwargs:
                return _hits(["c", "a", "d"])
            return _hits(["a", "b", "c"])

    fake = _NoRRFES()
    provider = _FakeProvider(dimensions=3, vector=[0.25, 0.5, 0.75])
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": "test_memory_items"},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    ids = await index.relevant_memory_ids("fallback-user", "海鲜", limit=3)
    assert ids == ["a", "c", "b"]
    assert index.rrf_supported is False
    assert index.last_recall_mode == "client_side_rrf"
    assert len(fake.search_calls) == 3
    bm25_call, knn_call = fake.search_calls[1:]
    expected_filters = [
        {"term": {"user_id": "fallback-user"}},
        {"term": {"status": "active"}},
    ]
    assert bm25_call["query"]["bool"]["filter"] == expected_filters
    assert knn_call["knn"]["filter"]["bool"]["filter"] == expected_filters

    await index.relevant_memory_ids("fallback-user", "海鲜", limit=3)
    assert len(fake.search_calls) == 5  # no repeated unsupported RRF attempt


@pytest.mark.asyncio
async def test_recall_falls_back_to_bm25_when_provider_is_down(caplog):
    class _BM25ES(_FakeES):
        async def search(self, **kwargs: Any) -> dict[str, Any]:
            self.search_calls.append(copy.deepcopy(kwargs))
            return _hits(["bm25-only"])

    fake = _BM25ES()
    provider = _FakeProvider(dimensions=3, down=True)
    index = ElasticSearchIndex(
        fake,
        names={"memory_items": "test_memory_items"},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    with caplog.at_level(logging.WARNING, logger="tripflow"):
        first = await index.relevant_memory_ids("bm25-user", "海鲜", limit=4)
        second = await index.relevant_memory_ids("bm25-user", "海鲜", limit=4)
    assert first == second == ["bm25-only"]
    assert index.last_recall_mode == "bm25"
    assert len(fake.search_calls) == 2
    for call in fake.search_calls:
        assert "retriever" not in call and "knn" not in call
        assert call["query"]["bool"]["filter"] == [
            {"term": {"user_id": "bm25-user"}},
            {"term": {"status": "active"}},
        ]
        assert call["size"] == 4
    warnings = [
        record for record in caplog.records
        if "embedding recall unavailable" in record.getMessage()
    ]
    assert len(warnings) == 1


@pytest.mark.asyncio
async def test_real_es_test_prefix_hybrid_recall_path_is_supported():
    pytest.importorskip("elasticsearch")
    from elasticsearch import NotFoundError

    name = "tripflow_test_semantic_recall_memory_items"
    provider = _FakeProvider(dimensions=3, vector=[1.0, 0.0, 0.0])
    index = ElasticSearchIndex(
        names={"memory_items": name},
        embedding_dimensions=3,
        embedding_provider=provider,
    )
    try:
        try:
            if await index.es.indices.exists(index=name):
                await index.es.indices.delete(index=name)
            await index.ensure_indices()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"ES unavailable: {exc}")
        rows = [
            {
                "id": "semantic-relevant", "user_id": "semantic-user",
                "scope": "global", "trip_id": None, "category": "diet",
                "value": {"restriction": "海鲜"}, "source": "user_explicit",
                "status": "active", "updated_at": "2026-12-16T00:00:00",
            },
            {
                "id": "semantic-other", "user_id": "semantic-user",
                "scope": "global", "trip_id": None, "category": "interest",
                "value": {"description": "电影"}, "source": "user_explicit",
                "status": "active", "updated_at": "2026-12-16T00:00:00",
            },
        ]
        vectors = {
            "semantic-relevant": [1.0, 0.0, 0.0],
            "semantic-other": [0.0, 1.0, 0.0],
        }
        for row in rows:
            document = document_for("memory_items", row)
            document["embedding"] = vectors[row["id"]]
            await index.upsert("memory_items", row["id"], document)
        await index.refresh()
        ids = await index.relevant_memory_ids(
            "semantic-user", "我不能碰带壳的水产", limit=2,
        )
        assert ids[0] == "semantic-relevant"
        assert index.last_recall_mode in {"rrf", "client_side_rrf"}
    finally:
        try:
            if await index.es.indices.exists(index=name):
                await index.es.indices.delete(index=name)
        except NotFoundError:
            pass
        await index.close()
