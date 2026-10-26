"""ES 统一检索 — BM25 + 向量混合，手动 RRF 融合（避免付费 license）"""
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
        """BM25 + kNN 混合检索，手动 RRF 融合（避免 ES 付费 license）"""
        # 1. BM25 检索
        bm25_must = [{"match": {"content": query}}]
        if user_id:
            bm25_must.append({"term": {"user_id": user_id}})
        if doc_type:
            bm25_must.append({"term": {"type": doc_type}})
        bm25_resp = await self.es.search(
            index=INDEX,
            query={"bool": {"must": bm25_must}},
            size=top_k,
        )

        # 2. kNN 向量检索
        knn_filter = None
        if user_id:
            knn_filter = {"term": {"user_id": user_id}}
        knn_resp = await self.es.search(
            index=INDEX,
            knn={
                "field": "content_vector",
                "query_vector": embedding,
                "k": top_k,
                "num_candidates": 100,
                "filter": knn_filter,
            },
            size=top_k,
        )

        # 3. 手动 RRF 融合两路结果
        RANK_C = 60
        merged: dict[str, dict] = {}
        for i, hit in enumerate(bm25_resp["hits"]["hits"]):
            merged[hit["_id"]] = {"hit": hit, "score": 1.0 / (i + RANK_C)}
        for i, hit in enumerate(knn_resp["hits"]["hits"]):
            if hit["_id"] in merged:
                merged[hit["_id"]]["score"] += 1.0 / (i + RANK_C)
            else:
                merged[hit["_id"]] = {"hit": hit, "score": 1.0 / (i + RANK_C)}

        sorted_items = sorted(merged.values(), key=lambda x: x["score"], reverse=True)[:top_k]
        docs = []
        for item in sorted_items:
            src = item["hit"]["_source"]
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