"""Elasticsearch derived indices and the transactional-outbox worker (design §8.7)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from src.memory.embedding import (
    EmbeddingEnricher,
    EmbeddingProvider,
    EmbeddingUnavailable,
    embed_with_trace,
    embedding_config,
)
from src.memory.rules import embedding_text

logger = logging.getLogger("tripflow")

ANALYZER = "zh_analyzer"
IK_ANALYZER = "ik_max_word"
FALLBACK_ANALYZER = "cjk"


class SearchUnavailable(RuntimeError):
    """Elasticsearch cannot answer a history/memory query right now."""


OutboxFailureKind = Literal["unavailable", "rejected"]


def classify_outbox_failure(exc: BaseException) -> OutboxFailureKind:
    """Classify an outbox failure by exception type, never by message text.

    Unavailable failures are safe to retry without consuming an attempt.
    Anything ambiguous is treated as unavailable: losing a row is worse than
    retrying a bad one.
    """
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return "rejected" if 400 <= status < 500 else "unavailable"

    try:
        from elasticsearch import exceptions as es_errors
    except ImportError:  # pragma: no cover - dependency is declared
        es_errors = None

    if es_errors is not None:
        # SerializationError inherits TransportError, so check it first.
        if isinstance(exc, es_errors.SerializationError):
            return "rejected"
        if isinstance(exc, es_errors.ApiError):
            # An ApiError without a status code is ambiguous.
            return "unavailable"
        if isinstance(exc, es_errors.TransportError):
            return "unavailable"

    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return "unavailable"
    if isinstance(exc, (ValueError, TypeError, KeyError, UnicodeError, OverflowError)):
        return "rejected"
    return "unavailable"


def _json(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def index_names() -> dict[str, str]:
    prefix = os.getenv("TRIPFLOW_ES_INDEX_PREFIX")
    if prefix is None:
        try:
            import yaml

            config = yaml.safe_load(
                (Path(__file__).resolve().parents[2] / "config/config.yaml").read_text()
            ) or {}
            prefix = str((config.get("memory") or {}).get("es_index_prefix") or "")
        except Exception:
            prefix = ""
    return {
        "conv_messages": f"{prefix}conv_messages",
        "conv_topics": f"{prefix}conv_topics",
        "memory_items": f"{prefix}memory_items",
    }


def index_config() -> dict[str, float | int]:
    try:
        import yaml

        config = yaml.safe_load(
            (Path(__file__).resolve().parents[2] / "config/config.yaml").read_text()
        ) or {}
        memory = config.get("memory") or {}
    except Exception:
        memory = {}
    return {
        "interval_s": float(os.getenv(
            "TRIPFLOW_INDEX_INTERVAL_S", memory.get("index_interval_sec", 0.4),
        )),
        "batch_size": int(os.getenv(
            "TRIPFLOW_INDEX_BATCH_SIZE", memory.get("index_batch_size", 50),
        )),
        "max_attempts": int(os.getenv(
            "TRIPFLOW_INDEX_MAX_ATTEMPTS", memory.get("index_max_attempts", 8),
        )),
    }


def _embedding_field(dimensions: int) -> dict[str, Any]:
    return {
        "type": "dense_vector",
        "dims": int(dimensions),
        "index": True,
        "similarity": "cosine",
    }


def mapping_for(
    aggregate: str,
    tokenizer: str = IK_ANALYZER,
    *,
    embedding_dimensions: int | None = None,
) -> dict[str, Any]:
    settings = {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        "analysis": {
            "analyzer": {
                ANALYZER: {"type": "custom", "tokenizer": tokenizer},
            },
        },
    }
    common = {
        "user_id": {"type": "keyword"},
        "conversation_id": {"type": "keyword"},
        "topic_id": {"type": "keyword"},
        "trip_id": {"type": "keyword"},
    }
    if aggregate == "conv_messages":
        properties = {
            **common,
            "turn_index": {"type": "integer"},
            "seq": {"type": "integer"},
            "role": {"type": "keyword"},
            "content": {"type": "text", "analyzer": ANALYZER},
            "created_at": {"type": "date"},
        }
    elif aggregate == "conv_topics":
        properties = {
            **common,
            "title": {"type": "text", "analyzer": ANALYZER},
            "content": {"type": "text", "analyzer": ANALYZER},
            "status": {"type": "keyword"},
            "last_turn_index": {"type": "integer"},
            "updated_at": {"type": "date"},
        }
    elif aggregate == "memory_items":
        dims = (
            int(embedding_dimensions)
            if embedding_dimensions is not None
            else int(embedding_config()["dimensions"])
        )
        properties = {
            "user_id": {"type": "keyword"},
            "memory_id": {"type": "keyword"},
            "scope": {"type": "keyword"},
            "trip_id": {"type": "keyword"},
            "category": {"type": "keyword"},
            "content": {"type": "text", "analyzer": ANALYZER},
            "status": {"type": "keyword"},
            "source": {"type": "keyword"},
            "updated_at": {"type": "date"},
            "embedding": _embedding_field(dims),
        }
    else:
        raise ValueError(aggregate)
    return {
        "settings": settings,
        "mappings": {"dynamic": "strict", "properties": properties},
    }


def _flatten_block(block: Any) -> str:
    value = _json(block)
    if not isinstance(value, dict):
        return ""
    parts: list[str] = []
    for key in ("decisions", "rejected", "open_questions", "artifacts", "degraded_index"):
        entries = value.get(key) or []
        parts.extend(str(entry) for entry in entries)
    return "\n".join(parts)


def document_for(aggregate: str, row: dict[str, Any]) -> dict[str, Any]:
    if aggregate == "conv_messages":
        return {
            "user_id": row["user_id"],
            "conversation_id": row["conversation_id"],
            "topic_id": row.get("topic_id"),
            "trip_id": row.get("trip_id"),
            "turn_index": int(row["turn_index"]),
            "seq": int(row.get("seq") or 0),
            "role": row["role"],
            "content": row.get("content") or "",
            "created_at": row.get("created_at"),
        }
    if aggregate == "conv_topics":
        block = _json(row.get("block"))
        title = row.get("title") or ""
        content = f"{title}\n{_flatten_block(block)}".strip()
        return {
            "user_id": row["user_id"],
            "conversation_id": row["conversation_id"],
            "topic_id": row["topic_id"],
            "trip_id": row.get("trip_id"),
            "title": title,
            "content": content,
            "status": row.get("status") or "active",
            "last_turn_index": int(row.get("last_turn_index") or 0),
            "updated_at": row.get("updated_at"),
        }
    if aggregate == "memory_items":
        value = _json(row.get("value"))
        return {
            "user_id": row["user_id"],
            "memory_id": row["id"],
            "scope": row["scope"],
            "trip_id": row.get("trip_id"),
            "category": row["category"],
            # Canonical phrase (2A.2): 饮食 不吃 海鲜, 节奏 慢, 同行 老人...
            "content": embedding_text(row["category"], value),
            "status": row["status"],
            "source": row["source"],
            "updated_at": row.get("updated_at"),
        }
    raise ValueError(aggregate)


class ElasticSearchIndex:
    def __init__(self, client: Any = None, *, names: dict[str, str] | None = None,
                 tokenizer: str = IK_ANALYZER,
                 embedding_dimensions: int | None = None,
                 embedding_provider: EmbeddingProvider | None = None,
                 rrf_supported: bool | None = None):
        self.client = client
        self.names = names or index_names()
        self.tokenizer = tokenizer
        self.embedding_dimensions = int(
            embedding_dimensions
            if embedding_dimensions is not None
            else embedding_config()["dimensions"]
        )
        self.embedding_provider = embedding_provider
        self.rrf_supported = rrf_supported
        self.last_recall_mode: str | None = None
        self._embedding_unavailable = False
        self._initialized = False

    @property
    def es(self) -> Any:
        if self.client is None:
            from elasticsearch import AsyncElasticsearch

            self.client = AsyncElasticsearch(
                os.getenv("ES_URL", "http://localhost:9200"),
                request_timeout=10,
            )
        return self.client

    async def ensure_indices(self) -> None:
        if self._initialized:
            return
        for aggregate, name in self.names.items():
            if not await self.es.indices.exists(index=name):
                try:
                    await self.es.indices.create(
                        index=name,
                        **mapping_for(
                            aggregate,
                            self.tokenizer,
                            embedding_dimensions=self.embedding_dimensions,
                        ),
                    )
                except Exception:
                    if self.tokenizer != FALLBACK_ANALYZER:
                        logger.warning(
                            "[search] IK analyzer unavailable; creating %s with cjk", name,
                        )
                        await self.es.indices.create(
                            index=name,
                            **mapping_for(
                                aggregate,
                                FALLBACK_ANALYZER,
                                embedding_dimensions=self.embedding_dimensions,
                            ),
                        )
                        self.tokenizer = FALLBACK_ANALYZER
                    else:
                        raise
            elif aggregate == "memory_items":
                await self._ensure_embedding_mapping(name)
        self._initialized = True

    async def _ensure_embedding_mapping(self, index: str) -> None:
        """Add embedding to an existing memory index; never recreate it."""
        get_mapping = getattr(self.es.indices, "get_mapping", None)
        if get_mapping is None:
            return
        response = await get_mapping(index=index)
        node = (response or {}).get(index)
        if node is None and isinstance(response, dict) and response:
            node = next(iter(response.values()))
        properties = (((node or {}).get("mappings") or {}).get("properties") or {})
        existing = properties.get("embedding")
        if existing:
            if not isinstance(existing, dict) or existing.get("type") != "dense_vector":
                raise RuntimeError(
                    "memory_items.embedding has an incompatible mapping; reindex"
                )
            existing_dims = existing.get("dims")
            if existing_dims is not None and int(existing_dims) != self.embedding_dimensions:
                raise RuntimeError(
                    "memory_items.embedding dimensions mismatch "
                    f"(existing {existing_dims}, configured {self.embedding_dimensions}); "
                    "reindex the memory_items index"
                )
            return
        await self.es.indices.put_mapping(
            index=index,
            properties={
                "embedding": _embedding_field(self.embedding_dimensions),
            },
        )

    async def upsert(self, aggregate: str, aggregate_id: str,
                     document: dict[str, Any]) -> None:
        await self.ensure_indices()
        await self.es.index(
            index=self.names[aggregate], id=str(aggregate_id), document=document,
            refresh=False,
        )

    async def delete(self, aggregate: str, aggregate_id: str) -> None:
        from elasticsearch import NotFoundError

        await self.ensure_indices()
        try:
            await self.es.delete(
                index=self.names[aggregate], id=str(aggregate_id), refresh=False,
            )
        except NotFoundError:
            pass

    async def refresh(self) -> None:
        await self.ensure_indices()
        for name in self.names.values():
            await self.es.indices.refresh(index=name)

    async def history_search(self, user_id: str, query: str, *,
                             topic_id: str | None = None,
                             limit: int = 10) -> list[dict[str, Any]]:
        filters: list[dict[str, Any]] = [{"term": {"user_id": user_id}}]
        if topic_id:
            filters.append({"term": {"topic_id": topic_id}})
        should = [{"match": {"content": {"query": query}}}] if query.strip() else []
        request: dict[str, Any] = {
            "index": self.names["conv_messages"],
            "query": {"bool": {"filter": filters, "must": should}},
            "size": limit,
            "sort": (
                [{"_score": {"order": "desc"}}, {"turn_index": {"order": "desc"}}]
                if should else [{"turn_index": {"order": "desc"}}]
            ),
        }
        try:
            await self.ensure_indices()
            response = await self.es.search(**request)
        except Exception as exc:  # noqa: BLE001 - callers need ERROR, not empty
            raise SearchUnavailable("history index unavailable") from exc
        return [dict(hit.get("_source") or {}) for hit in response["hits"]["hits"]]

    async def history_text(self, user_id: str, query: str, *,
                           topic_id: str | None = None,
                           limit: int = 10) -> str:
        hits = await self.history_search(
            user_id, query, topic_id=topic_id, limit=limit,
        )
        if not hits:
            return "没有找到匹配的历史原文。"
        lines = []
        for hit in hits:
            role = "用户" if hit.get("role") == "user" else "助手"
            lines.append(
                f"[第 {hit.get('turn_index')} 轮 · {role}] {hit.get('content') or ''}"
            )
        return "\n".join(lines)

    async def topic_candidates(self, user_id: str, query: str,
                               limit: int = 10) -> list[dict[str, Any]]:
        try:
            await self.ensure_indices()
            response = await self.es.search(
                index=self.names["conv_topics"],
                query={
                    "bool": {
                        "filter": [{"term": {"user_id": user_id}}],
                        "must": [{"match": {"content": {"query": query}}}],
                    },
                },
                size=limit,
            )
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("topic index unavailable") from exc
        return [dict(hit.get("_source") or {}) for hit in response["hits"]["hits"]]

    def _memory_filters(self, user_id: str) -> list[dict[str, Any]]:
        return [
            {"term": {"user_id": user_id}},
            {"term": {"status": "active"}},
        ]

    @staticmethod
    def _memory_ids(response: dict[str, Any]) -> list[str]:
        return [
            str((hit.get("_source") or {}).get("memory_id"))
            for hit in ((response or {}).get("hits") or {}).get("hits") or []
            if (hit.get("_source") or {}).get("memory_id")
        ]

    @staticmethod
    def _fuse_rankings(rankings: list[list[str]], limit: int) -> list[str]:
        scores: dict[str, float] = {}
        first_seen: dict[str, int] = {}
        order = 0
        for ranking in rankings:
            for rank, memory_id in enumerate(dict.fromkeys(ranking), start=1):
                scores[memory_id] = scores.get(memory_id, 0.0) + 1.0 / (60 + rank)
                if memory_id not in first_seen:
                    first_seen[memory_id] = order
                    order += 1
        return sorted(
            scores,
            key=lambda memory_id: (-scores[memory_id], first_seen[memory_id]),
        )[:limit]

    async def _embed_memory_query(self, query: str) -> list[float] | None:
        provider = self.embedding_provider
        if provider is None or not query.strip():
            return None
        try:
            if int(provider.dimensions) != self.embedding_dimensions:
                raise EmbeddingUnavailable("embedding dimensions differ from the index")
            vectors = await embed_with_trace(provider, [query])
            if (
                len(vectors) != 1
                or len(vectors[0]) != self.embedding_dimensions
            ):
                raise EmbeddingUnavailable("embedding query returned the wrong shape")
            self._embedding_unavailable = False
            return vectors[0]
        except EmbeddingUnavailable as exc:
            if not self._embedding_unavailable:
                logger.warning(
                    "[search] embedding recall unavailable; using BM25: %s",
                    type(exc).__name__,
                )
                self._embedding_unavailable = True
            return None

    async def _bm25_memory_response(
        self,
        index: str,
        user_id: str,
        query_text: str,
        size: int,
    ) -> dict[str, Any]:
        return await self.es.search(
            index=index,
            query={
                "bool": {
                    "filter": self._memory_filters(user_id),
                    "must": [{"match": {"content": {"query": query_text}}}],
                },
            },
            size=size,
        )

    async def _knn_memory_response(
        self,
        index: str,
        user_id: str,
        vector: list[float],
        size: int,
    ) -> dict[str, Any]:
        return await self.es.search(
            index=index,
            knn={
                "field": "embedding",
                "query_vector": vector,
                "k": size,
                "num_candidates": max(size * 2, 50),
                "filter": {
                    "bool": {"filter": self._memory_filters(user_id)},
                },
            },
            size=size,
        )

    async def relevant_memory_ids(self, user_id: str, query: str,
                                  limit: int = 12) -> list[str]:
        try:
            await self.ensure_indices()
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("memory index unavailable") from exc
        vector = await self._embed_memory_query(query)
        index = self.names["memory_items"]
        filters = self._memory_filters(user_id)
        try:
            if vector is not None and self.rrf_supported is not False:
                window = max(limit * 4, 50)
                try:
                    response = await self.es.search(
                        index=index,
                        retriever={
                            "rrf": {
                                "retrievers": [
                                    {
                                        "standard": {
                                            "query": {
                                                "bool": {
                                                    "filter": filters,
                                                    "must": [
                                                        {"match": {"content": {"query": query}}},
                                                    ],
                                                },
                                            },
                                        },
                                    },
                                    {
                                        "knn": {
                                            "field": "embedding",
                                            "query_vector": vector,
                                            "k": window,
                                            "num_candidates": max(window * 2, 50),
                                            "filter": {
                                                "bool": {"filter": filters},
                                            },
                                        },
                                    },
                                ],
                                "rank_constant": 60,
                                "rank_window_size": window,
                            },
                        },
                        size=limit,
                    )
                    self.rrf_supported = True
                    self.last_recall_mode = "rrf"
                    return self._memory_ids(response)
                except Exception:
                    if self.rrf_supported is None:
                        self.rrf_supported = False
                    else:
                        raise

            if vector is not None:
                window = max(limit * 4, 50)
                bm25_response = await self._bm25_memory_response(
                    index, user_id, query, window,
                )
                knn_response = await self._knn_memory_response(
                    index, user_id, vector, window,
                )
                self.last_recall_mode = "client_side_rrf"
                return self._fuse_rankings(
                    [self._memory_ids(bm25_response), self._memory_ids(knn_response)],
                    limit,
                )

            response = await self._bm25_memory_response(index, user_id, query, limit)
            self.last_recall_mode = "bm25"
            return self._memory_ids(response)
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("memory index unavailable") from exc

    async def find_similar_memory(
        self,
        user_id: str,
        text: str,
        *,
        category: str,
        scope: str,
        trip_id: str | None,
        k: int = 3,
    ) -> list[tuple[str, float]] | None:
        """Active memories of one category/scope nearest to a canonical phrase.

        Returns ``None`` when vectors are unavailable.  Elasticsearch cosine
        kNN exposes ``_score = (1 + cosine) / 2``; convert back so thresholds
        are expressed in cosine similarity, matching the offline eval.
        """
        if self.embedding_provider is None or int(k) <= 0:
            return None
        try:
            await self.ensure_indices()
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("memory index unavailable") from exc
        vector = await self._embed_memory_query(text)
        if vector is None:
            return None
        return await self._knn_memory_hits(
            user_id, vector, category=category, scope=scope,
            trip_id=trip_id, k=k,
        )

    async def _knn_memory_hits(
        self,
        user_id: str,
        vector: list[float],
        *,
        category: str,
        scope: str,
        trip_id: str | None,
        k: int,
    ) -> list[tuple[str, float]]:
        filters: list[dict[str, Any]] = [
            {"term": {"user_id": user_id}},
            {"term": {"status": "active"}},
            {"term": {"category": category}},
            {"term": {"scope": scope}},
        ]
        if scope == "trip":
            filters.append({"term": {"trip_id": trip_id}})
        index = self.names["memory_items"]
        try:
            response = await self.es.search(
                index=index,
                knn={
                    "field": "embedding",
                    "query_vector": vector,
                    "k": int(k),
                    "num_candidates": max(int(k) * 10, 50),
                    "filter": {"bool": {"filter": filters}},
                },
                _source=["memory_id"],
                size=int(k),
            )
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("memory index unavailable") from exc
        results: list[tuple[str, float]] = []
        for hit in ((response or {}).get("hits") or {}).get("hits") or []:
            memory_id = str((hit.get("_source") or {}).get("memory_id") or "")
            if not memory_id:
                continue
            raw_score = hit.get("_score")
            if raw_score is None:
                similarity = 0.0
            else:
                similarity = max(-1.0, min(1.0, 2.0 * float(raw_score) - 1.0))
            results.append((memory_id, similarity))
        results.sort(key=lambda item: -item[1])
        return results[:int(k)]

    async def find_similar_memory_batch(
        self,
        user_id: str,
        texts: list[str],
        *,
        category: str,
        scope: str,
        trip_id: str | None,
        k: int = 3,
    ) -> dict[str, list[tuple[str, float]]] | None:
        """Embed phrases in chunks of 10 and run one kNN per vector.

        Returns a phrase->hits mapping; ``None`` when vectors are unavailable.
        """
        if self.embedding_provider is None or int(k) <= 0:
            return None
        unique = list(dict.fromkeys(
            phrase for phrase in texts if isinstance(phrase, str) and phrase.strip()
        ))
        if not unique:
            return {}
        try:
            await self.ensure_indices()
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("memory index unavailable") from exc
        provider = self.embedding_provider
        if int(provider.dimensions) != self.embedding_dimensions:
            logger.warning("[search] embedding dimensions differ from the index")
            return None
        vectors: list[list[float]] = []
        for start in range(0, len(unique), 10):
            chunk = unique[start:start + 10]
            try:
                batch = await embed_with_trace(provider, chunk)
            except EmbeddingUnavailable as exc:
                logger.warning(
                    "[search] embedding batch unavailable: %s", type(exc).__name__,
                )
                return None
            if (
                len(batch) != len(chunk)
                or any(len(vector) != self.embedding_dimensions for vector in batch)
            ):
                logger.warning("[search] embedding batch returned the wrong shape")
                return None
            vectors.extend(batch)
        result: dict[str, list[tuple[str, float]]] = {}
        for phrase, vector in zip(unique, vectors):
            result[phrase] = await self._knn_memory_hits(
                user_id, vector, category=category, scope=scope,
                trip_id=trip_id, k=k,
            )
        return result

    async def close(self) -> None:
        if self.client is not None and hasattr(self.client, "close"):
            await self.client.close()

    async def ping(self) -> bool:
        return bool(await self.es.ping())

    async def list_memory_ids(self) -> list[str]:
        """Return every memory document id currently present in ES."""
        await self.ensure_indices()
        index = self.names["memory_items"]
        try:
            response = await self.es.search(
                index=index,
                query={"match_all": {}},
                _source=["memory_id"],
                size=10000,
            )
        except Exception as exc:  # noqa: BLE001
            raise SearchUnavailable("memory index unavailable") from exc
        ids: list[str] = []
        for hit in ((response or {}).get("hits") or {}).get("hits") or []:
            source = hit.get("_source") or {}
            memory_id = source.get("memory_id") or hit.get("_id")
            if memory_id:
                ids.append(str(memory_id))
        return ids


class OutboxWorker:
    """Polling worker with rejection retries and an outage circuit breaker."""

    def __init__(self, pool: Any, search: ElasticSearchIndex, *,
                 interval_s: float = 0.4, max_attempts: int = 8,
                 batch_size: int = 50,
                 clock: Callable[[], float] | None = None,
                 embedding_provider: EmbeddingProvider | None = None):
        self.pool = pool
        self.search = search
        self.interval_s = interval_s
        self.max_attempts = max_attempts
        self.batch_size = batch_size
        self.healthy = True
        self.last_error: str | None = None
        self._clock = clock
        self._health_check_delay = 1.0
        self._next_health_check: float | None = None
        self._last_dead_count: int | None = None
        provider = (
            embedding_provider
            if embedding_provider is not None
            else getattr(search, "embedding_provider", None)
        )
        self._embedding_enricher = EmbeddingEnricher(provider)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._processing = 0

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.monotonic()

    async def start(self) -> None:
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="tripflow-search-outbox")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def notify(self) -> None:
        self._wake.set()

    async def wait_until_idle(self, timeout_s: float = 10.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            processed = await self.process_once()
            if not processed and self._processing == 0:
                return
            if remaining <= 0:
                raise TimeoutError("outbox worker did not become idle")
            await asyncio.sleep(0.02)

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.process_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                logger.warning("[search] outbox worker tick failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._wake.wait(), self.interval_s)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    def _observe_dead_count(self, count: int) -> None:
        if self._last_dead_count == 0 and count > 0:
            logger.error("[search] outbox dead rows detected: count=%s", count)
        self._last_dead_count = count

    async def _dead_count(self) -> int:
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT COUNT(*) AS n FROM outbox "
                        "WHERE processed_at IS NULL AND attempts >= %s",
                        (self.max_attempts,),
                    )
                    row = await cur.fetchone()
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return int((row or {}).get("n") or 0)

    def _open_breaker(self, exc: BaseException) -> None:
        self.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        if self.healthy:
            self.healthy = False
            self._health_check_delay = 1.0
            self._next_health_check = self._now() + self._health_check_delay
            logger.warning(
                "[search] outbox index unavailable; circuit opened: %s",
                type(exc).__name__,
            )
        else:
            self._health_check_delay = min(30.0, self._health_check_delay * 2)
            self._next_health_check = self._now() + self._health_check_delay

    async def _health_check(self) -> bool:
        try:
            healthy = await self.search.ping()
        except Exception as exc:  # noqa: BLE001 - keep the circuit open
            self._open_breaker(exc)
            return False
        if not healthy:
            self._open_breaker(ConnectionError("elasticsearch ping returned false"))
            return False
        if not self.healthy:
            self.healthy = True
            self.last_error = None
            logger.warning("[search] outbox index recovered; circuit closed")
        self._health_check_delay = 1.0
        self._next_health_check = None
        return True

    async def process_once(self) -> int:
        if not self.healthy:
            now = self._now()
            if self._next_health_check is not None and now < self._next_health_check:
                return 0
            if not await self._health_check():
                return 0

        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, aggregate, aggregate_id, op, attempts FROM outbox "
                        "WHERE processed_at IS NULL AND attempts < %s "
                        "ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED",
                        (self.max_attempts, self.batch_size),
                    )
                    rows = list(await cur.fetchall())
                    await cur.execute(
                        "SELECT COUNT(*) AS n FROM outbox "
                        "WHERE processed_at IS NULL AND attempts >= %s",
                        (self.max_attempts,),
                    )
                    dead = await cur.fetchone()
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

        self._observe_dead_count(int((dead or {}).get("n") or 0))
        if not rows:
            return 0

        for row in rows:
            self._processing += 1
            try:
                await self._process_row(row)
                async with self.pool.acquire() as conn:
                    try:
                        async with conn.cursor() as cur:
                            await cur.execute(
                                "UPDATE outbox SET processed_at=CURRENT_TIMESTAMP(3), "
                                "attempts=attempts+1, last_error=NULL WHERE id=%s",
                                (row["id"],),
                            )
                        await conn.commit()
                    except BaseException:
                        await conn.rollback()
                        raise
                self.healthy = True
                self.last_error = None
            except Exception as exc:  # noqa: BLE001 - classified below
                message = f"{type(exc).__name__}: {exc}"[:2000]
                self.last_error = message
                failure = classify_outbox_failure(exc)
                if failure == "rejected":
                    becomes_dead = int(row.get("attempts") or 0) + 1 >= self.max_attempts
                    async with self.pool.acquire() as conn:
                        try:
                            async with conn.cursor() as cur:
                                await cur.execute(
                                    "UPDATE outbox SET attempts=attempts+1, last_error=%s "
                                    "WHERE id=%s",
                                    (message, row["id"]),
                                )
                            await conn.commit()
                        except BaseException:
                            await conn.rollback()
                            raise
                    if becomes_dead:
                        self._observe_dead_count(await self._dead_count())
                    logger.warning(
                        "[search] outbox %s rejected: %s",
                        row["id"], type(exc).__name__,
                    )
                else:
                    async with self.pool.acquire() as conn:
                        try:
                            async with conn.cursor() as cur:
                                await cur.execute(
                                    "UPDATE outbox SET last_error=%s WHERE id=%s",
                                    (message, row["id"]),
                                )
                            await conn.commit()
                        except BaseException:
                            await conn.rollback()
                            raise
                    self._open_breaker(exc)
                    break
            finally:
                self._processing -= 1
        return len(rows)

    async def _process_row(self, row: dict[str, Any]) -> None:
        aggregate = row["aggregate"]
        aggregate_id = str(row["aggregate_id"])
        if row["op"] == "delete":
            await self.search.delete(aggregate, aggregate_id)
            return
        document = await self._load_document(aggregate, aggregate_id)
        if document is None:
            await self.search.delete(aggregate, aggregate_id)
            return
        if aggregate == "memory_items":
            document = await self._embedding_enricher.enrich(document)
        await self.search.upsert(aggregate, aggregate_id, document)

    async def _load_document(self, aggregate: str, aggregate_id: str) -> dict[str, Any] | None:
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    if aggregate == "conv_messages":
                        await cur.execute(
                            "SELECT id, user_id, conversation_id, topic_id, trip_id, "
                            "turn_index, seq, role, content, created_at "
                            "FROM conversation_messages WHERE id=%s",
                            (aggregate_id,),
                        )
                    elif aggregate == "conv_topics":
                        await cur.execute(
                            "SELECT topic_id, user_id, conversation_id, trip_id, title, "
                            "status, block, last_turn_index, updated_at "
                            "FROM conversation_topics WHERE topic_id=%s",
                            (aggregate_id,),
                        )
                    elif aggregate == "memory_items":
                        await cur.execute(
                            "SELECT id, user_id, scope, trip_id, category, value, "
                            "source, status, updated_at FROM memory_items WHERE id=%s",
                            (aggregate_id,),
                        )
                    else:
                        raise ValueError(aggregate)
                    row = await cur.fetchone()
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return document_for(aggregate, dict(row)) if row else None


@dataclass
class SearchRuntime:
    index: ElasticSearchIndex
    worker: OutboxWorker

    async def history_text(self, user_id: str, query: str,
                           topic_id: str | None = None,
                           limit: int = 10) -> str:
        return await self.index.history_text(
            user_id, query, topic_id=topic_id, limit=limit,
        )

    async def stop(self) -> None:
        await self.worker.stop()
        await self.index.close()
