"""Create the three Step 3a Elasticsearch indices.

The indices are derived from MySQL and use the IK analyzer. ``conv_messages``,
``conv_topics`` and ``memory_items`` are the only memory/search indices this
step owns; the old ``tripflow_memory`` schema is intentionally not reused.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from elasticsearch import AsyncElasticsearch

from src.memory.search import (
    ANALYZER,
    FALLBACK_ANALYZER,
    IK_ANALYZER,
    index_names,
    mapping_for,
)

ES_URL = os.getenv("ES_URL", "http://localhost:9200")
TOKENIZER = os.getenv("ES_TOKENIZER", IK_ANALYZER)
FALLBACK_TOKENIZER = os.getenv("ES_FALLBACK_TOKENIZER", FALLBACK_ANALYZER)


async def ik_installed(es: AsyncElasticsearch) -> bool:
    try:
        plugins = await es.cat.plugins(format="json")
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 查询插件列表失败（{exc}），按未安装 IK 处理")
        return False
    return any("analysis-ik" in str(item.get("component", "")) for item in plugins)


async def create_indices(es: AsyncElasticsearch, tokenizer: str) -> list[str]:
    names = index_names()
    for aggregate, name in names.items():
        if await es.indices.exists(index=name):
            print(f"删除已有派生索引: {name}")
            await es.indices.delete(index=name)
        await es.indices.create(index=name, **mapping_for(aggregate, tokenizer))
    response = await es.indices.analyze(
        index=names["conv_messages"],
        analyzer=ANALYZER,
        text="故宫博物院门票怎么预约",
    )
    return [token["token"] for token in response["tokens"]]


async def main() -> int:
    es = AsyncElasticsearch(ES_URL, request_timeout=30)
    try:
        try:
            info = await es.info()
        except Exception as exc:  # noqa: BLE001
            print(f"[error] 连不上 ES {ES_URL}: {exc}", file=sys.stderr)
            return 1
        print(f"ES {info['version']['number']} @ {ES_URL}")
        tokenizer = TOKENIZER if await ik_installed(es) else FALLBACK_TOKENIZER
        if tokenizer != TOKENIZER:
            print(f"[warn] 未检测到 analysis-ik，降级用 {FALLBACK_TOKENIZER} 分词")
        try:
            tokens = await create_indices(es, tokenizer)
        except Exception as exc:
            if tokenizer == FALLBACK_TOKENIZER:
                raise
            print(f"[warn] IK 建索引失败（{exc}），回退到 {FALLBACK_TOKENIZER}")
            tokens = await create_indices(es, FALLBACK_TOKENIZER)
            tokenizer = FALLBACK_TOKENIZER
        print(
            f"索引创建成功: {', '.join(index_names().values())} "
            f"(tokenizer={tokenizer})"
        )
        print(f"分词自检: {' / '.join(tokens[:12])}")
        return 0
    finally:
        await es.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
