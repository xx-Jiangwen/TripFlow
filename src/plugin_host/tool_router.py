"""Intent-based routing for plugin tools, with lexical and optional vector recall."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from src.embedding import (
    EmbeddingProvider,
    embed_with_trace,
    embedding_config,
    get_embedding_provider,
)
from src.search_config import ANALYZER, FALLBACK_ANALYZER, IK_ANALYZER
from .requirements import is_required_plugin

logger = logging.getLogger("tripflow")

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "config.yaml"
_EMBEDDING_UNSET = object()
_CATALOG_UNSET = object()


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return default


def _as_int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def _as_float(value: Any, default: float, minimum: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


@dataclass(frozen=True)
class RoutingConfig:
    enabled: bool = True
    top_k: int = 8
    skill_top_k: int = 2
    vector: bool = True
    index: str = "tool_catalog"
    timeout_s: float = 2.0
    sync_timeout_s: float = 10.0
    cooldown_s: float = 60.0
    query_max_chars: int = 600

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "RoutingConfig":
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            raw = ((config.get("tools") or {}).get("routing") or {})
        except (OSError, ValueError, TypeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        enabled = _as_bool(raw.get("enabled"), cls.enabled)
        top_k = _as_int(raw.get("top_k"), cls.top_k, 1)
        skill_top_k = _as_int(raw.get("skill_top_k"), cls.skill_top_k, 0)
        vector = _as_bool(raw.get("vector"), cls.vector)
        index = str(raw.get("index") or cls.index).strip() or cls.index
        timeout_s = _as_float(raw.get("timeout_s"), cls.timeout_s, 0.001)
        sync_timeout_s = _as_float(
            raw.get("sync_timeout_s"), cls.sync_timeout_s, 0.001,
        )
        cooldown_s = _as_float(raw.get("cooldown_s"), cls.cooldown_s, 0.0)
        query_max_chars = _as_int(
            raw.get("query_max_chars"), cls.query_max_chars, 1,
        )

        routing_env = os.getenv("TRIPFLOW_TOOL_ROUTING")
        if routing_env is not None:
            normalized = routing_env.strip().lower()
            if normalized in {"0", "off"}:
                enabled = False
            elif normalized in {"1", "on"}:
                enabled = True
        if os.getenv("TRIPFLOW_TOOL_TOP_K") is not None:
            top_k = _as_int(os.getenv("TRIPFLOW_TOOL_TOP_K"), top_k, 1)
        vector_env = os.getenv("TRIPFLOW_TOOL_ROUTING_VECTOR")
        if vector_env is not None:
            normalized = vector_env.strip().lower()
            if normalized in {"0", "off"}:
                vector = False
            elif normalized in {"1", "on"}:
                vector = True
        return cls(
            enabled=enabled,
            top_k=top_k,
            skill_top_k=skill_top_k,
            vector=vector,
            index=index,
            timeout_s=timeout_s,
            sync_timeout_s=sync_timeout_s,
            cooldown_s=cooldown_s,
            query_max_chars=query_max_chars,
        )

    @property
    def index_name(self) -> str:
        prefix = os.getenv("TRIPFLOW_ES_INDEX_PREFIX")
        if prefix is None:
            try:
                config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
                prefix = str((config.get("memory") or {}).get("es_index_prefix") or "")
            except Exception:  # noqa: BLE001 - config absence means no prefix
                prefix = ""
        return f"{prefix}{self.index}"


_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """Tokenize ASCII words and Chinese character bigrams without dependencies."""
    lowered = str(text or "").lower()
    tokens = _ASCII_WORD.findall(lowered)
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[index:index + 2] for index in range(len(run) - 1))
    return tokens


def bm25_rank(
    query: str, docs: Mapping[str, str], *, k1: float = 1.2, b: float = 0.75,
) -> list[tuple[str, float]]:
    """Rank all documents by Okapi BM25; ties use the document name."""
    if not docs:
        return []
    query_counts = Counter(tokenize(query))
    document_tokens = {
        str(name): tokenize(text) for name, text in docs.items()
    }
    total_length = sum(len(tokens) for tokens in document_tokens.values())
    average_length = total_length / len(document_tokens) if document_tokens else 0.0
    average_length = average_length or 1.0
    document_frequency: Counter[str] = Counter()
    for tokens in document_tokens.values():
        document_frequency.update(set(tokens))
    ranked: list[tuple[str, float]] = []
    insertion_order = {
        name: index for index, name in enumerate(document_tokens)
    }
    total_documents = len(document_tokens)
    for name, tokens in document_tokens.items():
        frequencies = Counter(tokens)
        score = 0.0
        for term, query_frequency in query_counts.items():
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            df = document_frequency.get(term, 0)
            inverse_document_frequency = math.log(
                1.0 + (total_documents - df + 0.5) / (df + 0.5),
            )
            normalization = (
                frequency
                + k1 * (
                    1.0 - b + b * len(tokens) / average_length
                )
            )
            score += (
                inverse_document_frequency
                * frequency
                * (k1 + 1.0)
                / normalization
                * query_frequency
            )
        ranked.append((name, score))
    ranked.sort(key=lambda item: (-item[1], insertion_order[item[0]]))
    return ranked


def rrf_fuse(rankings: list[list[str]], k: int = 60) -> list[str]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        seen: set[str] = set()
        for position, name in enumerate(ranking, start=1):
            if name in seen:
                continue
            seen.add(name)
            scores[name] = scores.get(name, 0.0) + 1.0 / (k + position)
    return sorted(scores, key=lambda name: (-scores[name], name))


def tool_text(entry: Any) -> str:
    parts: list[Any] = [
        getattr(entry, "display_name", ""),
        getattr(entry, "description", ""),
        getattr(entry, "plugin", ""),
    ]
    schema = getattr(entry, "input_schema", None)
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if isinstance(properties, dict):
        for name, raw in properties.items():
            parts.append(name)
            if isinstance(raw, dict):
                parts.append(raw.get("description", ""))
    return " ".join(str(part) for part in parts if part is not None and str(part))


class CatalogUnavailable(RuntimeError):
    """The vector catalog cannot be used for this routing decision."""


@dataclass(frozen=True)
class CatalogDocument:
    scope: str
    kind: str
    name: str
    plugin: str
    mount: str | tuple[str, ...]
    display_name: str
    text: str
    hash: str = ""

    @property
    def document_id(self) -> str:
        return f"{self.scope}|{self.kind}|{self.name}"

    @property
    def content_hash(self) -> str:
        if self.hash:
            return self.hash
        mounts = (
            list(self.mount)
            if isinstance(self.mount, tuple)
            else ([self.mount] if self.mount else [])
        )
        encoded = json.dumps(
            {
                "display_name": self.display_name,
                "text": self.text,
                "plugin": self.plugin,
                "mount": mounts,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


def _as_catalog_documents(
    scope: str, docs: Mapping[str, Any] | Iterable[Any],
) -> list[CatalogDocument]:
    normalized: list[CatalogDocument] = []
    if isinstance(docs, Mapping):
        source: Iterable[tuple[Any, Any]] = docs.items()
    else:
        source = ((None, item) for item in docs)
    for key, item in source:
        if isinstance(item, CatalogDocument):
            normalized.append(item)
            continue
        if isinstance(item, str):
            name = str(key or "")
            normalized.append(CatalogDocument(
                scope=scope,
                kind="tool",
                name=name,
                plugin="",
                mount="",
                display_name=name,
                text=item,
            ))
            continue
        if isinstance(item, Mapping):
            name = str(item.get("name") or key or "")
            normalized.append(CatalogDocument(
                scope=str(item.get("scope") or scope),
                kind=str(item.get("kind") or "tool"),
                name=name,
                plugin=str(item.get("plugin") or ""),
                mount=(
                    tuple(str(part) for part in item.get("mount"))
                    if isinstance(item.get("mount"), (list, tuple))
                    else str(item.get("mount") or "")
                ),
                display_name=str(item.get("display_name") or name),
                text=str(item.get("text") or ""),
                hash=str(item.get("hash") or ""),
            ))
    return normalized


class ElasticToolCatalog:
    """Synchronized ES kNN catalog for plugin tool descriptions."""

    def __init__(
        self,
        client: Any = None,
        *,
        index: str = "tool_catalog",
        timeout_s: float = 2.0,
        sync_timeout_s: float = 10.0,
        embedding_provider: EmbeddingProvider | None | object = _EMBEDDING_UNSET,
        embedding_dimensions: int | None = None,
    ):
        self._client = client
        self._owns_client = False
        self.index = index
        self.timeout_s = float(timeout_s)
        self.sync_timeout_s = float(sync_timeout_s)
        self._embedding_provider = embedding_provider
        self.dimensions = int(
            embedding_dimensions
            if embedding_dimensions is not None
            else embedding_config()["dimensions"]
        )
        self._last_sync: dict[str, str] = {}

    @property
    def es(self) -> Any:
        if self._client is None:
            from elasticsearch import AsyncElasticsearch

            self._client = AsyncElasticsearch(
                os.getenv("ES_URL", "http://localhost:9200"),
                request_timeout=self.timeout_s,
            )
            self._owns_client = True
        return self._client

    def mapping(self, *, tokenizer: str = IK_ANALYZER) -> dict[str, Any]:
        return {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 0,
                "analysis": {
                    "analyzer": {
                        ANALYZER: {"type": "custom", "tokenizer": tokenizer},
                    },
                },
            },
            "mappings": {
                "dynamic": "strict",
                "properties": {
                    "scope": {"type": "keyword"},
                    "mount": {"type": "keyword"},
                    "kind": {"type": "keyword"},
                    "name": {"type": "keyword"},
                    "plugin": {"type": "keyword"},
                    "hash": {"type": "keyword"},
                    "display_name": {"type": "text", "analyzer": ANALYZER},
                    "text": {"type": "text", "analyzer": ANALYZER},
                    "embedding": {
                        "type": "dense_vector",
                        "dims": self.dimensions,
                        "index": True,
                        "similarity": "cosine",
                    },
                },
            },
        }

    def _provider(self) -> EmbeddingProvider | None:
        if self._embedding_provider is _EMBEDDING_UNSET:
            self._embedding_provider = get_embedding_provider()
        return self._embedding_provider  # type: ignore[return-value]

    async def _ensure_index(self, *, tokenizer: str = IK_ANALYZER) -> None:
        if await self.es.indices.exists(index=self.index):
            return
        try:
            await self.es.indices.create(
                index=self.index, **self.mapping(tokenizer=tokenizer),
            )
        except Exception:
            if tokenizer == FALLBACK_ANALYZER:
                raise
            logger.warning(
                "[tool-router] IK analyzer unavailable; creating %s with cjk",
                self.index,
            )
            await self.es.indices.create(
                index=self.index, **self.mapping(tokenizer=FALLBACK_ANALYZER),
            )

    @staticmethod
    def _existing_documents(response: Any) -> dict[str, dict[str, Any]]:
        existing: dict[str, dict[str, Any]] = {}
        docs = response.get("docs") if isinstance(response, dict) else None
        for item in docs or []:
            if not isinstance(item, dict) or item.get("found") is False:
                continue
            document_id = str(item.get("_id") or "")
            source = item.get("_source")
            if document_id and isinstance(source, dict):
                existing[document_id] = source
        return existing

    @staticmethod
    def _payload(document: CatalogDocument) -> dict[str, Any]:
        mounts = (
            list(document.mount)
            if isinstance(document.mount, tuple)
            else ([document.mount] if document.mount else [])
        )
        return {
            "scope": document.scope,
            "mount": mounts,
            "kind": document.kind,
            "name": document.name,
            "plugin": document.plugin,
            "hash": document.content_hash,
            "display_name": document.display_name,
            "text": document.text,
        }

    @staticmethod
    def _prepare_sync(
        scope: str,
        docs: Mapping[str, Any] | Iterable[Any],
    ) -> tuple[list[CatalogDocument], str]:
        documents = sorted(
            _as_catalog_documents(scope, docs),
            key=lambda document: document.document_id,
        )
        fingerprint = hashlib.sha256(
            "\n".join(
                f"{document.document_id}:{document.content_hash}"
                for document in documents
            ).encode("utf-8"),
        ).hexdigest()
        return documents, fingerprint

    async def _sync(
        self,
        scope: str,
        documents: list[CatalogDocument],
        fingerprint: str,
    ) -> None:
        if scope in self._last_sync and self._last_sync[scope] == fingerprint:
            return

        ids = [document.document_id for document in documents]
        existing: dict[str, dict[str, Any]] = {}
        if ids:
            response = await self.es.mget(index=self.index, ids=ids)
            existing = self._existing_documents(response)

        changed_ids: set[str] = set()
        missing_vectors: list[CatalogDocument] = []
        for document in documents:
            previous = existing.get(document.document_id)
            if previous is None or previous.get("hash") != document.content_hash:
                changed_ids.add(document.document_id)
                missing_vectors.append(document)
            elif not previous.get("embedding"):
                missing_vectors.append(document)

        vectors: dict[str, list[float]] = {}
        provider = self._provider()
        if provider is not None and missing_vectors:
            for start in range(0, len(missing_vectors), 10):
                batch = missing_vectors[start:start + 10]
                try:
                    embedded = await embed_with_trace(
                        provider, [document.text for document in batch],
                    )
                    if len(embedded) != len(batch):
                        raise ValueError("wrong embedding count")
                    for document, vector in zip(batch, embedded):
                        if len(vector) != self.dimensions:
                            raise ValueError("wrong embedding dimensions")
                        vectors[document.document_id] = vector
                except Exception:  # noqa: BLE001 - lexical routing remains available
                    break

        write_ids = changed_ids | set(vectors)
        for document in documents:
            if document.document_id not in write_ids:
                continue
            payload = self._payload(document)
            vector = vectors.get(document.document_id)
            if vector is not None:
                payload["embedding"] = vector
            await self.es.index(
                index=self.index,
                id=document.document_id,
                document=payload,
            )

        await self.es.indices.refresh(index=self.index)
        await self.es.delete_by_query(
            index=self.index,
            query={
                "bool": {
                    "filter": [{"term": {"scope": scope}}],
                    "must_not": (
                        [{"ids": {"values": ids}}] if ids else []
                    ),
                },
            },
        )
        self._last_sync[scope] = fingerprint

    async def sync(
        self,
        scope: str,
        docs: Mapping[str, Any] | Iterable[Any],
    ) -> None:
        try:
            documents, fingerprint = self._prepare_sync(scope, docs)
            if scope in self._last_sync and self._last_sync[scope] == fingerprint:
                return
            await asyncio.wait_for(
                self._ensure_index(), timeout=self.timeout_s,
            )
            await asyncio.wait_for(
                self._sync(scope, documents, fingerprint),
                timeout=self.sync_timeout_s,
            )
        except CatalogUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - router can cool down and stay lexical
            raise CatalogUnavailable("tool catalog synchronization failed") from exc

    async def _search(
        self, scopes: list[str], mount: str, query: str, k: int,
    ) -> list[str]:
        provider = self._provider()
        if provider is None:
            raise CatalogUnavailable("embedding provider unavailable")
        vectors = await embed_with_trace(provider, [query])
        if len(vectors) != 1 or len(vectors[0]) != self.dimensions:
            raise CatalogUnavailable("embedding provider returned the wrong shape")
        response = await self.es.search(
            index=self.index,
            knn={
                "field": "embedding",
                "query_vector": vectors[0],
                "k": k,
                "num_candidates": max(2 * k, 50),
                "filter": {
                    "bool": {
                        "filter": [
                            {"term": {"mount": mount}},
                            {"terms": {"scope": scopes}},
                        ],
                    },
                },
            },
            _source=["name"],
            size=k,
        )
        names: list[str] = []
        hits = (response or {}).get("hits") if isinstance(response, dict) else None
        for hit in (hits or {}).get("hits") or []:
            source = hit.get("_source") if isinstance(hit, dict) else None
            name = source.get("name") if isinstance(source, dict) else None
            if not name and isinstance(hit, dict):
                parts = str(hit.get("_id") or "").split("|", 2)
                name = parts[-1] if len(parts) == 3 else ""
            if name:
                names.append(str(name))
        return names[:k]

    async def search(
        self, scopes: Sequence[str], mount: str, query: str, k: int,
    ) -> list[str]:
        if k <= 0:
            return []
        try:
            return await asyncio.wait_for(
                self._search(list(scopes), mount, query, int(k)),
                timeout=self.timeout_s,
            )
        except CatalogUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - router has a lexical fallback
            raise CatalogUnavailable("tool catalog unavailable") from exc

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            close = getattr(self._client, "close", None)
            if callable(close):
                await close()


async def filter_eligible_tools(
    entries: Iterable[Any],
    *,
    mount: str,
    user_id: str | None,
    registry: Any = None,
    auth_store: Any = None,
) -> list[Any]:
    """Hard-filter by mount, plugin enablement, and user authorization.

    Runs before ranking/top_k so an unauthorized or unmounted tool can never
    be selected, pinned, or synced into the vector catalog.
    """
    disabled = set(getattr(registry, "disabled", ()) or ())
    manifests = getattr(registry, "manifests", {}) or {}
    auth_cache: dict[str, bool] = {}
    eligible: list[Any] = []
    seen: set[str] = set()
    for entry in entries:
        name = str(getattr(entry, "name", "") or "")
        if not name or name in seen:
            continue
        mounts = getattr(entry, "mounts", None)
        if mounts is not None and mount not in tuple(mounts or ()):
            continue
        plugin = str(getattr(entry, "plugin", "") or "")
        if plugin and plugin in disabled and not is_required_plugin(plugin):
            continue
        if registry is not None and manifests and plugin and plugin not in manifests:
            continue
        if auth_store is not None and plugin and not is_required_plugin(plugin):
            if plugin not in auth_cache:
                try:
                    auth_cache[plugin] = bool(
                        await auth_store.is_enabled(user_id, plugin)
                    )
                except Exception as exc:  # noqa: BLE001 - fail closed
                    logger.warning(
                        "[tool-router] authorization check failed; hiding %s (%s)",
                        plugin, type(exc).__name__,
                    )
                    auth_cache[plugin] = False
            if not auth_cache[plugin]:
                continue
        seen.add(name)
        eligible.append(entry)
    return eligible


@dataclass(frozen=True)
class ToolSelection:
    entries: list[Any]
    ranked: list[str]
    selected: list[str]
    degraded: bool = False
    reason: str = ""
    mode: str = "full"


def bounded_tool_selection(
    entries: Iterable[Any],
    *,
    query: str,
    pinned: Iterable[str] = (),
    top_k: int = 8,
    reason: str = "",
) -> ToolSelection:
    """Bounded fallback: required core tools + pinned + lexical top_k only."""
    current = list(entries)
    names = [str(getattr(entry, "name", "") or "") for entry in current]
    documents = {
        name: tool_text(entry) for name, entry in zip(names, current) if name
    }
    try:
        lexical = [name for name, _ in bm25_rank(query, documents)]
    except Exception:  # noqa: BLE001 - fallback must itself never fail open
        lexical = list(names)
    pinned_allowed = {str(name) for name in pinned if str(name) in set(names)}
    core = {
        name for name, entry in zip(names, current)
        if is_required_plugin(str(getattr(entry, "plugin", "") or ""))
    }
    limit = max(1, int(top_k))
    chosen = core | pinned_allowed
    if str(query or "").strip():
        chosen |= set(lexical[:limit])
    elif len(chosen) < limit:
        chosen |= set(names[:limit - len(chosen)])
    if not chosen:
        chosen = set(names[:limit])
    selected_entries = [
        entry for entry, name in zip(current, names) if name in chosen
    ]
    selected = [
        str(getattr(entry, "name", "") or "") for entry in selected_entries
    ]
    return ToolSelection(
        entries=selected_entries,
        ranked=lexical,
        selected=selected,
        degraded=True,
        reason=reason,
        mode="bounded_fallback",
    )


class ToolRouter:
    """Select plugin tools for one turn without making availability depend on ES."""

    def __init__(
        self,
        config: RoutingConfig | None = None,
        *,
        catalog: Any = _CATALOG_UNSET,
        clock: Callable[[], float] | None = None,
    ):
        self.config = config or RoutingConfig.load()
        self.clock = clock or time.monotonic
        if catalog is _CATALOG_UNSET:
            self.catalog = (
                ElasticToolCatalog(
                    index=self.config.index_name,
                    timeout_s=self.config.timeout_s,
                    sync_timeout_s=self.config.sync_timeout_s,
                )
                if self.config.vector else None
            )
        else:
            self.catalog = catalog
        self._cooldown_until = 0.0
        self._vector_state: bool | None = None

    @staticmethod
    def _fallback(entries: list[Any]) -> ToolSelection:
        names = [str(getattr(entry, "name", "") or "") for entry in entries]
        return ToolSelection(entries=list(entries), ranked=names, selected=names)

    async def _eligible_entries(
        self,
        entries: list[Any],
        *,
        mount: str,
        user_id: str | None,
        registry: Any,
        auth_store: Any,
    ) -> list[Any]:
        return await filter_eligible_tools(
            entries,
            mount=mount,
            user_id=user_id,
            registry=registry,
            auth_store=auth_store,
        )

    @staticmethod
    def _scope(entry: Any, registry: Any, user_id: str | None) -> str:
        plugin = str(getattr(entry, "plugin", "") or "")
        manifest = None
        if registry is not None:
            manifest = getattr(registry, "manifests", {}).get(plugin)
        if manifest is not None:
            builtin = bool(getattr(manifest, "builtin", False))
        else:
            raw_builtin = getattr(entry, "builtin", True)
            builtin = bool(raw_builtin)
        if builtin:
            return "global"
        return f"user:{user_id or ''}"

    def _catalog_documents(
        self,
        entries: Iterable[Any],
        *,
        user_id: str | None,
        registry: Any,
    ) -> dict[str, list[CatalogDocument]]:
        grouped: dict[str, list[CatalogDocument]] = {}
        for entry in entries:
            name = str(getattr(entry, "name", "") or "")
            if not name:
                continue
            scope = self._scope(entry, registry, user_id)
            text = tool_text(entry)
            mounts = tuple(
                str(mount) for mount in (getattr(entry, "mounts", ()) or ())
            )
            grouped.setdefault(scope, []).append(CatalogDocument(
                scope=scope,
                kind="tool",
                name=name,
                plugin=str(getattr(entry, "plugin", "") or ""),
                mount=mounts,
                display_name=str(getattr(entry, "display_name", "") or name),
                text=text,
            ))
        return grouped

    def _vector_warning(self, exc: Exception) -> None:
        if self._vector_state is not False:
            logger.warning(
                "[tool-router] vector catalog unavailable; using lexical ranking (%s)",
                type(exc).__name__,
            )
        self._vector_state = False
        self._cooldown_until = self.clock() + self.config.cooldown_s

    async def select(
        self,
        entries: Iterable[Any],
        *,
        mount: str,
        user_id: str | None,
        query: str,
        pinned: Iterable[str] = (),
        registry: Any = None,
        auth_store: Any = None,
    ) -> ToolSelection:
        raw = list(entries)
        try:
            current = await self._eligible_entries(
                raw,
                mount=mount,
                user_id=user_id,
                registry=registry,
                auth_store=auth_store,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed, never expose unfiltered tools
            logger.warning(
                "[tool-router] tool filtering failed; returning no tools (%s)",
                type(exc).__name__,
            )
            return ToolSelection([], [], [], degraded=True, reason=type(exc).__name__)
        if not current:
            return ToolSelection([], [], [])
        try:
            names = [str(getattr(entry, "name", "") or "") for entry in current]
            if (
                not self.config.enabled
                or not str(query or "").strip()
                or len(current) <= self.config.top_k
            ):
                return self._fallback(current)
            documents = {name: tool_text(entry) for name, entry in zip(names, current)}
            lexical = [
                name for name, _ in bm25_rank(query, documents)
            ]
            vector: list[str] = []
            degraded = False
            reason = ""
            if (
                self.config.vector
                and self.catalog is not None
                and self.clock() >= self._cooldown_until
            ):
                async def vector_rank() -> list[Any]:
                    grouped = self._catalog_documents(
                        current, user_id=user_id, registry=registry,
                    )
                    own_scope = f"user:{user_id or ''}"
                    if own_scope not in grouped:
                        grouped[own_scope] = []
                    for scope, scope_docs in grouped.items():
                        await self.catalog.sync(scope, scope_docs)
                    return await asyncio.wait_for(
                        self.catalog.search(
                            list(grouped), mount, query, self.config.top_k,
                        ),
                        timeout=self.config.timeout_s,
                    )

                try:
                    returned = await vector_rank()
                    allowed = set(names)
                    vector = [
                        str(name) for name in returned if str(name) in allowed
                    ]
                    self._vector_state = True
                except (CatalogUnavailable, TimeoutError) as exc:
                    self._vector_warning(exc)
                    vector = []
                    degraded = True
                    reason = f"vector_unavailable:{type(exc).__name__}"
            rankings = [lexical]
            if vector:
                rankings.append(vector)
            ranked = rrf_fuse(rankings)
            valid_pinned = {
                str(name) for name in pinned if str(name) in set(names)
            }
            chosen = valid_pinned | set(ranked[:self.config.top_k])
            selected_entries = [
                entry for entry, name in zip(current, names)
                if name in chosen
            ]
            selected = [
                str(getattr(entry, "name", "") or "")
                for entry in selected_entries
            ]
            return ToolSelection(
                selected_entries,
                ranked,
                selected,
                degraded=degraded,
                reason=reason,
                mode="hybrid" if vector else "lexical",
            )
        except Exception as exc:  # noqa: BLE001 - availability must never depend on routing
            logger.warning(
                "[tool-router] routing failed; using bounded fallback (%s)",
                type(exc).__name__,
            )
            return bounded_tool_selection(
                current,
                query=str(query or ""),
                pinned=pinned,
                top_k=self.config.top_k,
                reason=type(exc).__name__,
            )


_default_router: ToolRouter | None = None
_default_router_lock = threading.Lock()


def get_default_tool_router() -> ToolRouter:
    """Return the process-wide router, created lazily from current configuration."""
    global _default_router
    if _default_router is None:
        with _default_router_lock:
            if _default_router is None:
                _default_router = ToolRouter()
    return _default_router


def reset_default_tool_router() -> None:
    """Clear the lazy singleton (primarily for isolated tests)."""
    global _default_router
    with _default_router_lock:
        _default_router = None
