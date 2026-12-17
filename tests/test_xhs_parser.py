"""Agent 3 采集数据解析测试。

这些用例锚定的是**真实数据的特性**，不是构造的理想输入。每一条都对应
`data/xhs_travel_dataset/` 里实际存在的情况——包括那些会让朴素实现出错
的脏数据。
"""

import pytest

from src.knowledge.paths import xhs_available, xhs_dir
from src.knowledge.xhs_parser import (
    INDEX_VERSION,
    SNAPSHOT_DATE,
    KnowledgeDoc,
    TextQuality,
    classify_text_quality,
    extract_note_id,
    load_xhs_docs,
    parse_post_row,
)

CITY_MD = xhs_dir()
requires_snapshot = pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)


# --- 字段解析 ---

def test_extract_note_id_from_url():
    url = "https://www.xiaohongshu.com/explore/6a670af3000000000903426d?xsec_token=ABC=&xsec_source=pc_feed"
    assert extract_note_id(url) == "6a670af3000000000903426d"


def test_extract_note_id_ignores_token():
    """xsec_token 是时效签名，不得进稳定键——否则链接过期即失去身份。"""
    a = extract_note_id("https://www.xiaohongshu.com/explore/abc123?xsec_token=OLD")
    b = extract_note_id("https://www.xiaohongshu.com/explore/abc123?xsec_token=NEW")
    assert a == b == "abc123"


def test_extract_note_id_missing_returns_empty():
    assert extract_note_id("") == ""
    assert extract_note_id(None) == ""
    assert extract_note_id("https://example.com/nothing") == ""


def test_parse_tags_splits_on_hash():
    doc = parse_post_row({
        "城市": "成都", "原文链接": "https://www.xiaohongshu.com/explore/aaa1b2",
        "话题标签": "#成都旅游 #成都美食 #避雷",
    })
    assert doc.tags == ["成都旅游", "成都美食", "避雷"]


def test_parse_tags_empty_is_empty_list():
    doc = parse_post_row({
        "城市": "成都", "原文链接": "https://www.xiaohongshu.com/explore/aaa1b2",
        "话题标签": "",
    })
    assert doc.tags == []


@pytest.mark.parametrize("raw,expected", [("", 0), (None, 0), ("1.2万", 0), ("2051", 2051), ("  71 ", 71)])
def test_to_int_tolerates_dirty_values(raw, expected):
    """互动数脏值不该让整行报废——它只是排序参考。"""
    doc = parse_post_row({
        "城市": "成都", "原文链接": "https://www.xiaohongshu.com/explore/aaa1b2",
        "点赞": raw,
    })
    assert doc.likes == expected


# --- 必要字段缺失 ---

def test_row_without_city_is_skipped():
    """无城市归属无法建立稳定 ID——宁可不索引，也不造假 ID。"""
    assert parse_post_row({"原文链接": "https://www.xiaohongshu.com/explore/aaa1b2"}) is None


def test_row_without_note_id_is_skipped():
    assert parse_post_row({"城市": "成都", "原文链接": "https://example.com/x"}) is None


# --- 文本质量分级 ---

def test_empty_body_with_images_is_image_only():
    """图片型笔记：标记为图片引用，不假设已完成 OCR。"""
    assert classify_text_quality("", 18) == TextQuality.IMAGE_ONLY


def test_empty_body_without_images_is_thin():
    assert classify_text_quality("   ", 0) == TextQuality.THIN


def test_short_body_is_thin():
    assert classify_text_quality("相信我，西安一日游就这么玩", 3) == TextQuality.THIN


def test_substantial_body_is_ok():
    assert classify_text_quality("玩" * 200, 0) == TextQuality.OK


def test_thin_doc_is_not_usable_advice():
    doc = KnowledgeDoc(doc_id="x", city="西安", title="t",
                       body="相信我，就这么玩", text_quality=TextQuality.THIN)
    assert doc.is_usable_advice is False


def test_ok_doc_is_usable_advice():
    doc = KnowledgeDoc(doc_id="x", city="成都", title="t",
                       body="攻略" * 100, text_quality=TextQuality.OK)
    assert doc.is_usable_advice is True


# --- 稳定 ID 与来源标注 ---

def test_doc_id_includes_city():
    """ID 必须含城市：同一篇笔记可被采集到多个城市下。

    真实案例（编号 136/150）："国庆兰州银川无广五天游攻略"同时挂在
    兰州和银川。只用 note_id 会让后者覆盖前者，银川用户就搜不到。
    """
    doc = parse_post_row({
        "城市": "兰州", "原文链接": "https://www.xiaohongshu.com/explore/dup1ab",
    })
    assert doc.doc_id == "xhs:兰州:dup1ab"


