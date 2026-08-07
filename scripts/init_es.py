"""初始化 ES：创建 tripflow_memory 索引"""
import asyncio
from elasticsearch import AsyncElasticsearch

INDEX_NAME = "tripflow_memory"
SETTINGS = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        "analysis": {
            "analyzer": {
                "ik_analyzer": {"type": "custom", "tokenizer": "ik_max_word"},
            }
        },
    },
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "user_id": {"type": "keyword", "null_value": "__system__"},
            "content": {"type": "text", "analyzer": "ik_analyzer"},
            "content_vector": {
                "type": "dense_vector",
                "dims": 768,
                "index": True,
                "similarity": "cosine",
            },
            "type": {"type": "keyword"},
            "city": {"type": "keyword"},
            "tags": {"type": "keyword"},
            "confidence": {"type": "float"},
            "source": {"type": "keyword"},
            "created_at": {"type": "date"},
        },
    },
}


async def main():
    es = AsyncElasticsearch("http://localhost:9200")
    if await es.indices.exists(index=INDEX_NAME):
        print(f"删除已有索引: {INDEX_NAME}")
        await es.indices.delete(index=INDEX_NAME)
    await es.indices.create(index=INDEX_NAME, **SETTINGS)
    await es.close()
    print(f"ES 索引创建成功: {INDEX_NAME}")


if __name__ == "__main__":
    asyncio.run(main())