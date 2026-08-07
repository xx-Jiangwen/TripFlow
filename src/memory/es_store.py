"""ES 统一检索 — BM25 + 向量混合，RRF 融合"""
from src.memory.models import MemoryDocument

INDEX = "tripflow_memory"


class ESStore:
    def __init__(self, client=None, url: str | None = None):
        self.es = client
        if client is None:
            self._lazy_client(url)

    def _lazy_client(self, url=None):
        from elasticsearch import AsyncElasticsearch
        self.es = AsyncElasticsearch(url or "http://localhost:9200")

    async def index_document(self, doc: MemoryDocument, doc_id: str | None = None):
        body = doc.model_dump(exclude_none=True)
        if doc.user_id is None:
            body["user_id"] = "__system__"
        if doc_id is None:
            doc_id = f"{doc.doc_type}_{abs(hash(body['content']))}"
        return await self.es.index(index=INDEX, document=body, id=doc_id)

    async def delete_document(self, doc_id: str):
        return await self.es.delete(index=INDEX, id=doc_id)

    async def hybrid_search(self, user_id: str | None, query: str,
                            embedding: list[float], top_k: int = 10,
                            doc_type: str | None = None) -> list[MemoryDocument]:
        """BM25 + kNN 混合检索，RRF 融合"""
        must = []
        if user_id:
            must.append({"term": {"user_id": user_id}})
        if doc_type:
            must.append({"term": {"type": doc_type}})
        must.append({"match": {"content": query}})

        knn_filter = {}
        if user_id:
            knn_filter = {"term": {"user_id": user_id}}

        query_body = {
            "query": {"bool": {"must": must}},
            "knn": {
                "field": "content_vector",
                "query_vector": embedding,
                "k": top_k,
                "num_candidates": 100,
                "filter": knn_filter,
            },
            "rank": {"rrf": {"rank_constant": 60}},
            "size": top_k,
        }
        resp = await self.es.search(index=INDEX, **query_body)
        docs = []
        for hit in resp["hits"]["hits"]:
            src = hit["_source"]
            docs.append(MemoryDocument(
                content=src["content"],
                doc_type=src.get("type", "guide"),
                user_id=src.get("user_id"),
                city=src.get("city"),
                tags=src.get("tags", []),
                confidence=src.get("confidence", 1.0),
                source=src.get("source"),
            ))
        return docs

    async def index_guide_chunks(self, guide_dir: str, embedder):
        """索引攻略知识（替代原有 Chroma 索引，迁移用）"""
        from pathlib import Path
        from src.rag_store import RAGStore
        rag = RAGStore(guide_dir=guide_dir)
        chunks = rag._chunk_all()
        texts = [c["content"] for c in chunks]
        vectors = await embedder.embed(texts)
        for i, c in enumerate(chunks):
            doc = MemoryDocument(
                content=c["content"],
                doc_type="guide",
                tags=[c["metadata"].get("title", "")],
                embedding=vectors[i],
                source=c["metadata"].get("src"),
            )
            await self.index_document(doc)