def test_display_src_is_human_readable():
    doc = KnowledgeDoc(doc_id="x", city="成都", title="成都逛吃推荐",
                       body="正文", note_id="6a5c69c1")
    assert doc.display_src == "小红书/成都/成都逛吃推荐"


def test_display_src_falls_back_to_note_id_when_title_blank():
    """标题缺失时用 ID 兜底，不能产出空来源。"""
    doc = KnowledgeDoc(doc_id="x", city="成都", title="   ", body="正文", note_id="abc123")
    assert "abc123" in doc.display_src


def test_metadata_omits_empty_tags():
    """Chroma 拒收空 metadata 列表，空 tags 必须省略而非传空列表。

    真实数据中"成都逛吃推荐"无话题标签，原样传入会让整批索引入库失败。
    """
    doc = KnowledgeDoc(doc_id="x", city="成都", title="t", body="正文", tags=[])
    assert "tags" not in doc.to_metadata()


def test_metadata_keeps_nonempty_tags():
    doc = KnowledgeDoc(doc_id="x", city="成都", title="t", body="正文", tags=["成都美食"])
    assert doc.to_metadata()["tags"] == ["成都美食"]


# --- searchable_text ---

def test_searchable_text_includes_title_tags_body():
    """标签含大量地点词（如"#玉林路没有尽头"），是结构性最强的景点线索。

    只索引正文会丢掉这部分召回。
    """
    doc = KnowledgeDoc(doc_id="x", city="成都", title="成都三天两夜",
                       body="正文内容", tags=["玉林路没有尽头"])
    text = doc.searchable_text()
    assert "成都三天两夜" in text
    assert "玉林路没有尽头" in text
    assert "正文内容" in text


# --- 真实快照导入 ---

@requires_snapshot
def test_loads_all_docs_from_real_snapshot():
    docs = load_xhs_docs(CITY_MD)
    assert len(docs) == 160
    assert len({d.city for d in docs}) == 32


@requires_snapshot
def test_cross_listed_note_is_preserved_for_both_cities():
    """同一 note_id 在两个城市下都要保留——两个城市都是它真实的适用对象。"""
    docs = load_xhs_docs(CITY_MD)
    dup = [d for d in docs if d.note_id == "6ac3ec950000000014002f09"]
    assert len(dup) == 2
    assert {d.city for d in dup} == {"兰州", "银川"}
    assert len({d.doc_id for d in dup}) == 2   # ID 不同，不互相覆盖


@requires_snapshot
def test_load_is_idempotent():
    """重复调用不产生副作用——索引才能随时从原始快照重建。"""
    a = load_xhs_docs(CITY_MD)
    b = load_xhs_docs(CITY_MD)
    assert [d.doc_id for d in a] == [d.doc_id for d in b]


@requires_snapshot
def test_all_doc_ids_are_unique():
    docs = load_xhs_docs(CITY_MD)
    assert len({d.doc_id for d in docs}) == len(docs)


@requires_snapshot
def test_every_doc_has_provenance():
    """每篇都必须可溯源到原文链接与作者——这是"证据可追溯"的底线。"""
    docs = load_xhs_docs(CITY_MD)
    for d in docs:
        assert d.url.startswith("https://")
        assert d.note_id
        assert d.city
        assert d.snapshot_date == SNAPSHOT_DATE
        assert d.index_version == INDEX_VERSION


@requires_snapshot
def test_no_doc_has_empty_body_in_snapshot():
    """快照中不存在无正文记录——但图片型分支仍需由 classify 覆盖。

    这条是数据事实断言：若采集重跑后出现空正文，本用例翻红，
    提示"图片型笔记开始出现"，避免其静默进入索引。
    """
    docs = load_xhs_docs(CITY_MD)
    assert all(d.body.strip() for d in docs)


@requires_snapshot
def test_snapshot_has_both_thin_and_ok_docs():
    """真实数据同时含可用与过薄笔记——过滤逻辑才有实际意义。"""
    docs = load_xhs_docs(CITY_MD)
    qualities = {d.text_quality for d in docs}
    assert TextQuality.OK in qualities
    assert TextQuality.THIN in qualities


def test_missing_snapshot_raises():
    """快照缺失必须显式报错。

    静默返回空列表会让上游以为"该城市没有攻略"，而真相是数据没装——
    两者对用户的含义完全相反。
    """
    with pytest.raises(FileNotFoundError):
        load_xhs_docs("data/does_not_exist")
