"""Embedding 抽象 — 768 维，OpenAI 兼容"""
import os
from openai import AsyncOpenAI


class Embedder:
    def __init__(self, model: str = "text-embedding-3-small", dim: int = 768,
                 api_key: str | None = None, base_url: str | None = None):
        self.model = model
        self.dim = dim
        self._client = AsyncOpenAI(
            api_key=api_key or os.getenv("OPENAI_API_KEY"),
            base_url=base_url,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        resp = await self._client.embeddings.create(
            model=self.model, input=texts, dimensions=self.dim,
        )
        ordered = sorted(resp.data, key=lambda d: d.index)
        return [d.embedding for d in ordered]

    def embed_sync(self, texts: list[str]) -> list[list[float]]:
        import asyncio
        return asyncio.run(self.embed(texts))