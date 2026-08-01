# tests/test_rag_store.py
from src.rag_store import RAGStore


def test_index_and_search():
    store = RAGStore(guide_dir="data/guides")
    store.index_all()
    assert store._indexed is True


def test_search_returns_chunks():
    store = RAGStore(guide_dir="data/guides")
    results = store.search("东京", "美食")
    assert len(results) > 0
    assert results[0].content
    assert results[0].src.endswith(".md")


def test_search_relevance():
    store = RAGStore(guide_dir="data/guides")
    results = store.search("大阪", "签证")
    assert len(results) > 0
    assert "签证" in results[0].content