# tests/test_rag_store.py
import pytest

from src.knowledge.paths import xhs_available
from src.rag_store import RAGStore

# 只用手写攻略目录，避免测试依赖 488MB 采集快照
GUIDES = "data/guides"
requires_snapshot = pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)


def test_index_and_search():
    store = RAGStore(guide_dir=GUIDES, xhs_dir=None)
    store.index_all()
    assert store._indexed is True


def test_search_returns_chunks():
    store = RAGStore(guide_dir=GUIDES, xhs_dir=None)
    results = store.search("东京", "美食")
    assert len(results) > 0
    assert results[0].content
    assert results[0].src.endswith(".md")


def test_search_relevance():
    store = RAGStore(guide_dir=GUIDES, xhs_dir=None)
    results = store.search("大阪", "签证")
    assert len(results) > 0
    assert "签证" in results[0].content


# --- Agent 3：城市过滤（修复"问成都答东京"） ---

def test_search_filters_by_city():
    """检索必须按城市硬过滤。

    修复前：纯向量检索在全库找最相似的 chunk。库里只有东京/大阪时，
    ``search("成都")`` 必然返回它们，且返回非空，下游无法分辨
    "找到了"与"没找到却硬凑"。
    """
    store = RAGStore(guide_dir=GUIDES, xhs_dir=None)
    results = store.search("东京", "美食")
    assert results, "东京应有结果"
    assert all("东京" in c.src for c in results), \
        f"东京查询不应返回其他城市: {[c.src for c in results]}"


def test_search_unknown_city_returns_empty_not_other_cities():
    """无该城市数据时如实返回空，不得用其他城市结果填充。

    这是本模块最重要的一条：**返回不相关结果比返回空结果更有害**，
    因为 planner 会把它当真实依据写进行程。
    """
    store = RAGStore(guide_dir=GUIDES, xhs_dir=None)
    assert store.search("火星", "美食") == []


def test_search_does_not_cross_cities():
    """库里有东京和大阪两城，查东京不得混入大阪。"""
    store = RAGStore(guide_dir=GUIDES, xhs_dir=None)
    for city in ("东京", "大阪"):
        results = store.search(city, "签证")
        assert results
        assert all(city in c.src for c in results), \
            f"{city} 查询混入了其他城市: {[c.src for c in results]}"


# --- Agent 3：采集数据接入 ---

def test_xhs_docs_are_indexed():
    store = RAGStore(guide_dir=GUIDES)
    store.index_all()
    assert store.collection.count() > 3   # 手写 2 篇不足此数，必有采集数据


@requires_snapshot
def test_xhs_search_returns_traceable_source():
    """采集笔记结果必须带可追溯来源。"""
    store = RAGStore(guide_dir=GUIDES)
    results = store.search("成都", "美食")
    assert results, "成都应有小红书笔记"
    for c in results:
        assert "成都" in c.src
        assert c.src.startswith("小红书/")
        # 原文链接与作者是溯源底线
        assert c.metadata.get("url", "").startswith("https://")
        assert c.metadata.get("author")


@requires_snapshot
def test_xhs_and_guides_coexist():
    """国内城市走采集数据、东京大阪走手写攻略，两条来源都能命中。"""
    store = RAGStore(guide_dir=GUIDES)
    assert store.search("成都", "美食")[0].src.startswith("小红书/")
    assert store.search("东京", "美食")[0].src.endswith(".md")


@requires_snapshot
def test_thin_notes_are_not_indexed():
    """正文过薄的笔记不作为攻略依据进索引，避免拿口号当依据。"""
    from src.knowledge import load_xhs_docs
    store = RAGStore(guide_dir=GUIDES)
    store.index_all()
    indexed = set(store.collection.get(include=[])["ids"])
    thin = [d for d in load_xhs_docs() if not d.is_usable_advice]
    assert thin, "真实数据应含过薄笔记，否则本用例无意义"
    assert not (indexed & {d.doc_id for d in thin})


def test_reindex_is_idempotent_across_stores():
    """重复导入不制造重复文档——派生索引可随时重建。"""
    a = RAGStore(guide_dir=GUIDES)
    a.index_all()
    b = RAGStore(guide_dir=GUIDES)
    b.index_all()
    assert a.collection.count() == b.collection.count()


def test_missing_xhs_snapshot_degrades_gracefully():
    """采集快照缺失时降级为仅有手写攻略，不让检索整体不可用。"""
    store = RAGStore(guide_dir=GUIDES, xhs_dir="data/does_not_exist")
    store.index_all()
    results = store.search("东京", "美食")
    assert results, "快照缺失不应影响手写攻略检索"


@pytest.mark.parametrize("city", ["成都", "北京", "上海"])
@requires_snapshot
def test_multiple_xhs_cities_are_filterable(city):
    store = RAGStore(guide_dir=GUIDES)
    results = store.search(city, "美食")
    assert results, f"{city} 应有采集笔记"
    assert all(city in c.src for c in results)
