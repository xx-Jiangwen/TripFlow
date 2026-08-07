"""测试 ES 统一检索"""
import pytest
from src.memory.models import MemoryDocument
from src.memory.es_store import ESStore, INDEX


class FakeES:
    def __init__(self):
        self.indexed = []
        self.deleted = []
        self.search_results = {"hits": {"hits": []}}

    async def index(self, index, document, id=None, **kw):
        self.indexed.append((index, id, document))
        return {"result": "created", "_id": id}

    async def delete(self, index, id):
        self.deleted.append((index, id))
        return {"result": "deleted"}

    async def search(self, index, **kw):
        return self.search_results


class FakeEmbed:
    async def embed(self, texts):
        return [[0.1] * 768 for _ in texts]


@pytest.mark.asyncio
async def test_index_document():
    es = FakeES()
    store = ESStore(client=es)
    doc = MemoryDocument(user_id="u1", content="不吃海鲜", doc_type="preference")
    await store.index_document(doc, doc_id="doc_1")
    assert es.indexed[0][0] == INDEX
    assert es.indexed[0][1] == "doc_1"
    assert es.indexed[0][2]["content"] == "不吃海鲜"


@pytest.mark.asyncio
async def test_index_document_auto_id():
    es = FakeES()
    store = ESStore(client=es)
    doc = MemoryDocument(content="东京攻略", doc_type="guide")
    await store.index_document(doc)
    assert es.indexed[0][0] == INDEX
    # 自动生成的 ID 以 guide_ 开头
    assert es.indexed[0][1].startswith("guide_")


@pytest.mark.asyncio
async def test_hybrid_search_empty():
    es = FakeES()
    store = ESStore(client=es)
    docs = await store.hybrid_search("u1", "东京攻略", [0.1] * 768)
    assert docs == []


@pytest.mark.asyncio
async def test_hybrid_search_results():
    es = FakeES()
    es.search_results = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "content": "东京攻略内容",
                        "type": "guide",
                        "user_id": "__system__",
                        "city": "东京",
                        "tags": ["概述"],
                        "confidence": 1.0,
                        "source": "东京攻略.md",
                    }
                }
            ]
        }
    }
    store = ESStore(client=es)
    docs = await store.hybrid_search(None, "东京攻略", [0.1] * 768)
    assert len(docs) == 1
    assert docs[0].content == "东京攻略内容"
    assert docs[0].doc_type == "guide"


@pytest.mark.asyncio
async def test_delete_document():
    es = FakeES()
    store = ESStore(client=es)
    await store.delete_document("doc_1")
    assert es.deleted[0] == (INDEX, "doc_1")


@pytest.mark.asyncio
async def test_hybrid_search_with_doc_type():
    es = FakeES()
    es.search_results = {"hits": {"hits": []}}
    store = ESStore(client=es)
    docs = await store.hybrid_search("u1", "东京", [0.1] * 768, doc_type="guide")
    assert docs == []