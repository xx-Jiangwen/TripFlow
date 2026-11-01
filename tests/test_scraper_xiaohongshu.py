import pytest

from scripts.scraper.sources.xiaohongshu import (
    _extract_note_from_page,
    _extract_tags,
    _note_from_initial_state,
    search_url,
)


def test_search_url():
    url = search_url("成都")
    assert "成都" in url
    assert "search_result" in url
    assert "keyword" in url


def test_note_from_initial_state_guards_malformed_state():
    # I1 回归测试：中间值为 None / 非 dict 时不得抛 AttributeError
    malformed_cases = [
        {},
        {"note": None},
        {"note": {"noteDetailMap": None}},
        {"note": {"noteDetailMap": {"abc123": None}}},
        {"note": {"noteDetailMap": {"abc123": {"note": None}}}},
        {"note": {"noteDetailMap": {"abc123": {"note": "not-a-dict"}}}},
        {"note": {"noteDetailMap": {"abc123": {"note": {"user": None}}}}},
    ]
    for state in malformed_cases:
        try:
            _note_from_initial_state(state, "abc123")
        except AttributeError:
            pytest.fail(f"_note_from_initial_state 不应抛 AttributeError: {state}")
        except KeyError:
            pass  # 未找到笔记 -> KeyError 是预期信号，由调用方兜底


def test_note_from_initial_state_extracts_normal_state():
    # 正常结构仍能正确提取；dict 标签取 name，非字符串非 dict 的杂物被丢弃
    state = {
        "note": {
            "noteDetailMap": {
                "abc123": {
                    "note": {
                        "title": "标题",
                        "desc": "正文",
                        "user": {"nickname": "作者"},
                        "tagList": ["tag1", {"id": "x", "name": "dict_tag_name"}, 42],
                        "interactInfo": {"likedCount": 10, "collectedCount": 2, "commentCount": 1},
                    }
                }
            }
        }
    }
    note = _note_from_initial_state(state, "abc123")
    assert note["title"] == "标题"
    assert note["author"] == "作者"
    assert note["content"] == "正文"
    assert note["tags"] == ["tag1", "dict_tag_name"]
    assert note["stats"] == {"likes": 10, "collections": 2, "comments": 1}


def test_extract_tags_accepts_strings_and_dicts():
    # 字符串标签保留；dict 标签取 name；其余杂物丢弃；None 安全
    assert _extract_tags(["a", {"name": "b"}, {"id": "x"}, 42, None]) == ["a", "b"]
    assert _extract_tags([{"name": "only"}]) == ["only"]
    assert _extract_tags(["plain"]) == ["plain"]
    assert _extract_tags(None) == []
    assert _extract_tags([]) == []


class _FakeLocator:
    def __init__(self, text):
        self._text = text

    @property
    def first(self):
        return self

    def inner_text(self, timeout=0):
        return self._text


class _FakePage:
    """仅实现 _extract_note_from_page 用到的页面接口（无浏览器）"""

    def __init__(self, state):
        self._state = state

    def evaluate(self, script):
        return self._state

    def locator(self, selector):
        if selector == "h1":
            return _FakeLocator("标题")
        if selector == "body":
            return _FakeLocator("整体正文")
        raise ValueError(f"unexpected selector: {selector}")


def test_extract_note_from_page_emits_spec_shape():
    # B3：无论走 __INITIAL_STATE__ 还是 DOM 路径，输出都带 spec 约定键
    state = {
        "note": {
            "noteDetailMap": {
                "abc123": {
                    "note": {
                        "title": "标题",
                        "desc": "正文",
                        "user": {"nickname": "作者"},
                        "tagList": ["tag1", {"id": "x", "name": "dict_tag_name"}, 42],
                        "interactInfo": {"likedCount": 10, "collectedCount": 2, "commentCount": 1},
                    }
                }
            }
        }
    }
    note = _extract_note_from_page(
        _FakePage(state),
        "https://www.xiaohongshu.com/explore/abc123",
        "成都",
    )
    assert note["note_id"] == "abc123"
    assert note["url"] == "https://www.xiaohongshu.com/explore/abc123"
    assert note["city"] == "成都"
    assert note["source"] == "xiaohongshu"
    assert note["title"] == "标题"
    assert note["author"] == "作者"
    assert note["content"] == "正文"
    assert note["tags"] == ["tag1", "dict_tag_name"]
    assert note["images"] == []
    assert note["stats"] == {"likes": 10, "collections": 2, "comments": 1}
    assert "collected_at" in note
    assert note["collected_at"]
    expected_keys = {
        "note_id", "url", "title", "author", "content",
        "tags", "images", "stats", "collected_at", "city", "source",
    }
    assert set(note.keys()) == expected_keys


def test_extract_note_from_page_dom_fallback_emits_spec_shape():
    # B3：__INITIAL_STATE__ 不可用回退 DOM 时，输出结构一致
    note = _extract_note_from_page(
        _FakePage(None),
        "https://www.xiaohongshu.com/explore/abc123",
        "成都",
    )
    assert note["note_id"] == "abc123"
    assert note["images"] == []
    assert note["tags"] == []
    assert "collected_at" in note
    expected_keys = {
        "note_id", "url", "title", "author", "content",
        "tags", "images", "stats", "collected_at", "city", "source",
    }
    assert set(note.keys()) == expected_keys