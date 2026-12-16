"""Rebuild all three Step 3a ES indices from MySQL.

The operation is idempotent: document ids are the MySQL row ids, so re-running
overwrites the same documents and leaves no duplicates.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.memory.search import ElasticSearchIndex, document_for
from src.memory.embedding import (
    EmbeddingEnricher,
    EmbeddingProvider,
    get_embedding_provider,
)
from src.trips.db import close_pool, create_pool


async def reindex(prefix: str | None = None, *, pool: object | None = None,
                  index: ElasticSearchIndex | None = None,
                  embedding_provider: EmbeddingProvider | None = None) -> dict[str, int]:
    if prefix is not None:
        os.environ["TRIPFLOW_ES_INDEX_PREFIX"] = prefix
    owned_pool = pool is None
    owned_index = index is None
    index = index or ElasticSearchIndex()
    provider = (
        embedding_provider
        if embedding_provider is not None
        else getattr(index, "embedding_provider", None)
    )
    enricher = EmbeddingEnricher(provider)
    pool = pool or await create_pool()
    counts = {"conv_messages": 0, "conv_topics": 0, "memory_items": 0}
    try:
        await index.ensure_indices()
        async with pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, user_id, conversation_id, topic_id, trip_id, "
                        "turn_index, seq, role, content, created_at "
                        "FROM conversation_messages ORDER BY id",
                    )
                    for row in await cur.fetchall():
                        row = dict(row)
                        await index.upsert(
                            "conv_messages", str(row["id"]),
                            document_for("conv_messages", row),
                        )
                        counts["conv_messages"] += 1

                    await cur.execute(
                        "SELECT topic_id, user_id, conversation_id, trip_id, title, "
                        "status, block, last_turn_index, updated_at "
                        "FROM conversation_topics ORDER BY topic_id",
                    )
                    for row in await cur.fetchall():
                        row = dict(row)
                        await index.upsert(
                            "conv_topics", str(row["topic_id"]),
                            document_for("conv_topics", row),
                        )
                        counts["conv_topics"] += 1

                    await cur.execute(
                        "SELECT id, user_id, scope, trip_id, category, value, "
                        "source, status, updated_at FROM memory_items ORDER BY id",
                    )
                    for row in await cur.fetchall():
                        row = dict(row)
                        document = await enricher.enrich(
                            document_for("memory_items", row),
                        )
                        await index.upsert(
                            "memory_items", str(row["id"]),
                            document,
                        )
                        counts["memory_items"] += 1
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        await index.refresh()
        return counts
    finally:
        if owned_pool:
            await close_pool(pool)
        if owned_index:
            await index.close()


async def main() -> int:
    try:
        provider = get_embedding_provider()
        index = ElasticSearchIndex(embedding_provider=provider)
        try:
            counts = await reindex(index=index, embedding_provider=provider)
        finally:
            await index.close()
    except Exception as exc:  # noqa: BLE001
        print(f"[error] reindex failed: {exc}", file=sys.stderr)
        return 1
    print(
        "reindexed "
        + ", ".join(f"{name}={count}" for name, count in counts.items())
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
