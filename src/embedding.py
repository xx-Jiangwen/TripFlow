"""DashScope embedding provider and memory-document vector helpers."""

from __future__ import annotations

import logging
import math
import os
import time
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from dotenv import load_dotenv

from src.observability.trace import get_current_trace

load_dotenv()

logger = logging.getLogger("tripflow")

MAX_EMBEDDING_BATCH_SIZE = 10
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


class EmbeddingUnavailable(RuntimeError):
    """The embedding service cannot return a usable vector right now."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]:
        ...


def _env(name: str, default: Any) -> str:
    value = os.getenv(name)
    return value.strip() if value is not None and value.strip() else str(default)


def embedding_config() -> dict[str, Any]:
    try:
        import yaml

        config = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / "config/config.yaml").read_text()
        ) or {}
        section = (config.get("memory") or {}).get("embedding") or {}
    except Exception:
        section = {}
    return {
        "provider": _env(
            "TRIPFLOW_EMBEDDING_PROVIDER", section.get("provider", "none"),
        ).lower(),
        "model": _env(
            "TRIPFLOW_EMBEDDING_MODEL", section.get("model", "text-embedding-v4"),
        ),
        "dimensions": int(_env(
            "TRIPFLOW_EMBEDDING_DIMENSIONS", section.get("dimensions", 1024),
        )),
        "timeout_s": float(section.get("timeout_s", 5)),
        "base_url": _env(
            "TRIPFLOW_EMBEDDING_BASE_URL", section.get("base_url", DEFAULT_BASE_URL),
        ),
        "api_key_env": str(section.get("api_key_env") or "DASHSCOPE_API_KEY"),
    }


def _vector_from_item(item: Any) -> tuple[int | None, Any]:
    if isinstance(item, dict):
        index = item.get("index")
        return (int(index) if index is not None else None), item.get("embedding")
    index = getattr(item, "index", None)
    return (int(index) if index is not None else None), getattr(item, "embedding", None)


class DashScopeEmbeddingProvider:
    """OpenAI-compatible DashScope embeddings with strict response validation."""

    max_batch_size = MAX_EMBEDDING_BATCH_SIZE

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        client: Any = None,
    ):
        cfg = embedding_config() if config is None else config
        self.model = str(cfg["model"])
        self.dimensions = int(cfg["dimensions"])
        self.timeout_s = float(cfg.get("timeout_s", 5))
        self.base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL)
        self._api_key_env = str(cfg.get("api_key_env") or "DASHSCOPE_API_KEY")
        self._api_key = os.getenv(self._api_key_env)
        if not self._api_key:
            raise EmbeddingUnavailable(
                f"{self._api_key_env} is not set",
            )
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self.base_url,
                timeout=self.timeout_s,
                max_retries=0,
            )
        return self._client

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not isinstance(text, str) for text in texts):
            raise EmbeddingUnavailable("embedding inputs must be strings")
        vectors: list[list[float]] = []
        try:
            client = self._get_client()
        except Exception as exc:  # noqa: BLE001 - never expose key/config details
            raise EmbeddingUnavailable(
                f"embedding client failed: {type(exc).__name__}",
            ) from None
        for start in range(0, len(texts), self.max_batch_size):
            batch = texts[start:start + self.max_batch_size]
            try:
                response = await client.embeddings.create(
                    model=self.model,
                    input=batch,
                    dimensions=self.dimensions,
                    encoding_format="float",
                )
            except Exception as exc:  # noqa: BLE001 - key must never be logged
                raise EmbeddingUnavailable(
                    f"embedding request failed: {type(exc).__name__}",
                ) from None
            data = getattr(response, "data", None)
            if not isinstance(data, list) or len(data) != len(batch):
                raise EmbeddingUnavailable("embedding response has the wrong vector count")
            indexed = [_vector_from_item(item) for item in data]
            indexes = [index for index, _ in indexed]
            if all(index is not None for index in indexes):
                if sorted(indexes) != list(range(len(batch))):
                    raise EmbeddingUnavailable(
                        "embedding response has invalid vector indexes",
                    )
                indexed.sort(key=lambda item: item[0])
            for _, raw in indexed:
                if not isinstance(raw, (list, tuple)) or len(raw) != self.dimensions:
                    raise EmbeddingUnavailable(
                        "embedding response has the wrong vector dimension",
                    )
                try:
                    vector = [float(value) for value in raw]
                except (TypeError, ValueError):
                    raise EmbeddingUnavailable(
                        "embedding response contains non-numeric values",
                    ) from None
                if not all(math.isfinite(value) for value in vector):
                    raise EmbeddingUnavailable(
                        "embedding response contains non-finite values",
                    )
                vectors.append(vector)
        return vectors


def get_embedding_provider(
    config: dict[str, Any] | None = None,
) -> EmbeddingProvider | None:
    cfg = embedding_config() if config is None else config
    provider = str(cfg.get("provider") or "none").strip().lower()
    if provider == "none":
        logger.warning("[embedding] disabled: provider=none")
        return None
    if provider != "dashscope":
        logger.warning("[embedding] disabled: unsupported provider=%s", provider)
        return None
    key_env = str(cfg.get("api_key_env") or "DASHSCOPE_API_KEY")
    if not os.getenv(key_env):
        logger.warning("[embedding] disabled: %s is not set", key_env)
        return None
    try:
        return DashScopeEmbeddingProvider(cfg)
    except EmbeddingUnavailable as exc:
        logger.warning("[embedding] disabled: %s", exc)
        return None


async def embed_with_trace(
    provider: EmbeddingProvider,
    texts: list[str],
) -> list[list[float]]:
    """Call a provider and record one model-only embedding span per call."""
    if not texts:
        return []
    started = time.perf_counter()
    status = "OK"
    try:
        return await provider.embed(texts)
    except BaseException:
        status = "ERROR"
        raise
    finally:
        trace = get_current_trace()
        if trace is not None:
            trace.record_embedding(
                provider.model,
                int((time.perf_counter() - started) * 1000),
                status=status,
            )


class EmbeddingEnricher:
    """Attach vectors to memory documents and log once per provider outage."""

    def __init__(self, provider: EmbeddingProvider | None):
        self.provider = provider
        self.unavailable = False

    async def enrich(self, document: dict[str, Any]) -> dict[str, Any]:
        if self.provider is None:
            return document
        try:
            vectors = await embed_with_trace(
                self.provider, [str(document.get("content") or "")],
            )
            if (
                len(vectors) != 1
                or len(vectors[0]) != int(self.provider.dimensions)
            ):
                raise EmbeddingUnavailable("embedding provider returned the wrong shape")
            document["embedding"] = vectors[0]
            self.unavailable = False
        except EmbeddingUnavailable as exc:
            if not self.unavailable:
                logger.warning(
                    "[embedding] unavailable; indexing memory without vectors: %s",
                    type(exc).__name__,
                )
                self.unavailable = True
        return document
