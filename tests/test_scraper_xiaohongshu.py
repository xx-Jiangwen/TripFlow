import pytest
from scripts.scraper.sources.xiaohongshu import _note_from_initial_state, search_url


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
    # 正常结构仍能正确提取
    state = {
        "note": {
            "noteDetailMap": {
                "abc123": {
                    "note": {
                        "title": "标题",
                        "desc": "正文",
                        "user": {"nickname": "作者"},
                        "tagList": ["tag1", {"id": "x"}, 42],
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
    assert note["tags"] == ["tag1"]
    assert note["stats"] == {"likes": 10, "collections": 2, "comments": 1}
